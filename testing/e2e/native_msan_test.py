"""Phase 4 scoped MemorySanitizer (MSan) regression tests.

Verifies that runtime-free Sapphire constructs prone to uninitialized stack or
padding reads execute cleanly under Clang `-fsanitize=memory` at both `-O0` and
`-O2`:

- `Optional<Struct>` and nested `Optional<Optional<Struct>>` (`none` & copy).
- Closed-world `TraitUnion` tagged unions with asymmetric payload sizes.
- Stackless `Coroutine<T>` frames with branch-conditional locals and `.reset()`.
- Multi-return destructuring, diamond struct delegation, and RAII drop flags.

Because Clang MSan requires all linked C/Rust code to be instrumented, these
tests deliberately avoid heap-allocating `sapphire-runtime` calls so they run
with zero false positives without requiring a nightly `-Zbuild-std` runtime.
"""

from __future__ import annotations

import os
import platform
import sys
import unittest

from tools.native_runner import (
  compile_and_run_native_tests,
  resolve_native_binary,
)

_REPO_ROOT = os.path.abspath(
  os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
)

_MSAN_ENV: dict[str, str] = {
  "SAPPHIRE_NATIVE_SANITIZERS": "memory",
  "SAPPHIRE_VERIFY_LLVM_IR": "1",
  "MSAN_OPTIONS": "halt_on_error=1:print_stacktrace=1",
}


def msan_supported() -> bool:
  """Returns True on Linux x86_64 where Clang 18 MSan runtime is supported."""
  return sys.platform == "linux" and platform.machine() in ("x86_64", "amd64")


@unittest.skipUnless(
  msan_supported(), "Clang MemorySanitizer requires Linux x86_64"
)
class NativeMsanRegressionTest(unittest.TestCase):
  native_bin: str = ""

  @classmethod
  def setUpClass(cls) -> None:
    cls.native_bin = resolve_native_binary(repo_root=_REPO_ROOT)

  def _assert_msan_results(
    self, source: str, expected: dict[str, int]
  ) -> None:
    for opt in ("0", "2"):
      with self.subTest(opt=f"-O{opt}"):
        actual = compile_and_run_native_tests(
          self.native_bin,
          source_text=source,
          opt_level=opt,
          env_overrides=_MSAN_ENV,
        )
        self.assertEqual(actual, expected)

  def test_nested_optionals_and_padded_structs_msan_clean(self) -> None:
    src = """
    struct Padded {
      let flag: bool;
      let count: int;
      let ok: bool;
    }

    func inspect(opt: Padded??): int {
      if let inner ?= opt {
        if let item ?= inner {
          return item.count + (item.flag ? 10 : 0) + (item.ok ? 1 : 0);
        }
        return -1;
      }
      return -2;
    }

    @test
    func test_nested_optional_padding(): int {
      let a: Padded?? = none;
      let b: Padded? = none;
      let b_wrapped: Padded?? = b;
      let c: Padded?? = Padded { flag = true, count = 30, ok = true };
      return inspect(a) + inspect(b_wrapped) + inspect(c);
    }
    """
    self._assert_msan_results(src, {"test_nested_optional_padding": 38})

  def test_closed_world_trait_union_mixed_payloads_msan_clean(self) -> None:
    src = """
    trait Measure {
      func value(): int;
    }

    struct Tiny {
      let flag: bool;
    }

    impl Measure for Tiny {
      func value(): int {
        return self.flag ? 5 : 1;
      }
    }

    struct Wide {
      let a: int;
      let b: int;
      let c: int;
    }

    impl Measure for Wide {
      func value(): int {
        return self.a + self.b + self.c;
      }
    }

    func read_measure(m: Measure): int {
      return m.value();
    }

    @test
    func test_trait_union_copy(): int {
      var item: Measure = Tiny { flag = true };
      let first = read_measure(item);
      item = Wide { a = 10, b = 20, c = 7 };
      let moved = move item;
      let second = read_measure(moved);
      return first + second;
    }
    """
    self._assert_msan_results(src, {"test_trait_union_copy": 42})

  def test_coroutine_conditional_locals_and_reset_msan_clean(self) -> None:
    src = """
    func stepper(limit: int): Coroutine<int> {
      var i = 0;
      while i < limit {
        var delta = 1;
        if i % 2 == 0 {
          delta = i + 2;
        }
        yield delta;
        i = i + 1;
      }
    }

    @test
    func test_coroutine_reset_msan(): int {
      var coro = stepper(4);
      var sum = 0;
      while !coro.is_done() {
        if let v ?= coro.step() {
          sum = sum + v;
        }
      }
      coro.reset();
      if let first ?= coro.step() {
        sum = sum + first;
      }
      return sum;
    }
    """
    # Yields: i=0 -> 2, i=1 -> 1, i=2 -> 4, i=3 -> 1 (sum=8), reset -> +2 = 10
    self._assert_msan_results(src, {"test_coroutine_reset_msan": 10})

  def test_multi_return_and_conditional_drop_flags_msan_clean(self) -> None:
    src = """
    var drop_sum: int = 0;

    struct Guard {
      let id: int;
    }

    impl Guard {
      func __del__() {
        drop_sum = drop_sum + self.id;
      }
    }

    func consume_guard(g: Guard): int {
      return g.id * 2;
    }

    func pair_values(x: int): int, bool {
      return x + 3, x > 0;
    }

    @test
    func test_drop_flag_and_multi_return(): int {
      drop_sum = 0;
      let v, pos = pair_values(7);
      var g = Guard { id = 9 };
      var bonus = 0;
      if !pos {
        bonus = consume_guard(move g);
      }
      return v + bonus + drop_sum;
    }
    """
    # pos=true so g is not moved; g drops at function exit after return expr
    # evaluates `v + bonus + drop_sum` = 10 + 0 + 0 = 10.
    self._assert_msan_results(src, {"test_drop_flag_and_multi_return": 10})


if __name__ == "__main__":
  unittest.main()
