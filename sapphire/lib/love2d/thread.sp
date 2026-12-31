// Sapphire Love2D bindings -- thread subsystem

import lib.love2d.filesystem;

export {
  Channel,
  Thread,
  ThreadModule,
}

// OS worker thread handle returned by love.thread.newThread.
@extern
trait Thread {
  func start();

  @export("start")
  func startWithString(arg: String);

  @export("start")
  func startWithInt(arg: int);

  @export("start")
  func startWithFloat(arg: float);

  @export("start")
  func startWithBool(arg: bool);

  func wait();
  func isRunning(): bool;
  func getError(): String?;
  func release(): bool;
}

// Thread-safe FIFO message queue handle for cross-thread communication.
@extern
trait Channel {
  func push(value: String): int;

  @export("push")
  func pushInt(value: int): int;

  @export("push")
  func pushFloat(value: float): int;

  @export("push")
  func pushBool(value: bool): int;

  func supply(value: String, timeout: float? = none): bool;

  @export("supply")
  func supplyInt(value: int, timeout: float? = none): bool;

  @export("supply")
  func supplyFloat(value: float, timeout: float? = none): bool;

  @export("supply")
  func supplyBool(value: bool, timeout: float? = none): bool;

  func pop(): String?;

  @export("pop")
  func popInt(): int?;

  @export("pop")
  func popFloat(): float?;

  @export("pop")
  func popBool(): bool?;

  func peek(): String?;

  @export("peek")
  func peekInt(): int?;

  @export("peek")
  func peekFloat(): float?;

  @export("peek")
  func peekBool(): bool?;

  func demand(timeout: float? = none): String?;

  @export("demand")
  func demandInt(timeout: float? = none): int?;

  @export("demand")
  func demandFloat(timeout: float? = none): float?;

  @export("demand")
  func demandBool(timeout: float? = none): bool?;

  func getCount(): int;
  func hasRead(id: int): bool;
  func clear();
  func release(): bool;
}

// Love2D multithreading subsystem interface (love.thread).
@extern
trait ThreadModule {
  static func newThread(filename_or_code: String): Thread;

  @export("newThread")
  static func newThreadFromFileData(file_data: filesystem.FileData): Thread;

  static func getChannel(name: String): Channel;
  static func newChannel(): Channel;
}
