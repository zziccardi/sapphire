"""Unit tests for collection method checks in collection_checker.py."""

import unittest

from antlr4 import CommonTokenStream, InputStream

from sapphire.parser.ast_builder import ASTBuilder
from sapphire.parser.gen.SapphireLexer import SapphireLexer
from sapphire.parser.gen.SapphireParser import SapphireParser
from sapphire.semantics.type_checker import SemanticError, TypeChecker


class TestCollectionChecker(unittest.TestCase):
  """Tests collection method immutability, freeze, and aliasing checks."""

  def _check_error(self, source: str) -> str:
    stream = CommonTokenStream(SapphireLexer(InputStream(source)))
    parser = SapphireParser(stream)
    tree = parser.program()
    self.assertEqual(parser.getNumberOfSyntaxErrors(), 0)
    ast = ASTBuilder().visit(tree)
    checker = TypeChecker()
    with self.assertRaises(SemanticError) as ctx:
      checker.check(ast)
    return str(ctx.exception)

  def test_in_place_map_and_filter_on_shared_ref_and_frozen_array(self):
    src_shared = """
    func test(s: SharedRef<[int]>): void {
      s.map(x -> x + 1, in_place=true);
      s.filter(x -> x > 0, in_place=true);
    }
    """
    errs = self._check_error(src_shared)
    self.assertIn(
        "in-place transformation '.map()' through deeply immutable 'SharedRef'",
        errs,
    )
    self.assertIn(
        "in-place transformation '.filter()' through deeply immutable 'SharedRef'",
        errs,
    )

    src_frozen = """
    func test(): void {
      var arr: [int] = [1, 2, 3];
      for x in arr {
        arr.map(y -> y + 1, in_place=true);
        arr.filter(y -> y > 0, in_place=true);
      }
    }
    """
    errs = self._check_error(src_frozen)
    self.assertIn(
        "in-place transformation '.map()' on 'arr' while it is frozen", errs
    )
    self.assertIn(
        "in-place transformation '.filter()' on 'arr' while it is frozen", errs
    )

  def test_sort_clear_remove_on_shared_ref_and_frozen_array(self):
    src_shared = """
    func test(s: SharedRef<[int]>, m: SharedRef<[String: int]>): void {
      s.sort(in_place=true);
      s.clear();
      s.remove(0);
      m.clear();
    }
    """
    errs = self._check_error(src_shared)
    self.assertIn("'.sort()' through deeply immutable 'SharedRef'", errs)
    self.assertIn("method 'clear' through deeply immutable 'SharedRef'", errs)
    self.assertIn("method 'remove' through deeply immutable 'SharedRef'", errs)

    src_frozen = """
    func test(): void {
      var arr: [int] = [3, 1, 2];
      for x in arr {
        arr.sort(in_place=true);
        arr.clear();
        arr.remove(0);
      }
    }
    """
    errs = self._check_error(src_frozen)
    self.assertIn("'.sort()' on 'arr' while it is frozen", errs)
    self.assertIn("method 'clear' on 'arr' while it is frozen", errs)
    self.assertIn("method 'remove' on 'arr' while it is frozen", errs)

  def test_map_insert_aliasing_conflict(self):
    src_alias_val = """
    func test(): void {
      var m: [String: [int]] = {"a": [1, 2]};
      m.insert("b", m["a"]);
    }
    """
    errs = self._check_error(src_alias_val)
    self.assertIn("Aliasing conflict", errs)

    # Also test key aliasing with direct subscript on a nested map
    src_alias_key2 = """
    func test(): void {
      var m: [String: String] = {"a": "b"};
      m.insert(m["a"], "c");
    }
    """
    errs2 = self._check_error(src_alias_key2)
    self.assertIn("Aliasing conflict", errs2)

  def test_dynamic_in_place_variable_enforces_mutability_and_type_preservation(self):
    # Runtime bool variable `in_place = flag` must trigger all in-place checks
    err_const = self._check_error("""
    func test(flag: bool): void {
      let arr = [1, 2, 3];
      arr.reverse(in_place = flag);
    }
    """)
    self.assertIn("constant variable 'arr'", err_const)

    err_fixed = self._check_error("""
    func test(flag: bool): void {
      var arr: [int; 3] = [1, 2, 3];
      arr.filter(x -> x > 1, in_place = flag);
    }
    """)
    self.assertIn("fixed-size array", err_fixed)

    err_type = self._check_error("""
    func test(flag: bool): void {
      var arr = [1, 2, 3];
      arr.map(x -> String.from(x), in_place = flag);
    }
    """)
    self.assertIn("In-place mapping requires closure return type", err_type)

  def test_collection_callbacks_require_function_type_and_exact_arity(self):
    self.assertIn(
        ".map() callback must be a function",
        self._check_error("func t() { let a = [1, 2]; a.map(42); }"),
    )
    self.assertIn(
        ".filter() predicate must be a function",
        self._check_error('func t() { let a = [1, 2]; a.filter("bad"); }'),
    )
    self.assertIn(
        ".reduce() callback must be a function",
        self._check_error("func t() { let a = [1, 2]; a.reduce(0, 42); }"),
    )
    self.assertIn(
        ".sort() comparator must be a function",
        self._check_error("func t() { let a = [1, 2]; a.sort(by = 42); }"),
    )
    self.assertIn(
        ".map() callback must take 1 parameter",
        self._check_error("func t() { let a = [1, 2]; a.map((x: int, y: int) -> x + y); }"),
    )
    self.assertIn(
        ".reduce() callback must take 2 parameters",
        self._check_error("func t() { let a = [1, 2]; a.reduce(0, (x: int) -> x); }"),
    )
    self.assertIn(
        ".sort() comparator must take 2 parameters",
        self._check_error("func t() { let a = [1, 2]; a.sort(by = (x: int) -> x); }"),
    )

  def test_bind_args_rejects_extra_positional_and_unknown_named_args(self):
    self.assertIn(
        "Unknown named argument 'bogus'",
        self._check_error("func t() { let a = [1, 2]; a.sort(bogus = true); }"),
    )
    self.assertIn(
        ".map() takes at most 2 arguments",
        self._check_error("func t() { var a = [1, 2]; a.map(x -> x, false, 99); }"),
    )
    self.assertIn(
        "Duplicate argument 'in_place'",
        self._check_error("func t() { var a = [1, 2]; a.reverse(false, in_place = false); }"),
    )

  def _check_ok(self, source: str) -> None:
    stream = CommonTokenStream(SapphireLexer(InputStream(source)))
    parser = SapphireParser(stream)
    tree = parser.program()
    self.assertEqual(parser.getNumberOfSyntaxErrors(), 0)
    ast = ASTBuilder().visit(tree)
    checker = TypeChecker()
    checker.check(ast)

  def test_sem5_move_only_collection_ownership_and_reduce(self):
    res_decl = """
    struct Res { var id: int; }
    impl Res { var func __del__() {} }
    """
    # Valid statement-form push/insert/get_or_insert + move in reduce
    self._check_ok(res_decl + """
    func ok() {
      var arr: [Res] = [];
      var r1 = Res { id = 1 };
      var r2 = Res { id = 2 };
      arr.push(move r1);
      arr.insert(0, move r2);
      var m: [String: Res] = {};
      var r3 = Res { id = 3 };
      var r4 = Res { id = 4 };
      m.insert("a", move r3);
      m.get_or_insert("b", move r4);
      let nums = [1, 2, 3];
      var acc0 = Res { id = 0 };
      let total = nums.reduce(move acc0, (a: Res, n: int) -> Res {
        return Res { id = a.id + n };
      });
      if let item ?= arr.get(0) {
        let _ = item.id;
      }
      if var item ?= m.get("a") {
        item.id += 1;
      }
      let _ = total.id;
    }
    """)

    # Binding return values of push/insert/get_or_insert rejected
    for expr in (
      "let dup = arr.push(move r);",
      "let dup = arr.insert(0, move r);",
    ):
      err = self._check_error(res_decl + f"""
      func bad() {{
        var arr: [Res] = [];
        var r = Res {{ id = 1 }};
        {expr}
      }}
      """)
      self.assertIn("void", err.lower())

    for expr in (
      'let dup = m.insert("a", move r);',
      'let dup = m.get_or_insert("a", move r);',
    ):
      err = self._check_error(res_decl + f"""
      func bad() {{
        var m: [String: Res] = {{}};
        var r = Res {{ id = 1 }};
        {expr}
      }}
      """)
      self.assertIn("void", err.lower())

    # .first() / .last() / .get() on move-only elements rejected when owned
    for expr in (
      "let dup = arr.first();",
      "let dup = arr.last();",
      "let dup = arr.get(0);",
    ):
      err = self._check_error(res_decl + f"""
      func bad() {{
        var arr: [Res] = [];
        {expr}
      }}
      """)
      self.assertIn("move-only", err)

    err_map_get = self._check_error(res_decl + """
    func bad() {
      var m: [String: Res] = {};
      let dup = m.get("a");
    }
    """)
    self.assertIn("move-only", err_map_get)

    err_ret_get = self._check_error(res_decl + """
    func bad(m: [String: Res]): Res? {
      return m.get("a");
    }
    """)
    self.assertIn("move-only", err_ret_get)

    # .reduce() without `move` on move-only initial accumulator rejected
    err_reduce = self._check_error(res_decl + """
    func bad() {
      let nums = [1, 2];
      var r = Res { id = 1 };
      let out = nums.reduce(r, (a: Res, n: int) -> Res {
        return Res { id = a.id + n };
      });
      let _ = out.id + r.id;
    }
    """)
    self.assertIn("move-only", err_reduce)

  def test_sem7_static_let_and_non_lvalue_collection_mutation_rejected(self):
    err_static = self._check_error("""
    struct Holder { static let ARR: [int] = [1, 2]; }
    func bad() {
      Holder.ARR.push(99);
    }
    """)
    self.assertIn("constant field 'ARR' of 'Holder'", err_static)

    err_ternary = self._check_error("""
    func bad(flag: bool) {
      let a = [1];
      let b = [2];
      (flag ? a : b).push(99);
    }
    """)
    self.assertIn("temporary value", err_ternary)

  def test_sem11_arena_generation_bumps_and_inplace_map_escape(self):
    err_filter = self._check_error("""
    proto Goblin { var hp: int = 10; }
    func bad() {
      var arenas: [Arena] = [Arena()];
      let g = Goblin { hp = 5 } in arenas[0];
      arenas.filter((a: Arena) -> bool { return false; }, in_place = true);
      let _ = g.hp;
    }
    """)
    self.assertIn("reassigned or reset", err_filter)

    err_map_gen = self._check_error("""
    proto Goblin { var hp: int = 10; }
    func bad() {
      var arenas: [Arena] = [Arena()];
      let g = Goblin { hp = 5 } in arenas[0];
      arenas.map((a: Arena) -> Arena { return Arena(); }, in_place = true);
      let _ = g.hp;
    }
    """)
    self.assertIn("reassigned or reset", err_map_gen)

    err_map_ins = self._check_error("""
    proto Goblin { var hp: int = 10; }
    func bad() {
      var m: [String: Arena] = {"a": Arena()};
      let g = Goblin { hp = 5 } in m["a"];
      m.insert("a", Arena());
      let _ = g.hp;
    }
    """)
    self.assertIn("reassigned or reset", err_map_ins)

    err_map_esc = self._check_error("""
    proto Goblin { var hp: int = 10; }
    func bad() {
      var outer_a = Arena();
      var arr: [Goblin] = [Goblin { hp = 1 } in outer_a];
      if true {
        var inner_a = Arena();
        arr.map(
          (g: Goblin) -> Goblin { return Goblin { hp = 99 } in inner_a; },
          in_place = true
        );
      }
    }
    """)
    self.assertIn("nested arena 'inner_a'", err_map_esc)

  def test_sem13_matrix_self_aliasing_and_stored_callback_freeze(self):
    err_mat = self._check_error("""
    func bad(i: int) {
      var mat: [[String]] = [["a"], ["b"]];
      mat[0].push(mat[i][0]);
    }
    """)
    self.assertIn("Aliasing conflict", err_mat)

    err_row_alias = self._check_error("""
    func bad(i: int) {
      var mat: [[String]] = [["a"], ["b"]];
      var row = mat[0];
      mat[i].push(row[0]);
    }
    """)
    self.assertIn("Aliasing conflict", err_row_alias)

    # Disjoint constant rows remain valid
    self._check_ok("""
    func ok() {
      var mat: [[String]] = [["a"], ["b"]];
      mat[0].push(mat[1][0]);
    }
    """)

    # Stored closure in struct field or array mutating receiver rejected
    err_field_cb = self._check_error("""
    struct Holder { var cb: (int) -> int; }
    func bad() {
      var arr: [int] = [1, 2, 3];
      let h = Holder { cb = (x: int) -> int { arr.push(x); return x; } };
      let _ = arr.map(h.cb);
    }
    """)
    self.assertIn("mutates 'arr'", err_field_cb)

    err_arr_cb = self._check_error("""
    func bad() {
      var arr: [int] = [1, 2, 3];
      let cbs = [(x: int) -> int { arr.push(x); return x; }];
      let _ = arr.map(cbs[0]);
    }
    """)
    self.assertIn("mutates 'arr'", err_arr_cb)


if __name__ == "__main__":
  unittest.main()
