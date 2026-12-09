/*
 * Cooperative Producer/Consumer Pipeline in Sapphire
 *
 * Demonstrates a deterministic, single-threaded producer/consumer workflow
 * using only native Sapphire constructs:
 * - A reusable generic bounded circular queue (`RingBuffer<T>`)
 * - Data-yielding `Coroutine<WorkItem>` producers stored in `[Coroutine<T>]`
 * - A behavioral `JobConsumer` trait implemented by `BatchWorker`
 * - Backpressure-aware tick scheduling via a central coordinator
 *
 * Note: Sapphire's current concurrency model is single-threaded and
 * cooperative (zero thread jitter). Multi-core parallelism via share-nothing
 * isolates and typed channels is planned for the native compiler (see
 * `docs/SPEC.md`).
 */

// 1. Typed work items
enum Priority {
  Low,
  Normal,
  High,
}

func priority_label(p: Priority): String {
  return match p {
    Priority.Low    -> "LOW",
    Priority.Normal -> "NORMAL",
    Priority.High   -> "HIGH",
  };
}

struct WorkItem {
  let id: int;
  let source: String;
  let label: String;
  let priority: Priority;
}

// 2. Reusable bounded circular ring buffer (O(1) enqueue and dequeue)
struct RingBuffer<T> {
  var slots: [T?];
  var head: int;
  var tail: int;
  var count: int;
  let capacity: int;
  var closed: bool;
}

impl RingBuffer<T> {
  func __init__(capacity: int) {
    assert(capacity > 0, "RingBuffer capacity must be positive");
    self.slots = [];
    for _ in range(capacity) {
      let _ = self.slots.push(none);
    }
    self.head = 0;
    self.tail = 0;
    self.count = 0;
    self.capacity = capacity;
    self.closed = false;
  }

  func size(): int {
    return self.count;
  }

  func is_empty(): bool {
    return self.count == 0;
  }

  func is_full(): bool {
    return self.count == self.capacity;
  }

  func is_closed(): bool {
    return self.closed;
  }

  var func try_push(item: T): bool {
    if self.is_full() || self.closed {
      return false;
    }
    self.slots[self.tail] = copy item;
    self.tail = (self.tail + 1) % self.capacity;
    self.count += 1;
    return true;
  }

  var func try_pop(): T? {
    if self.is_empty() {
      return none;
    }
    if let val ?= self.slots[self.head] {
      let item = copy val;
      self.slots[self.head] = none;
      self.head = (self.head + 1) % self.capacity;
      self.count -= 1;
      return item;
    }
    return none;
  }

  var func close() {
    self.closed = true;
  }
}

// 3. Behavioral consumer contract and concrete worker
trait JobConsumer {
  var func process(item: WorkItem);
  func processed_count(): int;
}

struct BatchWorker {
  let name: String;
  var completed: int = 0;
  var high_priority: int = 0;
}

impl JobConsumer for BatchWorker {
  var func process(item: WorkItem) {
    self.completed += 1;
    if item.priority == Priority.High {
      self.high_priority += 1;
    }
    let tag = priority_label(item.priority);
    print(f"  [{self.name}] consumed #{item.id} ({tag}) "
          + f"from {item.source}: {item.label}");
  }

  func processed_count(): int {
    return self.completed;
  }
}

// 4. Data-yielding producers (no shared mutable borrows held across `yield`)
func telemetry_producer(count: int): Coroutine<WorkItem> {
  for i in range(1, count + 1) {
    yield WorkItem {
      id = 100 + i,
      source = "telemetry",
      label = f"frame_sample_{i}",
      priority = Priority.Normal,
    };
  }
}

func alert_producer(count: int): Coroutine<WorkItem> {
  for i in range(1, count + 1) {
    yield WorkItem {
      id = 200 + i,
      source = "alerts",
      label = f"threshold_warning_{i}",
      priority = Priority.High,
    };
  }
}

// 5. Coordinator helpers enforcing bounded-buffer backpressure
func all_producers_done(producers: [Coroutine<WorkItem>]): bool {
  for i in range(producers.size()) {
    if !producers[i].is_done() {
      return false;
    }
  }
  return true;
}

func enqueue_available(var producers: [Coroutine<WorkItem>],
                       var queue: RingBuffer<WorkItem>): int {
  var enqueued = 0;
  for i in range(producers.size()) {
    if queue.is_full() {
      print(f"  [backpressure] buffer full ({queue.size()}/{queue.capacity}); "
            + "pausing producers");
      break;
    }
    if producers[i].is_done() {
      continue;
    }
    if let item ?= producers[i].step() {
      let pushed = queue.try_push(item);
      assert(pushed, "Expected push into non-full RingBuffer to succeed");
      print(f"  [producer] queued #{item.id} from {item.source} "
            + f"(buffered: {queue.size()}/{queue.capacity})");
      enqueued += 1;
    }
  }
  return enqueued;
}

func consume_batch(max_items: int,
                   var queue: RingBuffer<WorkItem>,
                   var worker: JobConsumer): int {
  var consumed = 0;
  while consumed < max_items {
    guard let item ?= queue.try_pop() else {
      break;
    }
    worker.process(item);
    consumed += 1;
  }
  return consumed;
}

// 6. Deterministic cooperative tick loop
func main() {
  print("=== Cooperative Producer/Consumer Pipeline ===");
  var queue = RingBuffer<WorkItem>(capacity = 3);
  var worker = BatchWorker { name = "worker-1" };

  var producers: [Coroutine<WorkItem>] = [];
  producers.push(telemetry_producer(4));
  producers.push(alert_producer(3));

  var tick = 0;
  var total_produced = 0;
  var total_consumed = 0;

  while !queue.is_closed() || !queue.is_empty() {
    tick += 1;
    print(f"\n--- Tick {tick} ---");

    if !queue.is_closed() {
      total_produced += enqueue_available(producers, queue);
      if all_producers_done(producers) {
        queue.close();
        print("  [coordinator] all producers finished; closing buffer");
      }
    }

    // Consume at most 1 item per tick so the capacity-3 buffer demonstrates
    // backpressure while producers are active, then drains cleanly.
    total_consumed += consume_batch(1, queue, worker);
  }

  print("\n=== Summary ===");
  print(f"Ticks: {tick}, Produced: {total_produced}, "
        + f"Consumed: {worker.processed_count()}, "
        + f"High-priority: {worker.high_priority}");

  assert(total_produced == 7, "Expected 7 items produced");
  assert(total_consumed == 7, "Expected 7 items consumed");
  assert(worker.processed_count() == 7, "Worker count mismatch");
  assert(worker.high_priority == 3, "High-priority count mismatch");
  assert(queue.is_empty() && queue.is_closed(), "Queue must drain and close");
}
