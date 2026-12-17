# Testing framework

## 1. Overview
The `std.testing` module provides a lightweight, robust, and extensible testing
framework built natively into Sapphire's standard library. It supports both:
1. **Struct-based test suites** implementing the `TestCase` trait (for tests
   requiring state management, setup, and teardown).
2. **Standalone `@test` annotated functions** (for simple, stateless unit
   tests).

All test methods and standalone test functions must be annotated with `@test`
to be discovered and executed by `sapphire test`. Non-annotated functions and
methods are treated as non-test helpers and are never executed directly (the
runner emits a `[ WARNING ]` diagnostic if a `test_`-prefixed function or
method is missing `@test`).

It features both **fatal (`assert_*` / `fail`)** assertions (aborts test
execution on failure) and **soft (`expect_*`)** assertions (logs failures and
continues execution to catch multiple errors in a single run).

## 2. Module import and namespace
The module is part of Sapphire's standard library and is imported via:

```sapphire
import std.testing;

// Or with an alias:
import std.testing as t;
```

## 3. Core trait and struct-based test suites

### 3.1 The `TestCase` trait
The `TestCase` trait defines optional lifecycle hooks for test suites:

```sapphire
trait TestCase {
  var func set_up();
  var func tear_down();
}
```

*Note: `set_up()` and `tear_down()` have default empty implementations, so test
suites only implement them when needed.*

### 3.2 Struct-based test suites
Test suites are implemented using Sapphire's trait implementation syntax
(`impl Trait for Struct`). Method signatures omit explicit `self` parameters;
`self` is implicitly accessible inside method bodies.

```sapphire
import std.testing;

struct User {
  let name: String;
  let is_active: bool;
}

struct DatabaseConnection {
  var is_open: bool;
}

impl DatabaseConnection {
  static func connect_memory(): DatabaseConnection {
    return DatabaseConnection { is_open = true };
  }
  func insert_user(name: String): int {
    return 1;
  }
  func find_user(id: int): User? {
    return User { name = "Alice", is_active = true };
  }
  func delete_user(id: int) {}
  func close() {}
}

struct UserDatabaseTest {
  var db: DatabaseConnection;
  var test_user_id: int;
}

impl testing.TestCase for UserDatabaseTest {
  // Lifecycle hook: executed before each test method in this struct
  var func set_up() {
    self.db = DatabaseConnection.connect_memory();
    self.test_user_id = self.db.insert_user("Alice");
  }

  // Lifecycle hook: executed after each test method in this struct
  var func tear_down() {
    self.db.close();
  }

  // Test method (annotated with `@test`)
  @test
  func test_user_retrieval() {
    let user = self.db.find_user(self.test_user_id);

    // Soft assertion: logs failure if user is None, but lets execution continue
    self.expect_not_none(user, "User should exist in database");

    if let u ?= user {
      self.expect_eq(u.name, "Alice");
      self.expect_true(u.is_active);
    }
  }

  @test
  func test_user_deletion() {
    self.db.delete_user(self.test_user_id);

    let deleted: User? = none;

    // Fatal assertion: stops test method immediately if condition fails
    self.assert_none(deleted, "Deleted user must return None");
  }
}
```

## 4. Standalone `@test` functions

For tests that do not require fixture state, functions can be annotated with
`@test` and use `std.testing` helper functions directly:

```sapphire
import std.testing as t;

@test
func test_math_addition() {
  t.assert_eq(2 + 2, 4);
}

@test
func test_optional_parsing() {
  let val = "123".to_int();

  t.expect_not_none(val, "Expected valid integer parse");
  t.expect_eq(val ?? 0, 123);
}
```

## 5. Assertion API reference

### 5.1 Fatal assertions (`assert_*` and `fail`)
Fatal assertions halt execution of the current test method immediately when a
failure occurs.

| Method | Signature | Description |
| :--- | :--- | :--- |
| `assert_true` | `assert_true(cond: bool, msg: String = "")` | Asserts `cond` is `true`. |
| `assert_false` | `assert_false(cond: bool, msg: String = "")` | Asserts `cond` is `false`. |
| `assert_eq` | `assert_eq<T>(actual: T, expected: T, msg: String = "")` | Asserts `actual == expected`. |
| `assert_ne` | `assert_ne<T>(actual: T, expected: T, msg: String = "")` | Asserts `actual != expected`. |
| `assert_almost_eq` | `assert_almost_eq(actual: float, expected: float, epsilon: float = 0.00001, msg: String = "")` | Asserts float equality within `epsilon`. |
| `assert_none` | `assert_none<T>(opt: T?, msg: String = "")` | Asserts optional `T?` is `none`. |
| `assert_not_none` | `assert_not_none<T>(opt: T?, msg: String = ""): T` | Asserts optional `T?` is not `none` and returns the unwrapped `T`. |
| `fail` | `fail(msg: String = "")` | Immediately fails the test with an optional diagnostic message. |

All assertions accept positional or named arguments matching their canonical
parameter names (for example,
`testing.assert_almost_eq(val, 0.3, epsilon = 0.001, msg = "approx")` or
`testing.assert_almost_eq(val, 0.3, msg = "uses default epsilon")`).

`assert_not_none` unwraps and returns the inner `T`, avoiding `if let`
boilerplate in tests:

```sapphire
let parsed = self.assert_not_none(maybe_val, "Expected parsed value");
self.expect_eq(parsed, 123);
```

All four optional assertions (`assert_none`, `assert_not_none`, `expect_none`,
`expect_not_none`) require an optional `T?` argument at compile time. The
compiler also emits helpful warnings in tests:

* Using `assert_true`/`assert_false`/`expect_true`/`expect_false` with a
  top-level `==` or `!=` comparison warns and recommends `*_eq`, `*_ne`,
  `*_none`, or `*_not_none` for clearer failure diagnostics.
* Using a non-fatal size check (`expect_eq(arr.size(), ...)`,
  `expect_true(arr.size() > 0)`, or `expect_false(arr.empty())`) immediately
  before indexing `arr[i]` warns and recommends a fatal `assert_*` check so an
  empty or short array fails cleanly instead of panicking on index access.

### 5.2 Soft assertions (`expect_*`)
Soft assertions log the failure and allow test execution to continue so
multiple failures can be reported in a single test run.

| Method | Signature | Description |
| :--- | :--- | :--- |
| `expect_true` | `expect_true(cond: bool, msg: String = "")` | Softly expects `cond` to be `true`. |
| `expect_false` | `expect_false(cond: bool, msg: String = "")` | Softly expects `cond` to be `false`. |
| `expect_eq` | `expect_eq<T>(actual: T, expected: T, msg: String = "")` | Softly expects `actual == expected`. |
| `expect_ne` | `expect_ne<T>(actual: T, expected: T, msg: String = "")` | Softly expects `actual != expected`. |
| `expect_almost_eq` | `expect_almost_eq(actual: float, expected: float, epsilon: float = 0.00001, msg: String = "")` | Softly expects float equality within `epsilon`. |
| `expect_none` | `expect_none<T>(opt: T?, msg: String = "")` | Softly expects optional `T?` to be `none`. |
| `expect_not_none` | `expect_not_none<T>(opt: T?, msg: String = "")` | Softly expects optional `T?` to not be `none`. |

## 6. Prototypal fixture isolation

For tests initialized via prototypes inside a lexical `Arena`, Sapphire's
copy-on-write (CoW) prototypal delegation provides isolated state per scenario
without manual cleanup:

```sapphire
import std.testing;

proto ServerFixture {
  var port: int;
  var status: String;
}

@test
func test_server_isolation() {
  var test_arena = Arena();
  let base_server_proto = ServerFixture {
    port = 8080,
    status = "IDLE",
  } in test_arena;

  // Clones inherit test_arena; CoW guarantees mutations stay isolated
  var first = clone base_server_proto;
  var second = clone base_server_proto;

  first.status = "RUNNING";
  testing.expect_eq(first.status, "RUNNING");
  testing.expect_eq(second.status, "IDLE");
}
```

## 7. Test runner CLI (`sapphire test`)

### 7.1 CLI invocation
```bash
# Run all tests in the workspace
sapphire test

# Run tests in parallel across CPU cores (`0` = auto)
sapphire test -j 0

# Run tests in one or more specific directories or files
sapphire test testing/e2e/ samples/sample_test.sp

# Filter tests by substring matching test name
sapphire test --filter user_retrieval

# Select target backend (`python`, `lua`, `lua5.1`, `love2d`, `love`)
sapphire test -t lua

# Disable Lua source maps and runtime demangler
sapphire test -t lua --no-sourcemap

# Emit machine-readable JSON summary (for CI, tooling, and AI agents)
sapphire test -t lua --json
```

### 7.2 Source-map stack-demangling output
When assertions fail in transpiled target code (Python or Lua 5.1), the test
runner demangles error locations using Sapphire's source-map engine:

```text
[ FAIL ] UserDatabaseTest.test_user_retrieval (user_test.sp:24)
  Expected: "Alice"
  Actual:   "Bob"
  Line 24:  self.expect_eq(u.name, "Alice");
            ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

[ PASS ] UserDatabaseTest.test_user_deletion (user_test.sp)
[ PASS ] test_math_addition (math_test.sp)

Test Result: 2 passed, 1 failed in 0.03s
```

### 7.3 Native E2E parity suite

Compiler and standard-library runtime tests live in `testing/e2e/*_test.sp`
and are registered in `testing/e2e/_expectations.py`. Running `sapphire test`
and `sapphire test -t lua` executes the entire suite natively on both Python
and Lua 5.1 to verify end-to-end behavioral parity across backends.
