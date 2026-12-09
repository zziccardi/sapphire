/*
 * Singly Linked List in Sapphire
 *
 * Ownership & Design Notes:
 * - Standard `struct`s in Sapphire must have finite inline size, so recursive
 *   node links require either `Ref<ListNode>?` or `proto ListNode` in an
 *   `Arena`.
 * - Why `proto ListNode` + owned `Arena` instead of `Ref<ListNode>?`:
 *   `Ref<T>` is strictly move-only, and Sapphire's `move` operator only
 *   accepts identifiers (not struct fields like `move self.head`). That makes
 *   head-relinking operations such as `push_front` and `pop_front` awkward or
 *   impossible with `Ref<ListNode>?`.
 * - With `proto ListNode` allocated in an owned `var arena: Arena;` field
 *   (declared *before* `var head: ListNode?;` so LIFO teardown drops node
 *   handles before the arena), `ListNode` handles are freely copyable within
 *   the arena, making `push_front`, `pop_front`, and `push_back` clean.
 * - Tradeoff: Owning `Arena` makes `LinkedList` itself move-only, whereas a
 *   `Ref<T>`-based container (like `BinarySearchTree`) has no `Arena` field.
 *
 * TODO: Parameterize over `<T>` once Sapphire supports generic `proto`
 * definitions or `Comparable` trait bounds; uses concrete `int` for now.
 */

export {
  LinkedList,
}

proto ListNode {
  var value: int;
  var next: ListNode?;
}

impl ListNode {
  var func append(new_node: ListNode) {
    if var nxt ?= self.next {
      nxt.append(new_node);
      return;
    }
    self.next = new_node;
  }
}

struct LinkedList {
  var arena: Arena;
  var head: ListNode?;
  var count: int;
}

impl LinkedList {
  func __init__() {
    self.arena = Arena();
    self.head = none;
    self.count = 0;
  }

  func size(): int {
    return self.count;
  }

  func empty(): bool {
    return self.count == 0;
  }

  var func push_front(value: int) {
    let old_head = self.head;
    let node = ListNode {
      value = value,
      next = old_head,
    } in self.arena;
    self.head = node;
    self.count += 1;
  }

  var func push_back(value: int) {
    let new_node = ListNode {
      value = value,
      next = none,
    } in self.arena;

    if var head_node ?= self.head {
      head_node.append(new_node);
    } else {
      self.head = new_node;
    }
    self.count += 1;
  }

  var func pop_front(): int? {
    if let head_node ?= self.head {
      let val = head_node.value;
      self.head = head_node.next;
      self.count -= 1;
      return val;
    }
    return none;
  }

  func contains(target: int): bool {
    var curr = self.head;
    while true {
      guard let node ?= curr else {
        return false;
      }
      if node.value == target {
        return true;
      }
      curr = node.next;
    }
    return false;
  }

  func to_array(): [int] {
    var result: [int] = [];
    var curr = self.head;
    while true {
      guard let node ?= curr else {
        break;
      }
      let _ = result.push(node.value);
      curr = node.next;
    }
    return result;
  }
}

func main() {
  var list = LinkedList();
  list.push_back(20);
  list.push_back(30);
  list.push_front(10);

  let items = list.to_array().map(x -> String.from(x)).join(" -> ");
  print(f"List ({list.size()}): {items}");

  if let popped ?= list.pop_front() {
    print(f"Popped front: {popped}");
  }
}
