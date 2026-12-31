"""Phase 2 `-O2` LLVM IR optimization regression tests (FileCheck-style).

Verifies that Sapphire's zero-cost abstractions not only compute correct
results, but also optimize cleanly under Clang `-O2`:

- `Range` loops promote stack `alloca`s via `mem2reg` with zero runtime calls.
- Unboxed value structs passed by borrow scalarize with zero `alloca`/`memcpy`.
- Closed-world trait `switch` dispatch inlines with zero indirect calls.
- Stackless `Coroutine<T>` state machines allocate zero heap memory.
- Constant `String` literals emit immortal static `@.spstr.*` globals.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import unittest

from sapphire.mir import dumps_mir_json, lower_source
from tools.native_runner import resolve_native_binary

_REPO_ROOT = os.path.abspath(
  os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
)

_DEFINE_RE = re.compile(r"^define\b[^\n]*@([^\s(]+)\(", re.MULTILINE)
_INDIRECT_CALL_RE = re.compile(r"\b(?:tail\s+)?call\b[^\n]*\s%[A-Za-z0-9_.]+\(")


def emit_optimized_llvm_ir(
  native_bin: str,
  source_text: str,
  *,
  opt_level: str = "2",
) -> str:
  """Lowers Sapphire source to MIR -> `.ll`, then runs Clang `-O<opt_level>`."""
  program = lower_source(source_text)
  mir_json = dumps_mir_json(program)
  with tempfile.TemporaryDirectory(prefix="sapphire_opt_ir_") as tmpdir:
    mir_path = os.path.join(tmpdir, "module.smir.json")
    with open(mir_path, "w", encoding="utf-8") as fh:
      fh.write(mir_json)

    emit_proc = subprocess.run(
      [native_bin, "emit-ll", mir_path],
      capture_output=True,
      text=True,
      check=False,
    )
    if emit_proc.returncode != 0:
      raise AssertionError(
        f"sapphire-native emit-ll failed:\n{emit_proc.stderr}"
      )

    clang_bin = os.environ.get("SAPPHIRE_CLANG", "clang")
    opt_proc = subprocess.run(
      [
        clang_bin,
        "-x",
        "ir",
        "-Wno-override-module",
        f"-O{opt_level}",
        "-S",
        "-emit-llvm",
        "-o",
        "-",
        "-",
      ],
      input=emit_proc.stdout,
      capture_output=True,
      text=True,
      check=False,
    )
    if opt_proc.returncode != 0:
      raise AssertionError(
        f"clang -O{opt_level} -S -emit-llvm failed:\n{opt_proc.stderr}"
      )
    return opt_proc.stdout


def extract_llvm_function(ir: str, name_substr: str) -> str:
  """Extracts the full `define ... { ... }` block matching *name_substr*."""
  for match in _DEFINE_RE.finditer(ir):
    if name_substr in match.group(1):
      start = match.start()
      end = ir.find("\n}\n", start)
      if end == -1:
        end = len(ir)
      else:
        end += 3
      return ir[start:end]
  raise AssertionError(f"LLVM function matching {name_substr!r} not found")


class NativeOptIrRegressionTest(unittest.TestCase):
  native_bin: str = ""

  @classmethod
  def setUpClass(cls) -> None:
    cls.native_bin = resolve_native_binary(repo_root=_REPO_ROOT)

  def test_range_loop_mem2reg_at_o2_and_control_at_o0(self) -> None:
    src = """
    import std.time;

    func sum_range(n: int): int {
      var acc = 0;
      for i in range(0, n) {
        acc = acc + i;
      }
      return acc;
    }

    func main(): int {
      let n = (time.now() as int) % 100;
      return sum_range(n);
    }
    """
    o0_ir = emit_optimized_llvm_ir(self.native_bin, src, opt_level="0")
    o0_sum = extract_llvm_function(o0_ir, "sum_range")
    # Control assertion: unoptimized IR retains stack allocas.
    self.assertIn("alloca ", o0_sum)

    o2_ir = emit_optimized_llvm_ir(self.native_bin, src, opt_level="2")
    o2_main = extract_llvm_function(o2_ir, "main")
    self.assertNotIn("alloca ", o2_main)
    self.assertNotIn("@sp_array_", o2_main)
    self.assertNotIn("@malloc", o2_main)

  def test_unboxed_struct_borrow_scalarizes_without_allocas_or_memcpy(
    self,
  ) -> None:
    src = """
    import std.time;

    struct Vec2 {
      let x: int;
      let y: int;
    }

    func dot(a: Vec2, b: Vec2): int {
      return a.x * b.x + a.y * b.y;
    }

    func main(): int {
      let seed = time.now() as int;
      let u = Vec2 { x = seed, y = seed + 1 };
      let v = Vec2 { x = seed + 2, y = seed + 3 };
      return dot(u, v);
    }
    """
    o2_ir = emit_optimized_llvm_ir(self.native_bin, src, opt_level="2")
    o2_main = extract_llvm_function(o2_ir, "main")
    self.assertNotIn("alloca ", o2_main)
    self.assertNotIn("llvm.memcpy", o2_main)
    self.assertNotIn("@malloc", o2_main)

  def test_closed_world_trait_dispatch_has_no_indirect_calls(self) -> None:
    src = """
    import std.time;

    trait Scorer {
      func score(x: int): int;
    }

    struct Linear {
      let k: int;
    }

    impl Scorer for Linear {
      func score(x: int): int {
        return x * self.k;
      }
    }

    struct Bonus {
      let b: int;
    }

    impl Scorer for Bonus {
      func score(x: int): int {
        return x + self.b;
      }
    }

    func eval_one(s: Scorer, x: int): int {
      return s.score(x);
    }

    func main(): int {
      let n = (time.now() as int) % 10;
      var s: Scorer = Linear { k = 3 };
      if n <= 5 {
        s = Bonus { b = 7 };
      }
      return eval_one(s, n);
    }
    """
    o2_ir = emit_optimized_llvm_ir(self.native_bin, src, opt_level="2")
    o2_main = extract_llvm_function(o2_ir, "main")
    self.assertIsNone(
      _INDIRECT_CALL_RE.search(o2_main),
      msg=f"Expected zero indirect calls in -O2 trait dispatch:\n{o2_main}",
    )
    self.assertNotIn("@malloc", o2_main)

  def test_stackless_coroutine_frame_uses_zero_heap_allocations(self) -> None:
    src = """
    import std.time;

    func counter(limit: int): Coroutine<int> {
      var i = 0;
      while i < limit {
        yield i * 2;
        i = i + 1;
      }
    }

    func main(): int {
      let limit = (time.now() as int) % 16;
      var c = counter(limit);
      var total = 0;
      while !c.is_done() {
        if let v ?= c.step() {
          total = total + v;
        }
      }
      return total;
    }
    """
    o2_ir = emit_optimized_llvm_ir(self.native_bin, src, opt_level="2")
    o2_main = extract_llvm_function(o2_ir, "main")
    for forbidden in (
      "@malloc",
      "@sp_ref_init",
      "@sp_closure_env_alloc",
      "@sp_arena_init",
    ):
      self.assertNotIn(forbidden, o2_main)

  def test_constant_string_literal_uses_immortal_static_global(self) -> None:
    src = """
    func greet(): String {
      return "hello";
    }

    func main() {
      print(greet());
    }
    """
    o2_ir = emit_optimized_llvm_ir(self.native_bin, src, opt_level="2")
    self.assertIn("@.spstr.", o2_ir)
    self.assertIn('c"hello\\00"', o2_ir)
    o2_main = extract_llvm_function(o2_ir, "main")
    self.assertNotIn("@sp_string_from_bytes", o2_main)
    self.assertNotIn("@sp_string_concat", o2_main)
    with self.assertRaises(AssertionError):
      extract_llvm_function(o2_ir, "nonexistent_fn_symbol")


if __name__ == "__main__":
  unittest.main()
