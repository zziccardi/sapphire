"""Colocated unit tests for Phase 4B CoW collections and loop MIR lowering."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from sapphire.mir import (
  MirProgram,
  dumps_mir_json,
  lower_source,
  print_mir,
  verify_mir,
)
from tools.diff_compiler import resolve_native_binary


class MirCollectionsLowererTest(unittest.TestCase):
  native_bin: str = ""

  @classmethod
  def setUpClass(cls) -> None:
    cls.native_bin = resolve_native_binary()

  def _assert_python_and_rust_parity(self, program: MirProgram) -> str:
    errors = verify_mir(program)
    self.assertEqual(errors, [], msg=f"Python MIR verifier failed: {errors}")
    py_text = print_mir(program)
    with tempfile.TemporaryDirectory() as tmpdir:
      smir_path = Path(tmpdir) / "collections.smir.json"
      smir_path.write_text(dumps_mir_json(program), encoding="utf-8")
      proc = subprocess.run(
        [self.native_bin, "print", str(smir_path)],
        capture_output=True,
        text=True,
      )
      self.assertEqual(proc.returncode, 0, msg=proc.stderr)
      self.assertEqual(proc.stdout, py_text)
    return py_text

  def test_arrays_fixed_arrays_coercion_and_methods(self) -> None:
    src = """
    func demo(): int {
      var fixed: [int; 3] = [3, 1, 2];
      fixed[0] = 5;
      let f0 = fixed.first() ?? 0;
      let f_last = fixed.last() ?? 0;
      let f_has = fixed.contains(2);
      fixed.swap(0, 2);
      let f_slice = fixed.slice(0, 2);
      let f_join = fixed.join(",");
      var dyn: [int] = fixed;
      dyn.push(10);
      let popped = dyn.pop() ?? 0;
      dyn.insert(0, 9);
      let rem = dyn.remove(0) ?? 0;
      let rev = dyn.reverse();
      let sorted = dyn.sort(reverse = true);
      let parts = "a,b,c".split(",");
      var sum = f0 + f_last + popped + rem + parts.size();
      if f_has && rev == sorted && f_slice.size() == 2 && !f_join.empty() {
        sum += dyn[0];
      }
      dyn.clear();
      return sum + dyn.size();
    }
    """
    prog = lower_source(src)
    text = self._assert_python_and_rust_parity(prog)
    self.assertIn("@intrinsic(Array.from_fixed)", text)
    self.assertIn("@intrinsic(Array.push)", text)
    self.assertIn("@intrinsic(Array.pop)", text)
    self.assertIn("@intrinsic(Array.insert)", text)
    self.assertIn("@intrinsic(Array.remove)", text)
    self.assertIn("@intrinsic(Array.swap)", text)
    self.assertIn("@intrinsic(Array.slice)", text)
    self.assertIn("@intrinsic(Array.reverse)", text)
    self.assertIn("@intrinsic(Array.sort)", text)
    self.assertIn("@intrinsic(Array.join)", text)
    self.assertIn("@intrinsic(Array.eq)", text)
    self.assertIn("@intrinsic(Array.clear)", text)
    self.assertIn("@intrinsic(String.split)", text)

  def test_maps_scoped_borrows_optional_index_mut_and_loops(self) -> None:
    src = """
    struct Fighter {
      var hp: int;
    }

    impl Fighter {
      var func boost(amount: int) {
        self.hp += amount;
      }
    }

    func demo(): int {
      var roster: [String: Fighter] = {"hero": Fighter { hp = 10 }};
      var hero_opt = roster.get("hero");
      if var hero ?= hero_opt {
        hero.boost(5);
      }
      var scores: [String: int] = {"a": 1, "b": 2};
      let _ = scores.get_or_insert("c", 3);
      var total = 0;
      for var k, v in scores {
        v += 1;
        total += v;
      }
      let keys = scores.keys();
      let vals = scores.values();
      for x in vals {
        total += x;
      }
      var slots: [Fighter?] = [Fighter { hp = 20 }, none];
      slots[0]?.boost(4);
      let s0 = slots[0]?.hp ?? 0;
      var fixed: [int; 2] = [1, 2];
      if var cell ?= fixed.get(1) {
        cell += 10;
      }
      for var el in fixed {
        el += 1;
      }
      let _ = scores.remove("a");
      scores.clear();
      return total + keys.size() + s0 + roster["hero"].hp + fixed[1];
    }
    """
    prog = lower_source(src)
    text = self._assert_python_and_rust_parity(prog)
    self.assertIn("@intrinsic(Map.init)", text)
    self.assertIn("@intrinsic(Map.get_ptr_mut)", text)
    self.assertIn("@intrinsic(Map.get_or_insert)", text)
    self.assertIn("@intrinsic(Map.ensure_unique)", text)
    self.assertIn("@intrinsic(Map.iter_next_index)", text)
    self.assertIn("@intrinsic(Map.entry_key)", text)
    self.assertIn("@intrinsic(Map.entry_val_ptr_mut)", text)
    self.assertIn("@intrinsic(Map.keys)", text)
    self.assertIn("@intrinsic(Map.values)", text)
    self.assertIn("@intrinsic(Map.remove)", text)
    self.assertIn("@intrinsic(Map.clear)", text)
    self.assertIn("@intrinsic(Array.elem_ptr_mut)", text)

  def test_collection_mut_indexing_inequality_optional_chaining_and_borrows(
    self,
  ):
    """Covers mutable index borrows, !=, fixed-array helpers, and ?."""
    source = """
      struct Box {
        var value: int;
      }

      impl Box {
        var func bump(delta: int) {
          self.value += delta;
        }
      }

      func run_cases(): int {
        var fixed: [Box; 2] = [Box { value = 1 }, Box { value = 2 }];
        fixed[0].bump(5);
        let f_size = fixed.size();
        let f_empty = fixed.empty();

        var groups: [String: [int]] = {"a": [1, 2]};
        groups["a"].push(3);
        var alias = groups["a"];
        alias.push(4);

        var other: [int] = [9];
        let arr_ne = groups["a"] != other;
        let map_ne = groups != {"b": [1]};

        var opt_arr: [int]? = [3, 1, 2];
        opt_arr?.push(0);
        opt_arr?.sort(in_place = true);
        let opt_size = opt_arr?.size() ?? 0;

        var opt_map: [String: int]? = {"x": 10};
        let opt_keys = opt_map?.keys();
        let key_count = opt_keys?.size() ?? 0;

        if arr_ne && map_ne && !f_empty {
          return fixed[0].value + f_size + opt_size + key_count;
        }
        return 0;
      }
    """
    program = lower_source(source)
    text = self._assert_python_and_rust_parity(program)
    self.assertIn("@intrinsic(Map.elem_ptr_mut)", text)
    self.assertIn("@intrinsic(Array.eq)", text)
    self.assertIn("@intrinsic(Map.eq)", text)
    self.assertIn("@intrinsic(Array.sort)", text)
    self.assertIn("@intrinsic(Map.keys)", text)

  def test_map_compound_assign_and_rvalue_container_equality(self) -> None:
    """Covers Map String-key compound assign and rvalue container `==`."""
    source = """
      func make_pair(n: int): [int] {
        return [n, n + 1];
      }
      func exercise(): int {
        var counts: [String: int] = {"alpha": 10};
        counts["alpha"] += 5;
        var labels: [String; 2] = ["a", "b"];
        let replacement = "c";
        labels[0] = replacement;
        let same = make_pair(1) == make_pair(1);
        let diff = make_pair(1) != make_pair(2);
        return counts["alpha"] + labels[0].size() + (same && diff ? 1 : 0);
      }
    """
    program = lower_source(source)
    text = self._assert_python_and_rust_parity(program)
    self.assertIn("@intrinsic(Map.get_checked)", text)
    self.assertIn("@intrinsic(Map.insert)", text)
    self.assertIn("@intrinsic(Array.eq)", text)


if __name__ == "__main__":
  unittest.main()
