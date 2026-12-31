"""Ownership, move, borrow, aliasing, and mutability semantic tests."""

import contextlib
import unittest

from antlr4 import CommonTokenStream, InputStream

from sapphire.parser.ast import (
  ArgumentNode,
  BasicTypeNode,
  CallNode,
  IdentifierNode,
  LiteralNode,
)
from sapphire.parser.ast_builder import ASTBuilder
from sapphire.parser.gen.SapphireLexer import SapphireLexer
from sapphire.parser.gen.SapphireParser import SapphireParser
from sapphire.semantics.symbol_table import (
  ArrayType,
  PrimitiveType,
  StructField,
  StructType,
)
from sapphire.semantics.type_checker import SemanticError, TypeChecker
from testing.test_utils import TypeCheckerTestBase


class TestTypeCheckerOwnership(TypeCheckerTestBase, unittest.TestCase):
  """Ownership, move, borrow, aliasing, and mutability semantic tests."""

  def test_let_immutability(self):
    """Enforces that assigning to a let binding fails at compile time."""
    code = """
    func test() {
      let x: int = 10;
      x = 20;
    }
    """
    with self.assertRaises(SemanticError) as context:
      self._check(code)
    self.assertIn(
      "Cannot assign to constant variable 'x'", str(context.exception)
    )

  def test_aliasing_rules(self):
    """Verifies that Scope-Bound Aliasing constraints are correctly checked."""
    # 1. Reject overlapping mutable-immutable borrows
    code_mut_imm = """
    struct Character {
      var name: String;
    }
    impl Character {
      func __init__(n: String) { self.name = n; }
    }
    func execute(var target: Character, observer: Character) {}
    func test() {
      var player = Character(n = "A");
      execute(target = player, observer = player);
    }
    """
    with self.assertRaises(SemanticError) as context:
      self._check(code_mut_imm)
    self.assertIn(
      "Aliasing conflict: variable 'player' (or a sub-field) is mutably borrowed",
      str(context.exception),
    )

    # 2. Reject overlapping double mutable borrows
    code_double_mut = """
    struct Character {
      var name: String;
    }
    impl Character {
      func __init__(n: String) { self.name = n; }
    }
    func execute(var target: Character, var other: Character) {}
    func test() {
      var player = Character(n = "A");
      execute(target = player, other = player);
    }
    """
    with self.assertRaises(SemanticError) as context:
      self._check(code_double_mut)
    self.assertIn(
      "Aliasing conflict: variable 'player' (or a sub-field) is mutably borrowed",
      str(context.exception),
    )

    # 3. Reject hierarchical overlaps
    code_hierarchical = """
    struct Position { var x: float; }
    impl Position { func __init__() { self.x = 0.0; } }
    struct Entity { var pos: Position; }
    impl Entity { func __init__() { self.pos = Position(); } }
    func execute(var parent: Entity, child: Position) {}
    func test() {
      var player = Entity();
      execute(parent = player, child = player.pos);
    }
    """
    with self.assertRaises(SemanticError) as context:
      self._check(code_hierarchical)
    self.assertIn(
      "Aliasing conflict: variable 'player' (or a sub-field) is mutably borrowed",
      str(context.exception),
    )

    # 4. Allow multiple immutable borrows
    code_multi_imm = """
    struct Character {}
    impl Character { func __init__() {} }
    func execute(first: Character, second: Character) {}
    func test() {
      let player = Character();
      execute(first = player, second = player);
    }
    """
    self._check(code_multi_imm)  # Should compile successfully

    # 5. Ignore primitive value types in aliasing check
    code_primitive = """
    func execute(var a: int, b: int) {}
    func test() {
      var num = 10;
      execute(a = num, b = num);
    }
    """
    self._check(code_primitive)  # Should compile successfully

    # 6. Reject implicit mutable receiver aliasing
    code_recv_mut = """
    struct Character { var val: int; }
    impl Character {
      func __init__() { self.val = 0; }
      var func mutate(other: Character) { self.val = other.val; }
    }
    func test() {
      var player = Character();
      player.mutate(other = player);
    }
    """
    with self.assertRaises(SemanticError) as context:
      self._check(code_recv_mut)
    self.assertIn(
      "Aliasing conflict: variable 'player' (or a sub-field) is mutably borrowed",
      str(context.exception),
    )

    # 7. Allow implicit const receiver aliasing
    code_recv_const = """
    struct Character { var val: int; }
    impl Character {
      func __init__() { self.val = 0; }
      func query(other: Character): int { return self.val; }
    }
    func test() {
      var player = Character();
      let res = player.query(other = player);
    }
    """
    self._check(code_recv_const)  # Should compile successfully

    # 8. Index expression aliasing conflict (resolves index paths)
    code_index_aliasing = """
    struct Item {}
    impl Item { func __init__() {} }
    func execute(var first: Item, var second: Item) {}
    func test() {
      var arr = [Item()];
      execute(first = arr[0], second = arr[0]);
    }
    """
    with self.assertRaises(SemanticError) as context:
      self._check(code_index_aliasing)
    self.assertIn(
      "Aliasing conflict: cannot mutably borrow an element of 'arr'",
      str(context.exception),
    )

    # 9. Optional reference type aliasing
    code_opt_ref_aliasing = """
    struct Character {}
    impl Character { func __init__() {} }
    func execute(var first: Character?, observer: Character?) {}
    func test() {
      var player: Character? = Character();
      execute(first = player, observer = player);
    }
    """
    with self.assertRaises(SemanticError) as context:
      self._check(code_opt_ref_aliasing)
    self.assertIn(
      "Aliasing conflict: variable 'player' (or a sub-field) is mutably borrowed",
      str(context.exception),
    )

    # 10. NoneType passed as argument (does not trigger aliasing conflict)
    code_none_arg = """
    struct Character {}
    impl Character { func __init__() {} }
    func execute(first: Character?, second: Character?) {}
    func test() {
      execute(first = none, second = none);
    }
    """
    self._check(code_none_arg)  # Should compile successfully

    # 11. Optional chained receiver mutable method aliasing
    code_opt_chained_recv = """
    struct Character { var val: int; }
    impl Character {
      func __init__() { self.val = 0; }
      var func mutate(other: Character) { self.val = other.val; }
    }
    func test() {
      var player: Character? = Character();
      player?.mutate(other = player);
    }
    """
    with self.assertRaises(SemanticError) as context:
      self._check(code_opt_chained_recv)
    self.assertIn(
      "Aliasing conflict: variable 'player' (or a sub-field) is mutably borrowed",
      str(context.exception),
    )

    # 12. Direct test for _is_reference_type with all types
    from sapphire.semantics.symbol_table import (
      ArenaType,
      MapType,
      NoneType,
      OptionalType,
      PrimitiveType,
      RangeType,
      StringType,
    )

    checker = TypeChecker()
    # Value types
    self.assertFalse(checker._is_reference_type(PrimitiveType("int")))
    self.assertFalse(checker._is_reference_type(PrimitiveType("float")))
    self.assertFalse(checker._is_reference_type(PrimitiveType("bool")))
    self.assertFalse(checker._is_reference_type(NoneType()))
    self.assertFalse(
      checker._is_reference_type(OptionalType(PrimitiveType("int")))
    )

    # Reference types
    self.assertTrue(checker._is_reference_type(StringType()))
    self.assertTrue(checker._is_reference_type(ArrayType(PrimitiveType("int"))))
    self.assertTrue(
      checker._is_reference_type(MapType(StringType(), PrimitiveType("int")))
    )
    self.assertTrue(checker._is_reference_type(ArenaType()))
    self.assertTrue(checker._is_reference_type(RangeType()))
    self.assertTrue(checker._is_reference_type(StructType("Point")))
    self.assertTrue(
      checker._is_reference_type(StructType("Enemy", is_prototype=True))
    )
    self.assertTrue(checker._is_reference_type(OptionalType(StringType())))

    # 13. Verify aliasing conflicts for builtin reference types (String, Array, Map, Arena, Range)
    code_builtin_ref_aliasing = """
    func test_str(var a: String, b: String) {}
    func test_arr(var a: [int], b: [int]) {}
    func test_map(var a: [String: int], b: [String: int]) {}
    func test_arena(var a: Arena, b: Arena) {}
    func test_range(var a: Range, b: Range) {}

    func run() {
      var s = "hello";
      test_str(a = s, b = s);
    }
    """
    with self.assertRaises(SemanticError) as context:
      self._check(code_builtin_ref_aliasing)
    self.assertIn("Aliasing conflict: variable 's'", str(context.exception))

  def test_top_level_let_type_alias_resolution(self):
    """Verifies type checking of top-level let type aliases (e.g. let Unit = mod.Unit, let Local = Unit)."""
    from sapphire.semantics.symbol_table import (
      ModuleSymbol,
      StringType,
      StructSymbol,
    )

    code = """
    let Unit = mod.Unit;
    let LocalUnit = Unit;

    func process(u: LocalUnit): String {
      return u.name;
    }
    """
    lexer = SapphireLexer(InputStream(code))
    parser = SapphireParser(CommonTokenStream(lexer))
    tree = parser.program()
    ast = ASTBuilder().visit(tree)

    checker = TypeChecker()
    mod_sym = ModuleSymbol("mod", "mod.sp")
    unit_struct = StructType("Unit")
    unit_struct.fields["name"] = StructField("name", StringType(), False)
    mod_sym.exports["Unit"] = StructSymbol("Unit", unit_struct)
    checker.symbol_table.define("mod", mod_sym)

    checker.check(ast)

  def test_encapsulation_pod_struct_on_let_binding_rejected(self):
    """Verifies that field mutation on a let-bound struct is rejected."""
    from antlr4 import CommonTokenStream, InputStream

    from sapphire.parser.ast_builder import ASTBuilder
    from sapphire.parser.gen.SapphireLexer import SapphireLexer
    from sapphire.parser.gen.SapphireParser import SapphireParser
    from sapphire.semantics.symbol_table import (
      ModuleSymbol,
      PrimitiveType,
    )

    code = """
    func test() {
      let p = math.Point { x = 1.0 };
      p.x = 10.0;
    }
    """
    lexer = SapphireLexer(InputStream(code))
    parser = SapphireParser(CommonTokenStream(lexer))
    tree = parser.program()
    ast = ASTBuilder().visit(tree)

    checker = TypeChecker(source_file_path="main.sp")
    mod_sym = ModuleSymbol("math", "lib/math.sp")
    point_struct = StructType(
      "Point", defining_module="lib/math.sp", is_imported=True
    )
    point_struct.fields["x"] = StructField(
      "x", PrimitiveType("float"), is_mutable=True
    )
    mod_sym.exports["Point"] = point_struct
    checker.symbol_table.define("math", mod_sym)

    with self.assertRaises(SemanticError) as ctx:
      checker.check(ast)
    self.assertIn(
      "Cannot mutate field 'x' of constant struct variable 'p'.",
      str(ctx.exception),
    )

  def test_move_constant_allowed(self):
    """Verifies that moving a let constant succeeds and invalidates subsequent reads."""
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      func test() {
        let a = 10;
        let b = move a;
        let c = a;
      }
      """)
    self.assertIn("Use of moved variable 'a'.", str(ctx.exception))

  def test_move_use_after_move_rejected(self):
    """Verifies that reading a moved variable produces a semantic error."""
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      func test() {
        var a = 10;
        let b = move a;
        let c = a;
      }
      """)
    self.assertIn("Use of moved variable 'a'.", str(ctx.exception))

  def test_move_again_after_move_rejected(self):
    """Verifies that moving an already-moved variable produces a semantic error."""
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      func test() {
        var a = 10;
        let b = move a;
        let c = move a;
      }
      """)
    self.assertIn("Use of moved variable 'a'.", str(ctx.exception))

  def test_move_borrowed_parameter_rejected(self):
    """Verifies that moving out of borrowed parameters is prohibited."""
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      func test_const(p: int) {
        let b = move p;
      }
      """)
    self.assertIn(
      "Cannot move out of borrowed parameter 'p'.", str(ctx.exception)
    )

    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      func test_var(var p: int) {
        let b = move p;
      }
      """)
    self.assertIn(
      "Cannot move out of borrowed parameter 'p'.", str(ctx.exception)
    )

  def test_move_reinitialization_restores_liveness(self):
    """Verifies that assigning a new value to a moved var variable restores its liveness."""
    self._check("""
    func test() {
      var a = 10;
      let b = move a;
      a = 20;
      let c = move a;
    }
    """)

  def test_move_undefined_variable_rejected(self):
    """Verifies moving an undefined variable raises a semantic error."""
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      func test() {
        let b = move not_defined;
      }
      """)
    self.assertIn(
      "Cannot move undefined variable 'not_defined'.", str(ctx.exception)
    )

  def test_move_in_branching(self):
    """Verifies that moving a variable inside an if branch invalidates it after the branch."""
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      func test(cond: bool) {
        var a = 10;
        if cond {
          let b = move a;
        }
        let c = a;
      }
      """)
    self.assertIn("Use of moved variable 'a'.", str(ctx.exception))

  def test_move_in_loop_without_reinitialization_rejected(self):
    """Verifies that moving an outer variable inside a loop without re-initialization is rejected."""
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      func test() {
        var a = 10;
        while true {
          let b = move a;
        }
      }
      """)
    self.assertIn(
      "Cannot move variable 'a' inside a loop without re-assigning it before the next iteration.",
      str(ctx.exception),
    )

  def test_move_in_loop_with_reinitialization_allowed(self):
    """Verifies that moving and re-initializing an outer variable in a loop is permitted."""
    self._check("""
    func test() {
      var a = 10;
      while true {
        let b = move a;
        a = 20;
      }
    }
    """)

  def test_move_member_access_rejected(self):
    """Verifies accessing a member on a moved variable is rejected."""
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      struct Point {
        var x: int;
      }
      func test() {
        var p = Point { x = 1 };
        let v = move p.x;
      }
      """)
    self.assertIn(
      "Cannot access member 'x' on moved variable 'p'.", str(ctx.exception)
    )

  def test_ref_constructor_and_auto_deref(self):
    """Verifies Ref() creates Ref<T> and auto-dereferences fields and methods."""
    self._check("""
    struct Point {
      var x: int;
      var y: int;
    }
    impl Point {
      func get_sum(): int {
        return self.x + self.y;
      }
    }
    func test() {
      let r = Ref(Point { x = 10, y = 20 });
      let sum = r.get_sum();
      let x_val = r.x;
    }
    """)

  def test_ref_requires_explicit_move_on_assignment(self):
    """Verifies that copying Ref<T> without explicit 'move' is rejected."""
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      struct Point {
        var x: int;
      }
      func test() {
        var a = Ref(Point { x = 10 });
        let b = a; // Error: cannot copy move-only type Ref<Point>
      }
      """)
    self.assertIn(
      "Cannot implicitly copy move-only type 'Ref<Point>'; use explicit "
      "'move a' to transfer ownership or 'copy a' to duplicate.",
      str(ctx.exception),
    )

  def test_ref_explicit_move_succeeds_and_invalidates_source(self):
    """Verifies that 'let b = move a;' succeeds and invalidates 'a'."""
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      struct Point {
        var x: int;
      }
      func test() {
        var a = Ref(Point { x = 10 });
        let b = move a;
        let v = a.x; // Error: use of moved variable
      }
      """)
    self.assertIn("Use of moved variable 'a'.", str(ctx.exception))

  def test_ref_function_passing_move_vs_borrow(self):
    """Verifies Ref<T> borrows cleanly into T, Ref<T>, and Ref<T>? while explicit move still consumes."""
    self._check("""
    struct Point {
      var x: int;
    }
    struct Holder {
      var r: Ref<Point>;
    }
    func read_point(p: Point): int {
      return p.x;
    }
    func read_ref(r: Ref<Point>): int {
      return r.x;
    }
    func read_opt_ref(r: Ref<Point>?): int {
      if let inner ?= r {
        return inner.x;
      }
      return 0;
    }
    func test(): int {
      var a = Ref(Point { x = 10 });
      let v1 = read_point(a); // Auto-borrow as Point
      let v2 = read_ref(a); // Non-owning borrow as Ref<Point>
      let v3 = read_opt_ref(a); // Non-owning borrow as Ref<Point>?
      let v4 = a.x; // 'a' remains live and usable!

      let h = Holder { r = Ref(Point { x = 20 }) };
      let v5 = read_ref(h.r) + read_opt_ref(h.r);

      var arr: [Ref<Point>] = [Ref(Point { x = 30 })];
      let v6 = read_ref(arr[0]) + read_opt_ref(arr[0]);

      // Explicit move still transfers ownership to a call-scoped temporary.
      let v7 = read_ref(move a);
      return v1 + v2 + v3 + v4 + v5 + v6 + v7;
    }
    """)

  def test_ref_function_passing_non_owning_restrictions(self):
    """Verifies borrowed Ref<T> parameters remain non-owning inside callees and respect aliasing/coroutines."""
    # 1. Explicit move still consumes caller's Ref<T>
    with self.assertRaises(SemanticError) as ctx1:
      self._check("""
      struct Point { var x: int; }
      func read_ref(r: Ref<Point>): int { return r.x; }
      func test() {
        var a = Ref(Point { x = 10 });
        let _ = read_ref(move a);
        let _ = a.x;
      }
      """)
    self.assertIn("Use of moved variable 'a'.", str(ctx1.exception))

    # 2. Callee cannot move out of borrowed Ref<T> parameter
    with self.assertRaises(SemanticError) as ctx2:
      self._check("""
      struct Point { var x: int; }
      func steal(r: Ref<Point>): Ref<Point> {
        return move r;
      }
      """)
    self.assertIn("borrowed parameter", str(ctx2.exception))

    # 3. Callee cannot mutate through non-var Ref<T> parameter
    with self.assertRaises(SemanticError) as ctx3:
      self._check("""
      struct Point { var x: int; }
      func bad_mut(r: Ref<Point>) {
        r.x = 5;
      }
      """)
    self.assertIn(
      "Cannot mutate field 'x' of constant Ref variable 'r'.",
      str(ctx3.exception),
    )

    # 4. Call-site aliasing rejects var Ref<T> + borrowed Ref<T> on same variable
    with self.assertRaises(SemanticError) as ctx4:
      self._check("""
      struct Point { var x: int; }
      func alias(var dst: Ref<Point>, src: Ref<Point>) {
        dst.x = src.x;
      }
      func test() {
        var a = Ref(Point { x = 10 });
        alias(a, a);
      }
      """)
    self.assertIn("Aliasing conflict", str(ctx4.exception))

    # 5. Coroutine cannot capture move-only Ref<T> parameter (even without yield)
    with self.assertRaises(SemanticError) as ctx5:
      self._check("""
      struct Point { var x: int; }
      func bad_coro(r: Ref<Point>): Coroutine<int> {
        return;
      }
      """)
    self.assertIn("cannot be captured by a coroutine", str(ctx5.exception))

  def test_shared_ref_direct_and_from_moved_ref(self):
    """Verifies SharedRef() constructor from value and from moved Ref."""
    self._check("""
    struct Point {
      var x: int;
    }
    func test() {
      // Direct construction
      let s1 = SharedRef(Point { x = 10 });
      let x1 = s1.x;

      // Promotion from unique Ref
      var r = Ref(Point { x = 20 });
      let s2 = SharedRef(move r);
      let x2 = s2.x;
    }
    """)

  def test_shared_ref_share_downgrade_and_upgrade(self):
    """Verifies SharedRef .share(), .downgrade(), and WeakRef .upgrade()."""
    self._check("""
    struct Point {
      var x: int;
    }
    func test() {
      let s = SharedRef(Point { x = 10 });
      let s2 = s.share();
      let w = s.downgrade();
      if let active ?= w.upgrade() {
        let v = active.x;
      }
    }
    """)

  def test_weak_ref_direct_access_rejected(self):
    """Verifies that accessing members directly on WeakRef without upgrade() is rejected."""
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      struct Point {
        var x: int;
      }
      func test() {
        let s = SharedRef(Point { x = 10 });
        let w = s.downgrade();
        let v = w.x; // Error: must call .upgrade()
      }
      """)
    self.assertIn(
      "WeakRef has no member 'x'; call '.upgrade()' to access the underlying value.",
      str(ctx.exception),
    )

  def test_shared_ref_as_mutable_var_param_rejected(self):
    """Verifies that passing SharedRef to a mutable 'var' parameter is rejected."""
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      struct Point {
        var x: int;
      }
      func mutate(var p: Point) {
        p.x = 20;
      }
      func test() {
        let s = SharedRef(Point { x = 10 });
        mutate(s);
      }
      """)
    self.assertIn(
      "Cannot pass 'SharedRef<Point>' as mutable 'var' parameter; shared references are read-only borrows.",
      str(ctx.exception),
    )

  def test_smart_ref_constructor_errors_and_edge_cases(self):
    """Verifies compile-time validation for Ref, SharedRef, and WeakRef constructors."""
    # 1. Ref() in arena rejected at parse time (calls have no 'in <arena>' clause)
    with self.assertRaises(SyntaxError):
      self._check("""
      struct Box { var v: int; }
      func test() {
        var a = Arena();
        let r = Ref(Box { v = 1 }) in a;
      }
      """)

    # 2. Ref() wrong arity
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      func test() {
        let r = Ref();
      }
      """)
    self.assertIn(
      "Ref() constructor expects 1 argument, got 0.", str(ctx.exception)
    )

    # 3. Ref<T> type mismatch via explicit type_args on CallNode
    checker = TypeChecker()
    call_ref_mismatch = CallNode(
      callee=IdentifierNode("Ref"),
      arguments=[ArgumentNode(None, LiteralNode("hi", "string"))],
      type_args=[BasicTypeNode("int")],
    )
    checker.visit_CallNode(call_ref_mismatch)
    self.assertTrue(
      any(
        "Ref<int> expected argument of type 'int', got 'String'." in e
        for e in checker.errors
      )
    )

    # 4. SharedRef() in arena rejected at parse time (calls have no 'in <arena>' clause)
    with self.assertRaises(SyntaxError):
      self._check("""
      struct Box { var v: int; }
      func test() {
        var a = Arena();
        let s = SharedRef(Box { v = 1 }) in a;
      }
      """)

    # 5. SharedRef() wrong arity
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      func test() {
        let s = SharedRef();
      }
      """)
    self.assertIn(
      "SharedRef() constructor expects 1 argument, got 0.", str(ctx.exception)
    )

    # 6. SharedRef(unmoved_ref) move-only copy error
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      struct Box { var v: int; }
      func test() {
        var r = Ref(Box { v = 1 });
        let s = SharedRef(r);
      }
      """)
    self.assertIn(
      "Cannot implicitly copy move-only type 'Ref<Box>'; use explicit 'move r'",
      str(ctx.exception),
    )

    # 7. SharedRef<T> type mismatch via explicit type_args on CallNode
    checker2 = TypeChecker()
    call_sref_mismatch = CallNode(
      callee=IdentifierNode("SharedRef"),
      arguments=[ArgumentNode(None, LiteralNode("hi", "string"))],
      type_args=[BasicTypeNode("int")],
    )
    checker2.visit_CallNode(call_sref_mismatch)
    self.assertTrue(
      any(
        "SharedRef<int> expected argument of type 'int', got 'String'." in e
        for e in checker2.errors
      )
    )

    # 8. WeakRef direct construction rejected
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      struct Box { var v: int; }
      func test() {
        let w = WeakRef(Box { v = 1 });
      }
      """)
    self.assertIn(
      "WeakRef cannot be constructed directly; use 'shared_ref.downgrade()'.",
      str(ctx.exception),
    )

    # 9. Reassigning unmoved Ref variable rejected
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      struct Box { var v: int; }
      func test() {
        var r1 = Ref(Box { v = 1 });
        var r2 = Ref(Box { v = 2 });
        r2 = r1;
      }
      """)
    self.assertIn(
      "Cannot implicitly copy move-only type 'Ref<Box>'; use explicit "
      "'move r1'",
      str(ctx.exception),
    )

  def test_substitute_type_params_and_bare_smart_ref_type_nodes(self):
    """Verifies _substitute_type_params for composite types and bare Ref/SharedRef/WeakRef type resolution."""
    from sapphire.semantics.symbol_table import (
      FunctionType,
      GenericTypeParameter,
      MapType,
      MultiReturnType,
      OptionalType,
      RefType,
      SharedRefType,
      WeakRefType,
    )

    checker = TypeChecker()
    t_param = GenericTypeParameter("T")
    t_map = {"T": PrimitiveType("int")}

    self.assertEqual(
      checker._substitute_type_params(OptionalType(t_param), t_map),
      OptionalType(PrimitiveType("int")),
    )
    self.assertEqual(
      checker._substitute_type_params(ArrayType(t_param, size=2), t_map),
      ArrayType(PrimitiveType("int"), size=2),
    )
    self.assertEqual(
      checker._substitute_type_params(MapType(t_param, t_param), t_map),
      MapType(PrimitiveType("int"), PrimitiveType("int")),
    )
    self.assertEqual(
      checker._substitute_type_params(
        MultiReturnType([t_param, t_param]), t_map
      ),
      MultiReturnType([PrimitiveType("int"), PrimitiveType("int")]),
    )
    fn_sub = checker._substitute_type_params(
      FunctionType([t_param], t_param), t_map
    )
    self.assertEqual(fn_sub.param_types, [PrimitiveType("int")])
    self.assertEqual(fn_sub.return_type, PrimitiveType("int"))

    self.assertIsInstance(
      checker._resolve_type_node(BasicTypeNode("Ref")), RefType
    )
    self.assertIsInstance(
      checker._resolve_type_node(BasicTypeNode("SharedRef")), SharedRefType
    )
    self.assertIsInstance(
      checker._resolve_type_node(BasicTypeNode("WeakRef")), WeakRefType
    )
    self.assertFalse(checker._ast_references_self(None))

  def test_move_only_types_require_explicit_move(self):
    """Verifies __del__ structs, wrapper structs, Arena, and Coroutine require explicit move."""
    # 1. __del__ struct copy rejected
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      struct Handle {
        var fd: int;
      }
      impl Handle {
        func __del__() {}
      }
      func test() {
        let h1 = Handle { fd = 1 };
        let h2 = h1;
      }
      """)
    self.assertIn(
      "Cannot copy move-only type 'Handle'; use explicit 'move h1'",
      str(ctx.exception),
    )

    # 2. Struct containing move-only field is transitively move-only
    with self.assertRaises(SemanticError) as ctx2:
      self._check("""
      struct Handle {
        var fd: int;
      }
      impl Handle {
        func __del__() {}
      }
      struct Envelope {
        var h: Handle;
      }
      func test() {
        let e1 = Envelope { h = Handle { fd = 1 } };
        let e2 = e1;
      }
      """)
    self.assertIn(
      "Cannot copy move-only type 'Envelope'; use explicit 'move e1'",
      str(ctx2.exception),
    )

    # 3. Arena copy rejected
    with self.assertRaises(SemanticError) as ctx3:
      self._check("""
      func test() {
        var a1 = Arena();
        var a2 = a1;
      }
      """)
    self.assertIn(
      "Cannot copy move-only type 'Arena'; use explicit 'move a1'",
      str(ctx3.exception),
    )

    # 4. Coroutine copy rejected, explicit move allowed
    with self.assertRaises(SemanticError) as ctx4:
      self._check("""
      func gen(): Coroutine<int> {
        yield 1;
      }
      func test() {
        var c1 = gen();
        var c2 = c1;
      }
      """)
    self.assertIn(
      "Cannot copy move-only type 'Coroutine<int>'; use explicit 'move c1'",
      str(ctx4.exception),
    )

    self._check("""
    func gen(): Coroutine<int> {
      yield 1;
    }
    func test() {
      var c1 = gen();
      var c2 = move c1;
    }
    """)

  def test_partial_moves_and_borrowed_unwraps_rejected(self):
    """Verifies partial moves out of fields/indices and moves out of borrowed unwraps are rejected."""
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      struct Handle { var fd: int; }
      impl Handle { func __del__() {} }
      struct Holder { var h: Handle; }
      func test() {
        let holder = Holder { h = Handle { fd = 1 } };
        let stolen = holder.h;
      }
      """)
    self.assertIn(
      "Cannot copy or partially move move-only type 'Handle' out of a field or collection index.",
      str(ctx.exception),
    )

    with self.assertRaises(SemanticError) as ctx2:
      self._check("""
      struct Handle { var fd: int; }
      impl Handle { func __del__() {} }
      func test() {
        var arr: [Handle] = [Handle { fd = 1 }];
        let stolen = move arr[0];
      }
      """)
    self.assertIn(
      "Cannot index into moved variable 'arr'.", str(ctx2.exception)
    )

    with self.assertRaises(SemanticError) as ctx3:
      self._check("""
      struct Handle { var fd: int; }
      impl Handle { func __del__() {} }
      func test() {
        let opt: Handle? = Handle { fd = 1 };
        if let inner ?= opt {
          let moved_out = move inner;
        }
      }
      """)
    self.assertIn(
      "Cannot move out of borrowed unwrap binding 'inner'.", str(ctx3.exception)
    )

  def test_shared_ref_requires_explicit_share_or_move(self):
    """Verifies SharedRef lvalues cannot be copied implicitly without .share() or move."""
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      struct Node { var v: int; }
      func test() {
        let s1 = SharedRef(Node { v = 1 });
        let s2 = s1;
      }
      """)
    self.assertIn(
      "Cannot implicitly copy 'SharedRef' variable 's1'; call 's1.share()' or use 'move s1'.",
      str(ctx.exception),
    )

    with self.assertRaises(SemanticError) as ctx2:
      self._check("""
      struct Node { var v: int; }
      func test() {
        let s1 = SharedRef(Node { v = 1 });
        var arr: [SharedRef<Node>] = [];
        arr.push(s1);
      }
      """)
    self.assertIn(
      "Cannot implicitly copy 'SharedRef' variable 's1'", str(ctx2.exception)
    )

    self._check("""
    struct Node { var v: int; }
    func test() {
      let s1 = SharedRef(Node { v = 1 });
      var arr: [SharedRef<Node>] = [s1.share()];
      arr.push(move s1);
    }
    """)

  def test_destructor_self_escape_rejected_while_helper_methods_allowed(self):
    """Verifies self cannot escape __del__() via globals, args, or closures, while self.close() works."""
    self._check("""
    struct FileHandle {
      var is_open: bool;
    }
    impl FileHandle {
      var func close() {
        self.is_open = false;
      }
      func __del__() {
        if self.is_open {
          self.close();
        }
      }
    }
    """)

    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      struct Zombie { var id: int; }
      func inspect(z: Zombie) {}
      impl Zombie {
        func __del__() {
          inspect(self);
        }
      }
      """)
    self.assertIn(
      "Cannot pass 'self' as an argument from destructor '__del__'",
      str(ctx.exception),
    )

    with self.assertRaises(SemanticError) as ctx2:
      self._check("""
      struct Zombie { var id: int; }
      var ESCAPED: Zombie? = none;
      impl Zombie {
        func __del__() {
          ESCAPED = self;
        }
      }
      """)
    self.assertIn(
      "Cannot allow 'self' to escape from destructor '__del__'.",
      str(ctx2.exception),
    )

    with self.assertRaises(SemanticError) as ctx3:
      self._check("""
      struct Zombie { var id: int; }
      impl Zombie {
        func __del__() {
          let fn = () -> self.id;
        }
      }
      """)
    self.assertIn(
      "Cannot capture 'self' in a closure inside destructor '__del__'.",
      str(ctx3.exception),
    )

  def test_match_arms_move_union_tracking(self):
    """Verifies mutually exclusive match arms can move the same variable and union-invalidate it."""
    self._check("""
    struct Handle { var id: int; }
    impl Handle { func __del__() {} }
    func pick(code: int): Handle {
      let h = Handle { id = 10 };
      let chosen = match code {
        1 -> move h,
        ... -> move h,
      };
      return move chosen;
    }
    """)

    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      struct Handle { var id: int; }
      impl Handle { func __del__() {} }
      func bad_pick(code: int): int {
        let h = Handle { id = 10 };
        let chosen = match code {
          1 -> move h,
          ... -> Handle { id = 20 },
        };
        return h.id + chosen.id;
      }
      """)
    self.assertIn("Use of moved variable 'h'.", str(ctx.exception))

  def test_phase3_same_scope_lifo_and_transitive_escapes(self):
    """Rejects same-scope LIFO escapes, container/wrapper/closure/sink escapes, and Ref boxing."""
    # Plain destructor-less proto handle declared before Arena in the same
    # scope is safe (dropping a raw proto handle runs no user code).
    lifo_plain_ok = """
    proto Goblin { var hp: int; }
    func main() {
      var g: Goblin? = none;
      var a = Arena();
      g = Goblin { hp = 1 } in a;
    }
    """
    self._check(lifo_plain_ok)

    # Struct with __del__() declared before Arena in the same scope would run
    # its destructor after the Arena is freed and must still be rejected.
    lifo_same_scope = """
    proto Goblin { var hp: int; }
    struct Watcher { var g: Goblin?; }
    impl Watcher {
      func __del__() {
        if let e ?= self.g { print(String.from(e.hp)); }
      }
    }
    func main() {
      var w = Watcher { g = none };
      var a = Arena();
      w.g = Goblin { hp = 1 } in a;
    }
    """
    with self.assertRaises(SemanticError) as ctx:
      self._check(lifo_same_scope)
    self.assertIn("later-declared arena", str(ctx.exception))

    push_escape = """
    proto Goblin { var hp: int; }
    func main() {
      var items: [Goblin] = [];
      {
        var a = Arena();
        items.push(Goblin { hp = 1 } in a);
      }
    }
    """
    with self.assertRaises(SemanticError) as ctx2:
      self._check(push_escape)
    self.assertIn("nested arena", str(ctx2.exception))

    for_escape = """
    proto Goblin { var hp: int; }
    func main() {
      var saved: Goblin? = none;
      {
        var a = Arena();
        let list = [Goblin { hp = 1 } in a];
        for g in list {
          saved = g;
        }
      }
    }
    """
    with self.assertRaises(SemanticError) as ctx3:
      self._check(for_escape)
    self.assertIn("nested arena", str(ctx3.exception))

    var_sink_escape = """
    proto Goblin { var hp: int; }
    func store(var dst: [Goblin], src: Goblin) {
      dst.push(src);
    }
    func main() {
      var out_list: [Goblin] = [];
      {
        var a = Arena();
        let g = Goblin { hp = 1 } in a;
        store(out_list, g);
      }
    }
    """
    with self.assertRaises(SemanticError) as ctx4:
      self._check(var_sink_escape)
    self.assertIn("nested arena", str(ctx4.exception))

    cross_arena_clone = """
    proto Goblin { var hp: int; }
    func main() {
      var outer_a = Arena();
      {
        var inner_a = Arena();
        let base = Goblin { hp = 1 } in inner_a;
        let bad = clone base {} in outer_a;
      }
    }
    """
    with self.assertRaises(SemanticError) as ctx5:
      self._check(cross_arena_clone)
    self.assertIn("shorter-lived Arena", str(ctx5.exception))

    ref_box = """
    proto Goblin { var hp: int; }
    func main() {
      var a = Arena();
      let g = Goblin { hp = 1 } in a;
      let r = Ref(g);
    }
    """
    with self.assertRaises(SemanticError) as ctx6:
      self._check(ref_box)
    self.assertIn("inside 'Ref'", str(ctx6.exception))

    shared_box_none = """
    proto Goblin { var hp: int; }
    func main() {
      let s = SharedRef<Goblin?>(none);
    }
    """
    with self.assertRaises(SemanticError) as ctx7:
      self._check(shared_box_none)
    self.assertIn("inside 'SharedRef'", str(ctx7.exception))

  def test_iteration_freeze_and_unwrap_freeze(self):
    for_in_push = """
    func main() {
      var arr = [1, 2, 3];
      for x in arr {
        arr.push(4);
      }
    }
    """
    with self.assertRaises(SemanticError) as ctx:
      self._check(for_in_push)
    self.assertIn(
      "while it is frozen (for-in loop iteration)", str(ctx.exception)
    )

    for_in_assign = """
    func main() {
      var arr = [1, 2, 3];
      for x in arr {
        arr = [4, 5];
      }
    }
    """
    with self.assertRaises(SemanticError) as ctx:
      self._check(for_in_assign)
    self.assertIn(
      "while it is frozen (for-in loop iteration)", str(ctx.exception)
    )

    for_in_index_assign = """
    func main() {
      var arr = [1, 2, 3];
      for x in arr {
        arr[0] = 10;
      }
    }
    """
    with self.assertRaises(SemanticError) as ctx:
      self._check(for_in_index_assign)
    self.assertIn(
      "while it is frozen (for-in loop iteration)", str(ctx.exception)
    )

    for_in_move = """
    func main() {
      var arr = [1, 2, 3];
      for x in arr {
        let y = move arr;
      }
    }
    """
    with self.assertRaises(SemanticError) as ctx:
      self._check(for_in_move)
    self.assertIn(
      "while it is frozen (for-in loop iteration)", str(ctx.exception)
    )

    map_callback_push = """
    func main() {
      var arr = [1, 2, 3];
      let res = arr.map(x -> {
        arr.push(10);
        return x * 2;
      });
    }
    """
    with self.assertRaises(SemanticError) as ctx:
      self._check(map_callback_push)
    self.assertIn("while it is frozen (.map() callback)", str(ctx.exception))

    if_var_unwrap_freeze = """
    func main() {
      var opt: int? = 10;
      if var x ?= opt {
        opt = 20;
        let y = x;
      }
    }
    """
    with self.assertRaises(SemanticError) as ctx:
      self._check(if_var_unwrap_freeze)
    self.assertIn(
      "while it is frozen (active 'if var' unwrap)", str(ctx.exception)
    )

    guard_var_unwrap_freeze = """
    func main() {
      var opt: int? = 10;
      guard var x ?= opt else { return; }
      opt = 20;
      let y = x;
    }
    """
    with self.assertRaises(SemanticError) as ctx:
      self._check(guard_var_unwrap_freeze)
    self.assertIn(
      "while it is frozen (active 'guard var' unwrap)", str(ctx.exception)
    )

    guard_var_nll_ok = """
    func main() {
      var opt: int? = 10;
      guard var x ?= opt else { return; }
      x = 15;
      opt = 20;
    }
    """
    self._check(guard_var_nll_ok)

    let_unwrap_ok = """
    func main() {
      var opt: int? = 10;
      if let x ?= opt {
        opt = 20;
      }
      guard let y ?= opt else { return; }
      opt = 30;
    }
    """
    self._check(let_unwrap_ok)

  def test_deep_shared_ref_and_ref_receiver_mutability(self):
    ref_let_mut_reject = """
    struct Counter { var count: int; }
    impl Counter { var func inc() { self.count += 1; } }
    func main() {
      let r = Ref(Counter { count = 0 });
      r.count = 10;
    }
    """
    with self.assertRaises(SemanticError) as ctx:
      self._check(ref_let_mut_reject)
    self.assertIn("constant Ref variable 'r'", str(ctx.exception))

    ref_let_method_reject = """
    struct Counter { var count: int; }
    impl Counter { var func inc() { self.count += 1; } }
    func main() {
      let r = Ref(Counter { count = 0 });
      r.inc();
    }
    """
    with self.assertRaises(SemanticError) as ctx:
      self._check(ref_let_method_reject)
    self.assertIn("constant variable 'r'", str(ctx.exception))

    ref_var_mut_allow = """
    struct Counter { var count: int; }
    impl Counter { var func inc() { self.count += 1; } }
    func main() {
      var r = Ref(Counter { count = 0 });
      r.count = 10;
      r.inc();
    }
    """
    self._check(ref_var_mut_allow)

    ref_array_mutability = """
    func main() {
      var r_mut = Ref([1, 2, 3]);
      r_mut.push(4);
    }
    """
    self._check(ref_array_mutability)

    ref_array_const_reject = """
    func main() {
      let r_const = Ref([1, 2, 3]);
      r_const.push(4);
    }
    """
    with self.assertRaises(SemanticError) as ctx:
      self._check(ref_array_const_reject)
    self.assertIn("constant variable 'r_const'", str(ctx.exception))

    shared_field_reject = """
    struct Point { var x: int; var y: int; }
    func main() {
      var s = SharedRef(Point { x = 1, y = 2 });
      s.x = 10;
    }
    """
    with self.assertRaises(SemanticError) as ctx:
      self._check(shared_field_reject)
    self.assertIn("deeply immutable 'SharedRef'", str(ctx.exception))

    shared_method_reject = """
    struct Counter { var count: int; }
    impl Counter { var func inc() { self.count += 1; } }
    func main() {
      var s = SharedRef(Counter { count = 0 });
      s.inc();
    }
    """
    with self.assertRaises(SemanticError) as ctx:
      self._check(shared_method_reject)
    self.assertIn("deeply immutable 'SharedRef'", str(ctx.exception))

  def test_closure_stack_capture_escapes(self):
    local_map_ok = """
    struct Point { var x: int; }
    func main() {
      let p = Point { x = 10 };
      let nums = [1, 2, 3];
      let res = nums.map(x -> x + p.x);
    }
    """
    self._check(local_map_ok)

    return_capture_struct_reject = """
    struct Point { var x: int; }
    func make_closure(): () -> int {
      let p = Point { x = 10 };
      return () -> int { return p.x; };
    }
    """
    with self.assertRaises(SemanticError) as ctx1:
      self._check(return_capture_struct_reject)
    self.assertIn("capturing local variable 'p'", str(ctx1.exception))

    return_capture_var_reject = """
    func make_counter(): () -> int {
      var count = 0;
      return () -> int { return count; };
    }
    """
    with self.assertRaises(SemanticError) as ctx2:
      self._check(return_capture_var_reject)
    self.assertIn("capturing local variable 'count'", str(ctx2.exception))

    return_capture_scalar_const_ok = """
    func make_adder(x: int): (int) -> int {
      return (y: int) -> int { return x + y; };
    }
    """
    self._check(return_capture_scalar_const_ok)

    outer_assign_reject = """
    struct Point { var x: int; }
    func main() {
      var cb: () -> int;
      {
        let p = Point { x = 10 };
        cb = () -> int { return p.x; };
      }
    }
    """
    with self.assertRaises(SemanticError) as ctx3:
      self._check(outer_assign_reject)
    self.assertIn(
      "Closure capturing local variable 'p' cannot escape",
      str(ctx3.exception),
    )

    earlier_decl_reject = """
    struct Point { var x: int; }
    func main() {
      var cb: () -> int;
      let p = Point { x = 10 };
      cb = () -> int { return p.x; };
    }
    """
    with self.assertRaises(SemanticError) as ctx4:
      self._check(earlier_decl_reject)
    self.assertIn(
      "Closure capturing local variable 'p' cannot escape",
      str(ctx4.exception),
    )

    box_closure_reject = """
    struct Point { var x: int; }
    func main() {
      let p = Point { x = 10 };
      let r = Ref(() -> int { return p.x; });
    }
    """
    with self.assertRaises(SemanticError) as ctx5:
      self._check(box_closure_reject)
    self.assertIn("inside 'Ref'", str(ctx5.exception))

  def test_enhanced_aliasing_hints(self):
    """Verifies that aliasing conflict and frozen collection diagnostics include actionable hints."""
    # 0. Distinct compile-time constant indices do not alias and are allowed.
    self._check("""
    struct Item { var v: int; }
    func process(var a: Item, b: Item) {}
    func main() {
      var items = [Item { v = 1 }, Item { v = 2 }];
      process(items[0], items[1]);
    }
    """)

    # 1. Dynamic subscript aliasing hint
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      struct Item { var v: int; }
      func process(var a: Item, b: Item) {}
      func main() {
        var items = [Item { v = 1 }, Item { v = 2 }];
        var i = 0;
        var j = 1;
        process(items[i], items[j]);
      }
      """)
    err = str(ctx.exception)
    self.assertIn(
      "Aliasing conflict: cannot mutably borrow an element of 'items'", err
    )
    self.assertIn(
      "Hint: To swap two elements in a collection, use 'items.swap(i, j)'", err
    )

    # 2. Self-field method call aliasing hint
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      struct Entity { var target: Entity?; }
      impl Entity {
        func __init__() { self.target = none; }
        var func update(other: Entity?) { self.target = other; }
        var func self_update() {
          self.update(self.target);
        }
      }
      """)
    err = str(ctx.exception)
    self.assertIn(
      "Aliasing conflict: variable 'self' (or a sub-field) is mutably borrowed",
      err,
    )
    self.assertIn(
      "Hint: Invoking a mutating method on 'self' conflicts with borrowing its field 'self.target'",
      err,
    )

    # 3. Frozen collection in for-in loop hint
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      func main() {
        var nums = [1, 2, 3];
        for n in nums {
          nums.remove(0);
        }
      }
      """)
    err = str(ctx.exception)
    self.assertIn(
      "Cannot invoke mutating method 'remove' on 'nums' while it is frozen (for-in loop iteration)",
      err,
    )
    self.assertIn(
      "Hint: Collections are frozen during iteration to prevent iterator invalidation",
      err,
    )
    self.assertIn("nums.filter(fn, in_place = true)", err)

  def test_reordered_named_arguments_detect_aliasing_conflict(self):
    """Verifies borrow aliasing checks still trigger with reordered named args."""
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      struct Counter {
        var val: int;
      }

      func bump(src: Counter, var dst: Counter): int {
        dst.val = dst.val + src.val;
        return dst.val;
      }

      func main(): int {
        var c = Counter { val = 1 };
        return bump(dst = c, src = c);
      }
      """)
    self.assertIn("Aliasing conflict", str(ctx.exception))

  def test_phase3_ownership_and_move_tracking(self):
    """Verifies lambda move rules, continue move checks, yield RAII across branches, multi-return moves, for-var borrows, and Ref? args."""
    # 1. Lambda reading already-moved outer variable rejected
    with self.assertRaises(SemanticError):
      self._check("""
      func test() {
        let r = Ref(1);
        let r2 = move r;
        let f = () -> int { return r; };
      }
      """)

    # 2. Lambda moving captured outer variable rejected
    with self.assertRaises(SemanticError):
      self._check("""
      func test() {
        let r = Ref(1);
        let f = () -> Ref<int> { return move r; };
      }
      """)

    # 3. Lambda moving its own local variable allowed
    self._check("""
    func consume(x: Ref<int>) {}
    func test() {
      let f = () -> {
        let local_r = Ref(1);
        consume(move local_r);
      };
    }
    """)

    # 4. Continue after moving outer variable without reassignment rejected
    with self.assertRaises(SemanticError):
      self._check("""
      func consume(x: Ref<int>) {}
      func test(flag: bool) {
        var r = Ref(1);
        while flag {
          consume(move r);
          if flag {
            continue;
          }
          r = Ref(2);
        }
      }
      """)

    # 5. Continue after moving loop-local variable allowed
    self._check("""
    func consume(x: Ref<int>) {}
    func test(flag: bool) {
      while flag {
        let local_r = Ref(1);
        consume(move local_r);
        if flag {
          continue;
        }
      }
    }
    """)

    # 6. Branch move must not clear RAII yield check in sibling branch
    with self.assertRaises(SemanticError):
      self._check("""
      func consume(x: Ref<int>) {}
      func gen(flag: bool): Coroutine<int> {
        let r = Ref(1);
        if flag {
          consume(move r);
        } else {
          yield 1;
        }
      }
      """)

    # 7. Multi-return duplicating move-only variable rejected
    with self.assertRaises(SemanticError):
      self._check("""
      func bad(): Ref<int>, Ref<int> {
        let r = Ref(1);
        return r, r;
      }
      """)

    # 8. Moving out of for-var loop binding rejected
    with self.assertRaises(SemanticError):
      self._check("""
      struct Handle { var fd: int; }
      impl Handle { func __del__() {} }
      func test() {
        var arr: [Handle] = [Handle { fd = 1 }];
        for var h in arr {
          let stolen = move h;
        }
      }
      """)

    # 9. Ref<T>? argument move checks + ternary Ref argument checks
    self._check("""
    func take_opt(x: Ref<int>?) {}
    func take_ref(x: Ref<int>) {}
    func test(cond: bool) {
      let a = Ref(1);
      take_opt(move a);
      take_opt(none);
      let r1 = Ref(2);
      let r2 = Ref(3);
      take_ref(cond ? move r1 : move r2);
    }
    """)

    # Non-owning borrow into `Ref<int>?` keeps `b` live and usable.
    self._check("""
    func take_opt(x: Ref<int>?) {}
    func test() {
      let b = Ref(1);
      take_opt(b);
      take_opt(b);
    }
    """)

    with self.assertRaises(SemanticError):
      self._check("""
      func take_ref(x: Ref<int>) {}
      func test(cond: bool) {
        let r1 = Ref(1);
        let r2 = Ref(2);
        take_ref(cond ? r1 : r2);
      }
      """)

    # 10. False move positives fixed: cond ? move r : move r, guard else move+return, if let in loop
    self._check("""
    func consume(x: Ref<int>) {}
    func read_val(x: int): int { return x; }
    func test(cond: bool) {
      let r1 = Ref(1);
      let moved = cond ? move r1 : move r1;

      let r2 = Ref(2);
      guard cond else {
        consume(move r2);
        return;
      }
      let v = read_val(r2);

      while cond {
        if let r3 = Ref(3); true {
          consume(move r3);
        }
      }
    }
    """)

  def test_phase3_deep_mutability_shared_ref_and_encapsulation(self):
    """Verifies SharedRef rebinding vs deref mutation, full lvalue chain immutability, self=, and export encapsulation."""
    # 1. Rebinding var SharedRef itself is allowed
    self._check("""
    func test() {
      var sr = SharedRef(1);
      sr = SharedRef(2);
    }
    """)

    # 2. Mutating nested fields/indices through SharedRef rejected
    with self.assertRaises(SemanticError):
      self._check("""
      struct Inner { var x: int; }
      struct Wrap { var inner: Inner; var arr: [int]; }
      struct Holder { var sr: SharedRef<Wrap>; }
      func test() {
        var h = Holder { sr = SharedRef(Wrap { inner = Inner { x = 1 }, arr = [1] }) };
        h.sr.inner.x = 99;
      }
      """)

    with self.assertRaises(SemanticError):
      self._check("""
      struct Wrap { var arr: [int]; }
      struct Holder { var sr: SharedRef<Wrap>; }
      func test() {
        var h = Holder { sr = SharedRef(Wrap { arr = [1] }) };
        h.sr.arr[0] = 99;
      }
      """)

    # 3. Direct self = ... rejected; self.inner.x and self.arr[0] in immutable func rejected
    with self.assertRaises(SemanticError):
      self._check("""
      struct S { var x: int; }
      impl S {
        var func bad(other: S) { self = other; }
      }
      """)

    with self.assertRaises(SemanticError):
      self._check("""
      struct Inner { var x: int; }
      struct S { var inner: Inner; var arr: [int]; }
      impl S {
        func bad1() { self.inner.x = 42; }
      }
      """)

    with self.assertRaises(SemanticError):
      self._check("""
      struct S { var arr: [int]; }
      impl S {
        func bad2() { self.arr[0] = 99; }
      }
      """)

    # 4. Deep immutability through let array, let nested array, let struct field, and if var
    with self.assertRaises(SemanticError):
      self._check("""
      struct Box { var x: int; }
      func test() {
        let arr = [Box { x = 1 }];
        arr[0].x = 99;
      }
      """)

    with self.assertRaises(SemanticError):
      self._check("""
      func test() {
        let m = [[1, 2]];
        m[0][0] = 99;
      }
      """)

    with self.assertRaises(SemanticError):
      self._check("""
      struct Inner { var x: int; }
      struct Outer { let const_inner: Inner; }
      func test() {
        var o = Outer { const_inner = Inner { x = 1 } };
        o.const_inner.x = 99;
      }
      """)

    with self.assertRaises(SemanticError):
      self._check("""
      struct Box { var x: int; }
      struct Holder { let const_opt: Box?; }
      func test() {
        var h = Holder { const_opt = Box { x = 1 } };
        if var b ?= h.const_opt {
          b.x = 99;
        }
      }
      """)

    # 5. var func, var param, and collection mutator through let field rejected
    with self.assertRaises(SemanticError):
      self._check("""
      struct Counter { var n: int; }
      impl Counter { var func inc() { self.n += 1; } }
      struct Outer { let c: Counter; }
      func test() {
        var o = Outer { c = Counter { n = 0 } };
        o.c.inc();
      }
      """)

    with self.assertRaises(SemanticError):
      self._check("""
      struct Box { var x: int; }
      struct Outer { let b: Box; }
      func bump(var b: Box) { b.x += 1; }
      func test() {
        var o = Outer { b = Box { x = 0 } };
        bump(o.b);
      }
      """)

    with self.assertRaises(SemanticError):
      self._check("""
      struct Outer { let arr: [int]; }
      func test() {
        var o = Outer { arr = [1] };
        o.arr.push(2);
      }
      """)

    # 6. export { ... } manifest preserves imported struct encapsulation
    import os
    import tempfile

    with tempfile.TemporaryDirectory() as tmpdir:
      mod_path = os.path.join(tmpdir, "encap_mod.sp")
      main_path = os.path.join(tmpdir, "main.sp")
      with open(mod_path, "w") as f:
        f.write("""
        struct Secret {
          var val: int;
        }
        impl Secret {
          func __init__(v: int) {
            self.val = v;
          }
        }
        export { Secret }
        """)
      main_code = """
      import encap_mod;
      func test() {
        var s = encap_mod.Secret(10);
        s.val = 99;
      }
      """
      with open(main_path, "w") as f:
        f.write(main_code)
      with self.assertRaises(SemanticError) as ctx_enc:
        self._check(main_code, source_file_path=main_path)
      self.assertIn("encapsulated struct 'Secret'", str(ctx_enc.exception))

  def test_implicit_copy_boundary_flat_vs_nontrivial(self):
    """Verifies flat structs/fixed arrays copy implicitly while dynamic collections require move/copy."""
    # Allowed: flat structs, nested flat structs, String, fixed [int; 2], proto handle
    self._check("""
    struct Point { var x: float; var y: float; }
    struct Rect { var origin: Point; var label: String; var bounds: [int; 2]; }
    proto Enemy { var hp: int; }
    func ok() {
      var a = Arena();
      let p1 = Point { x = 1.0, y = 2.0 };
      let p2 = p1;
      let r1 = Rect { origin = p1, label = "box", bounds = [1, 2] };
      let r2 = r1;
      let e1 = Enemy { hp = 10 } in a;
      let e2 = e1;
    }
    """)

    # Rejected: escaping dynamic array without explicit copy (param/field)
    with self.assertRaises(SemanticError) as ctx1:
      self._check("""
      struct Holder { var xs: [int] = []; }
      func bad(a: [int]): Holder {
        return Holder { xs = a };
      }
      """)
    self.assertIn(
      "Cannot move borrowed parameter 'a' of non-trivial type '[int]'",
      str(ctx1.exception),
    )
    self.assertNotIn("'move a'", str(ctx1.exception))

    # Rejected: escaping map without explicit copy (param)
    with self.assertRaises(SemanticError) as ctx2:
      self._check("""
      struct Holder { var m: [String: int] = {}; }
      func bad(m: [String: int]): Holder {
        return Holder { m = m };
      }
      """)
    self.assertIn(
      "Cannot move borrowed parameter 'm' of non-trivial type '[String: int]'",
      str(ctx2.exception),
    )
    self.assertNotIn("'move m'", str(ctx2.exception))

    # Rejected: escaping struct containing dynamic array without explicit copy (param)
    with self.assertRaises(SemanticError) as ctx3:
      self._check("""
      struct Bag { var items: [String]; }
      func bad(b1: Bag): [Bag] {
        return [b1];
      }
      """)
    self.assertIn(
      "Cannot move borrowed parameter 'b1' of non-trivial type 'Bag'",
      str(ctx3.exception),
    )
    self.assertNotIn("'move b1'", str(ctx3.exception))

    # Rejected: returning borrowed dynamic array without explicit copy
    with self.assertRaises(SemanticError) as ctx4:
      self._check("""
      func bad(items: [int]): [int] {
        return items;
      }
      """)
    self.assertIn("use 'copy items' explicitly", str(ctx4.exception))

    # Allowed: explicit move and explicit copy on collections, structs, fields, params, Ref<T>
    self._check("""
    struct Bag { var items: [String]; }
    func dup_param(items: [int]): [int] {
      return copy items;
    }
    func ok() {
      let a: [int] = [1, 2];
      let b = copy a;
      let c = move a;
      let bag = Bag { items = ["a"] };
      let bag2 = copy bag;
      let items_copy = copy bag.items;
      let r = Ref(42);
      let r2 = copy r;
    }
    """)

  def test_copy_dunder_validation_and_semantics(self):
    """Verifies __copy__() signature checks, opt-out of implicit copy, RAII copy, and inheritance."""
    # Valid custom __copy__ on flat struct requires explicit copy on escape
    with self.assertRaises(SemanticError) as ctx_flat:
      self._check("""
      struct Token { var id: int; }
      impl Token {
        func __copy__(): Token {
          return Token { id = self.id + 1 };
        }
      }
      func bad(t1: Token): Token {
        return t1;
      }
      """)
    self.assertIn("Cannot implicitly copy", str(ctx_flat.exception))

    # Explicit copy works on custom __copy__ and RAII (__del__ + __copy__) structs
    self._check("""
    struct Resource { var id: int; }
    impl Resource {
      func __del__() {}
      func __copy__(): Resource {
        return Resource { id = self.id };
      }
    }
    func ok() {
      let r1 = Resource { id = 1 };
      let r2 = copy r1;
    }
    """)

    # Manual invocation x.__copy__() rejected
    with self.assertRaises(SemanticError) as ctx_manual:
      self._check("""
      struct Token { var id: int; }
      impl Token {
        func __copy__(): Token { return Token { id = self.id }; }
      }
      func bad() {
        let t = Token { id = 1 };
        let t2 = t.__copy__();
      }
      """)
    self.assertIn("cannot be manually invoked", str(ctx_manual.exception))

    # Invalid signatures: static, var func, parameters, wrong return type, proto
    for bad_code, expected in [
      (
        "struct S { var x: int; }\nimpl S { static func __copy__(): S { return S { x = 0 }; } }",
        "cannot be static",
      ),
      (
        "struct S { var x: int; }\nimpl S { var func __copy__(): S { return S { x = self.x }; } }",
        "cannot be declared 'var func'",
      ),
      (
        "struct S { var x: int; }\nimpl S { func __copy__(n: int): S { return S { x = n }; } }",
        "must take 0 parameters",
      ),
      (
        "struct S { var x: int; }\nimpl S { func __copy__(): int { return self.x; } }",
        "must return 'S'",
      ),
      (
        "proto P { var x: int; }\nimpl P { func __copy__(): P { return self; } }",
        "cannot be defined on a 'proto' struct",
      ),
    ]:
      with self.assertRaises(SemanticError) as ctx_sig:
        self._check(bad_code)
      self.assertIn(expected, str(ctx_sig.exception))

    # Inheritance: Child : Parent does NOT auto-synthesize copy when Parent defines __copy__
    with self.assertRaises(SemanticError) as ctx_inh:
      self._check("""
      struct Parent { var x: int; }
      impl Parent {
        func __copy__(): Parent { return Parent { x = self.x }; }
      }
      struct Child : Parent { var y: int; }
      func bad() {
        let c = Child { x = 1, y = 2 };
        let c2 = copy c;
      }
      """)
    self.assertIn(
      "parent struct defines custom '__copy__'", str(ctx_inh.exception)
    )

  def test_copy_rejected_on_uncopyable_types_and_allowed_across_yield(self):
    """Verifies copy rejection on proto/SharedRef/Arena/RAII and yield safety for [int]."""
    # proto rejected at top level, but allowed inside struct/array fields
    with self.assertRaises(SemanticError) as ctx_proto:
      self._check("""
      proto Enemy { var hp: int; }
      func bad() {
        var a = Arena();
        let e = Enemy { hp = 10 } in a;
        let e2 = copy e;
      }
      """)
    self.assertIn("use 'clone'", str(ctx_proto.exception))

    self._check("""
    proto Enemy { var hp: int; }
    struct Squad { var members: [Enemy]; }
    func ok() {
      var a = Arena();
      let e = Enemy { hp = 10 } in a;
      let s1 = Squad { members = [e] };
      let s2 = copy s1;
    }
    """)

    # SharedRef rejected
    with self.assertRaises(SemanticError) as ctx_sr:
      self._check("""
      func bad() {
        let s = SharedRef(10);
        let s2 = copy s;
      }
      """)
    self.assertIn("call '.share()'", str(ctx_sr.exception))

    # Arena rejected
    with self.assertRaises(SemanticError) as ctx_arena:
      self._check("""
      func bad() {
        var a = Arena();
        let a2 = copy a;
      }
      """)
    self.assertIn("is not copyable", str(ctx_arena.exception))

    # RAII struct without __copy__ rejected
    with self.assertRaises(SemanticError) as ctx_raii:
      self._check("""
      struct Handle { var fd: int; }
      impl Handle { func __del__() {} }
      func bad() {
        let h = Handle { fd = 1 };
        let h2 = copy h;
      }
      """)
    self.assertIn("defines '__del__'", str(ctx_raii.exception))

    # Coroutine yield still permits local [int] and plain structs containing [int]
    self._check("""
    struct Bag { var items: [int]; }
    func gen(): Coroutine<int> {
      var xs: [int] = [1, 2];
      let b = Bag { items = [3] };
      yield xs[0];
      yield b.items[0];
    }
    """)

  def test_struct_type_alias_not_flagged_as_implicit_copy(self):
    """Module/local struct type aliases are compile-time types, not values."""
    self._check("""
    struct Bag { var items: [int] = []; }
    let BagAlias = Bag;
    func ok() {
      let b = BagAlias { items = [1, 2] };
      let _ = b.items.size();
    }
    """)

  def test_diverging_branch_move_does_not_poison_after_if_or_match(self):
    """Moves inside unconditionally returning if/match arms do not affect fallthrough."""
    self._check("""
    struct Bag { var items: [int] = []; }

    func ok_if_return(cond: bool): [Bag] {
      var out: [Bag] = [];
      let b = Bag { items = [1] };
      if cond {
        out.push(move b);
        return out;
      }
      out.push(move b);
      return out;
    }

    func ok_if_else_return(cond: bool): [Bag] {
      var out: [Bag] = [];
      let b = Bag { items = [1] };
      if cond {
        out.push(move b);
        return out;
      } else {
        let _ = b.items.size();
      }
      out.push(move b);
      return out;
    }

    func ok_match_return(code: int): [Bag] {
      var out: [Bag] = [];
      let b = Bag { items = [1] };
      match code {
        1 -> {
          out.push(move b);
          return out;
        },
        ... -> {},
      }
      out.push(move b);
      return out;
    }
    """)

  def test_local_borrows_nll_and_mutability_rules(self):
    """Verifies NLL local borrows on structs/collections and mutability/rebinding checks."""
    # Valid: immutable & mutable borrows with NLL unfreezing after last use
    # (including mutable borrow over nested member-access chains and copy self)
    self._check("""
    struct Player { var hp: int = 10; }
    impl Player {
      func clone_self(): Player {
        return copy self;
      }
    }
    struct Store { var players: [Player] = []; }
    struct State { var store: Store = Store {}; }
    impl State {
      var func heal_first() {
        var p = self.store.players[0];
        p.hp += 5;
      }
    }
    func ok() {
      var players: [Player] = [Player { hp = 20 }];
      let view = players[0];
      let _ = view.hp;
      // NLL unfreezes `players` after `view`'s last use:
      var p = players[0];
      p.hp -= 5;
      // NLL unfreezes `players` after `p`'s last use:
      players.push(Player { hp = 30 });
    }
    """)

    # Rejected: mutating parent while local borrow is still live
    with self.assertRaises(SemanticError) as ctx_frozen:
      self._check("""
      struct Player { var hp: int = 10; }
      func bad() {
        var players: [Player] = [Player { hp = 20 }];
        let p = players[0];
        players.push(Player { hp = 30 });
        let _ = p.hp;
      }
      """)
    self.assertIn("active local borrow", str(ctx_frozen.exception))

    # Rejected: mutable `var` borrow of immutable `let` variable
    with self.assertRaises(SemanticError) as ctx_immut:
      self._check("""
      struct Player { var hp: int = 10; }
      func bad() {
        let p1 = Player { hp = 20 };
        var p2 = p1;
        p2.hp = 5;
      }
      """)
    self.assertIn(
      "Cannot mutably borrow immutable variable", str(ctx_immut.exception)
    )

    # Rejected: whole-variable reassignment on borrowed local
    with self.assertRaises(SemanticError) as ctx_rebind:
      self._check("""
      struct Player { var hp: int = 10; }
      func bad() {
        var players: [Player] = [Player { hp = 20 }];
        var p = players[0];
        p = Player { hp = 99 };
      }
      """)
    self.assertIn(
      "Cannot reassign borrowed local variable", str(ctx_rebind.exception)
    )

    # Rejected: returning borrowed local without explicit copy
    with self.assertRaises(SemanticError) as ctx_ret:
      self._check("""
      struct Player { var hp: int = 10; }
      func bad(): Player {
        var players: [Player] = [Player { hp = 20 }];
        let p = players[0];
        return p;
      }
      """)
    self.assertIn("use 'copy p' explicitly", str(ctx_ret.exception))

  def test_implicit_move_at_owning_sinks_and_zero_copy_hint(self):
    """Verifies implicit move for owned non-RAII locals and zero-copy-first hint."""
    # Valid: owned locals implicitly move into push, struct literal, array literal
    self._check("""
    struct Row { var cells: [int] = []; }
    struct Grid { var rows: [Row] = []; }
    func ok(): Grid {
      var rows: [Row] = [];
      for _ in range(3) {
        var cells: [int] = [1, 2];
        let r = Row { cells = cells };
        rows.push(r);
      }
      return Grid { rows = rows };
    }
    """)

    # Rejected: reuse after implicit move includes zero-copy-first hint
    with self.assertRaises(SemanticError) as ctx_reuse:
      self._check("""
      func bad() {
        var rows: [[int]] = [];
        var row: [int] = [1, 2];
        rows.push(row);
        let _ = row.size();
      }
      """)
    msg = str(ctx_reuse.exception)
    self.assertIn("Use of moved variable 'row'", msg)
    self.assertIn("Use it before the move, borrow it from its new owner", msg)

    # Rejected: cannot implicitly move outer-loop variable inside loop
    with self.assertRaises(SemanticError) as ctx_loop:
      self._check("""
      func bad() {
        var rows: [[int]] = [];
        var outer: [int] = [1, 2];
        for _ in range(2) {
          rows.push(outer);
        }
      }
      """)
    self.assertIn(
      "Cannot move outer-loop variable 'outer' of non-trivial type '[int]'",
      str(ctx_loop.exception),
    )
    self.assertNotIn("'move outer'", str(ctx_loop.exception))

    # Rejected: RAII (__del__) and SharedRef still require explicit move/.share()
    with self.assertRaises(SemanticError) as ctx_raii:
      self._check("""
      struct Handle { var fd: int; }
      impl Handle { func __del__() {} }
      func bad() {
        var hs: [Handle] = [];
        let h = Handle { fd = 1 };
        hs.push(h);
      }
      """)
    self.assertIn(
      "Cannot copy move-only type 'Handle'", str(ctx_raii.exception)
    )

  def test_escaping_closure_copyable_and_ref_soundness(self):
    """Escaping closures may capture immutable copyable values (String/enum/Range) but not unique Ref<T>."""
    self._check("""
    enum Dir { North, South }
    struct Data { var n: int; }
    func make_greeter(): () -> String {
      let msg = "hello";
      return () -> String { return msg; };
    }
    func make_dir_fn(): () -> Dir {
      let d = Dir.North;
      return () -> Dir { return d; };
    }
    func make_shared_reader(): () -> int {
      let s = SharedRef(Data { n = 7 });
      return () -> int { return s.n; };
    }
    """)

    # Soundness: unique Ref<T> drops on function exit and must not escape in a
    # borrowing closure.
    with self.assertRaises(SemanticError) as ctx_ref:
      self._check("""
      struct Res { var n: int; }
      impl Res { func __del__() {} }
      func make_dangling(): () -> int {
        let r = Ref(Res { n = 42 });
        return () -> int { return r.n; };
      }
      """)
    self.assertIn(
      "Cannot return closure capturing local variable 'r'",
      str(ctx_ref.exception),
    )

  def test_constant_index_pairwise_borrows(self):
    """Distinct compile-time constant indices do not alias; duplicates and dynamic/negative indices still conflict."""
    self._check("""
    struct Player { var hp: int; }
    let FIRST = 0;
    let SECOND = 1;
    func duel(var a: Player, var b: Player) {
      let tmp = a.hp;
      a.hp = b.hp;
      b.hp = tmp;
    }
    func main() {
      var ps = [Player { hp = 10 }, Player { hp = 20 }];
      duel(ps[0], ps[1]);
      duel(ps[FIRST], ps[SECOND]);
      var mp: [String: Player] = {"a": Player { hp = 1 }, "b": Player { hp = 2 }};
      duel(mp["a"], mp["b"]);
    }
    """)

    # Same constant index must still fail.
    with self.assertRaises(SemanticError) as ctx_same:
      self._check("""
      struct Player { var hp: int; }
      func duel(var a: Player, var b: Player) {}
      func main() {
        var ps = [Player { hp = 10 }, Player { hp = 20 }];
        duel(ps[0], ps[0]);
      }
      """)
    self.assertIn("Aliasing conflict", str(ctx_same.exception))

    # Constant + dynamic index must still fail.
    with self.assertRaises(SemanticError) as ctx_dyn:
      self._check("""
      struct Player { var hp: int; }
      func duel(var a: Player, var b: Player) {}
      func main() {
        var ps = [Player { hp = 10 }, Player { hp = 20 }];
        var i = 1;
        duel(ps[0], ps[i]);
      }
      """)
    self.assertIn("Aliasing conflict", str(ctx_dyn.exception))

    # Container push + constant index must still fail (buffer reallocation).
    with self.assertRaises(SemanticError) as ctx_push:
      self._check("""
      struct Player { var hp: int; }
      func main() {
        var ps = [Player { hp = 10 }];
        ps.push(ps[0]);
      }
      """)
    self.assertIn("Aliasing conflict", str(ctx_push.exception))

  def test_phase2_structured_hints_provenance_and_spans(self):
    """Verifies tailored hints, explicit move lines, loop-move spans, and @arena_safe impl spans."""
    from antlr4 import CommonTokenStream, InputStream

    from sapphire.parser.ast_builder import ASTBuilder
    from sapphire.parser.gen.SapphireLexer import SapphireLexer
    from sapphire.parser.gen.SapphireParser import SapphireParser
    from sapphire.semantics.type_checker import TypeChecker

    def _run_checker(src: str):
      tree = SapphireParser(
        CommonTokenStream(SapphireLexer(InputStream(src)))
      ).program()
      ast = ASTBuilder().visit(tree)
      checker = TypeChecker(source_file_path="test.sp", source_content=src)
      with contextlib.suppress(SemanticError):
        checker.check(ast)
      return checker

    # 1. Scoped local borrow freeze names holder variable and last-use line (no unwrap/loop hint).
    c1 = _run_checker("""
struct Pos { var x: int = 0; }
func main() {
  var a = Pos { x = 1 };
  let b = a;
  a.x = 2;
  print(String.from(b.x));
}
""")
    self.assertEqual(len(c1.diagnostics), 1)
    d1 = c1.diagnostics[0]
    self.assertEqual(d1.code, "E_FROZEN_LVALUE")
    self.assertIsNotNone(d1.hint)
    assert d1.hint is not None
    self.assertIn("'b'", d1.hint)
    self.assertIn("line 7", d1.hint)
    self.assertIn("copy a", d1.hint)
    self.assertNotIn("unwrapped/iterated", d1.hint)

    # 2. Explicit use-after-move reports exact move line in structured hint.
    c2 = _run_checker("""
struct Handle { var id: int; }
impl Handle { func __del__() {} }
func main() {
  let h = Handle { id = 1 };
  let h2 = move h;
  print(String.from(h.id));
}
""")
    self.assertEqual(len(c2.diagnostics), 1)
    d2 = c2.diagnostics[0]
    self.assertEqual(d2.code, "E_USE_AFTER_MOVE")
    self.assertIsNotNone(d2.hint)
    assert d2.hint is not None
    self.assertIn("line 6", d2.hint)

    # 3. Move inside a loop points caret to the move statement (line 7), not `for` (line 6).
    c3 = _run_checker("""
struct Handle { var id: int; }
impl Handle { func __del__() {} }
func main() {
  let h = Handle { id = 1 };
  for _ in range(3) {
    let x = move h;
  }
}
""")
    self.assertEqual(len(c3.diagnostics), 1)
    d3 = c3.diagnostics[0]
    self.assertEqual(d3.code, "E_USE_AFTER_MOVE")
    self.assertEqual(d3.line, 7)
    self.assertIsNotNone(d3.hint)

    # 4. for-in collection mutation classifies as E_FROZEN_LVALUE with structured hint.
    c4 = _run_checker("""
func main() {
  var nums = [1, 2, 3];
  for n in nums {
    nums.push(n);
  }
}
""")
    self.assertEqual(len(c4.diagnostics), 1)
    d4 = c4.diagnostics[0]
    self.assertEqual(d4.code, "E_FROZEN_LVALUE")
    self.assertIsNotNone(d4.hint)
    assert d4.hint is not None
    self.assertIn("nums.filter(fn, in_place = true)", d4.hint)

    # 5. @arena_safe error points to `impl Entity for Goblin` (line 4), not `proto Goblin` (line 3).
    c5 = _run_checker("""
trait Entity { func hp(): int; }
proto Goblin { var health: int = 10; }
impl Entity for Goblin {
  func hp(): int { return self.health; }
}
""")
    self.assertEqual(len(c5.diagnostics), 1)
    self.assertEqual(c5.diagnostics[0].line, 4)

    # 6. Coroutine RAII across yield includes structured inner-block hint.
    c6 = _run_checker("""
struct Res { var id: int; }
impl Res { func __del__() {} }
func gen(): Coroutine<int> {
  let r = Res { id = 1 };
  yield 1;
  print(String.from(r.id));
}
""")
    self.assertEqual(len(c6.diagnostics), 1)
    self.assertIsNotNone(c6.diagnostics[0].hint)
    assert c6.diagnostics[0].hint is not None
    self.assertIn("{ ... }", c6.diagnostics[0].hint)

  def test_phase3_related_spans_and_error_type_cascade_suppression(self):
    from antlr4 import CommonTokenStream, InputStream

    from sapphire.parser.ast_builder import ASTBuilder
    from sapphire.parser.gen.SapphireLexer import SapphireLexer
    from sapphire.parser.gen.SapphireParser import SapphireParser

    def _run_checker(code: str) -> TypeChecker:
      stream = CommonTokenStream(SapphireLexer(InputStream(code)))
      parser = SapphireParser(stream)
      tree = parser.program()
      self.assertEqual(parser.getNumberOfSyntaxErrors(), 0)
      ast = ASTBuilder().visit(tree)
      checker = TypeChecker(source_file_path="test.sp", source_content=code)
      with contextlib.suppress(SemanticError):
        checker.check(ast)
      return checker

    # 1. Local borrow freeze emits related spans for borrow creation & last use.
    c1 = _run_checker("""
struct Pos { var x: int; }
func main() {
  var a = Pos { x = 1 };
  let b = a;
  a.x = 2;
  print(String.from(b.x));
}
""")
    self.assertEqual(len(c1.diagnostics), 1)
    rel1 = c1.diagnostics[0].related
    self.assertEqual(len(rel1), 2)
    self.assertIn("borrow 'b' created here", rel1[0].message)
    self.assertEqual(rel1[0].line, 5)
    self.assertIn("borrow 'b' last used here", rel1[1].message)
    self.assertEqual(rel1[1].line, 7)

    # 2. Use-after-move emits a related span pointing to the move line.
    c2 = _run_checker("""
struct Handle { var id: int; }
impl Handle { func __del__() {} }
func main() {
  let h = Handle { id = 1 };
  let h2 = move h;
  print(String.from(h.id));
}
""")
    self.assertEqual(len(c2.diagnostics), 1)
    rel2 = c2.diagnostics[0].related
    self.assertEqual(len(rel2), 1)
    self.assertIn("value 'h' moved here", rel2[0].message)
    self.assertEqual(rel2[0].line, 6)

    # 3. Module-global reentrancy emits a related span for the callee mutation.
    c3 = _run_checker("""
var items: [int] = [1, 2];
func mutate(xs: [int]) {
  items.push(3);
}
func main() {
  mutate(items);
}
""")
    self.assertEqual(len(c3.diagnostics), 1)
    rel3 = c3.diagnostics[0].related
    self.assertTrue(
      any(
        "mutated here in 'mutate'" in r.message and r.line == 4 for r in rel3
      ),
      rel3,
    )

    # 4. null/nil/None typo gives 'none' hint and does NOT cascade to return error.
    c4 = _run_checker("""
func find(): int? {
  return null;
}
""")
    self.assertEqual(len(c4.diagnostics), 1)
    self.assertIn("'none'", c4.diagnostics[0].message)
    self.assertIn("null", c4.diagnostics[0].message)

    # 5. if var unwrap freeze emits related spans for unwrap creation & last use.
    c5 = _run_checker("""
func main() {
  var opt: int? = 10;
  if var x ?= opt {
    opt = 20;
    print(String.from(x));
  }
}
""")
    self.assertEqual(len(c5.diagnostics), 1)
    rel5 = c5.diagnostics[0].related
    self.assertTrue(
      any("mutable unwrap 'x' created here" in r.message for r in rel5)
    )

    # 6. Non-movable owning-sink diagnostics name exact reason without 'move' hint.
    non_movable_cases = [
      (
        "struct P { var x: int; }\n"
        "impl P { func push_self(var dst: [P]) { dst.push(self); } }\n",
        "Cannot move receiver 'self'",
      ),
      (
        "struct P { var x: int; }\n"
        "func f() {\n"
        "  var a = P { x = 1 };\n"
        "  let b = a;\n"
        "  var dst: [P] = [];\n"
        "  dst.push(b);\n"
        "}\n",
        "Cannot move borrowed local variable 'b'",
      ),
      (
        "struct P { var x: int; }\n"
        "func f() {\n"
        "  var opt: P? = P { x = 1 };\n"
        "  var dst: [P] = [];\n"
        "  if var p ?= opt { dst.push(p); }\n"
        "}\n",
        "Cannot move borrowed unwrap binding 'p'",
      ),
      (
        "struct P { var x: int; }\n"
        "func f() {\n"
        "  let p = P { x = 1 };\n"
        "  var dst: [P] = [];\n"
        "  let nums = [1];\n"
        "  let _ = nums.map(n -> { dst.push(p); return n; });\n"
        "}\n",
        "Cannot move captured outer variable 'p'",
      ),
      (
        "struct P { var x: int; }\n"
        "func f() {\n"
        "  let p = P { x = 1 };\n"
        "  var dst: [P] = [];\n"
        "  for _ in range(2) { dst.push(p); }\n"
        "}\n",
        "Cannot move outer-loop variable 'p'",
      ),
    ]
    for src, expected_substr in non_movable_cases:
      ck = _run_checker(src)
      self.assertTrue(
        any(
          expected_substr in d.message and "'copy " in d.message
          for d in ck.diagnostics
        ),
        f"Expected {expected_substr!r}, got {[d.message for d in ck.diagnostics]}",
      )

  def test_sem4_if_let_guard_let_read_freezes_and_container_get_borrowed(self):
    """SEM-4: if/guard let read-freezes non-copy sources and treats .get() as borrowed."""
    # 1. Reassigning opt while `if let` borrow of RAII struct is live -> error
    with self.assertRaises(SemanticError) as ctx_if:
      self._check("""
      struct Res { var id: int; }
      impl Res { func __del__() {} }
      func main() {
        var opt: Res? = Res { id = 5 };
        if let r ?= opt {
          opt = none;
          let x = r.id;
        }
      }
      """)
    self.assertIn("frozen", str(ctx_if.exception).lower())

    # 2. Reassigning opt while `guard let` borrow of RAII struct is live -> error
    with self.assertRaises(SemanticError) as ctx_guard:
      self._check("""
      struct Res { var id: int; }
      impl Res { func __del__() {} }
      func main() {
        var opt: Res? = Res { id = 5 };
        guard let r ?= opt else { return; }
        opt = none;
        let x = r.id;
      }
      """)
    self.assertIn("frozen", str(ctx_guard.exception).lower())

    # 3. NLL post-last-use mutation, copyable primitive, multiple `if let`, and
    #    terminating early-return branch unfreeze all remain allowed
    self._check("""
    struct Res { var id: int; }
    impl Res { func __del__() {} }
    func main(flag: bool) {
      var opt: Res? = Res { id = 5 };
      if let r ?= opt {
        let id = r.id;
        opt = none;
      }
      var opt2: Res? = Res { id = 7 };
      if let r1 ?= opt2 {
        if let r2 ?= opt2 {
          let sum = r1.id + r2.id;
        }
      }
      var opt3: Res? = Res { id = 9 };
      if let r3 ?= opt3 {
        if flag {
          opt3 = none;
          return;
        }
        let id3 = r3.id;
      }
      var nopt: int? = 42;
      if let n ?= nopt {
        nopt = none;
        let y = n + 1;
      }
    }
    """)

    # 4. `if let r ?= m.get("a") { let stolen = move r; }` must be rejected
    with self.assertRaises(SemanticError) as ctx_move_get:
      self._check("""
      struct Res { var id: int; }
      impl Res { func __del__() {} }
      func main() {
        var m: [String: Res] = {"a": Res { id = 4 }};
        if let r ?= m.get("a") {
          let stolen = move r;
        }
      }
      """)
    self.assertIn(
      "Cannot move out of borrowed unwrap binding 'r'",
      str(ctx_move_get.exception),
    )

    # 5. Simultaneous `if var b ?= m.get("a")` + `if let b2 ?= m.get("a")` -> error
    with self.assertRaises(SemanticError) as ctx_alias_get:
      self._check("""
      struct Box { var v: int; }
      func main() {
        var m: [String: Box] = {"a": Box { v = 1 }};
        if var b ?= m.get("a") {
          if let b2 ?= m.get("a") {
            b.v = 2;
            let x = b2.v;
          }
        }
      }
      """)
    self.assertIn("frozen", str(ctx_alias_get.exception).lower())

    # 6. Clearing map while `if let r ?= m.get("a")` borrow is live -> error
    with self.assertRaises(SemanticError) as ctx_clear_get:
      self._check("""
      struct Res { var id: int; }
      impl Res { func __del__() {} }
      func main() {
        var m: [String: Res] = {"a": Res { id = 4 }};
        if let r ?= m.get("a") {
          m.clear();
          let x = r.id;
        }
      }
      """)
    self.assertIn("frozen", str(ctx_clear_get.exception).lower())

    # 7. Using move-only `m.get("a")` in an owning literal/sink -> error
    with self.assertRaises(SemanticError) as ctx_arr_get:
      self._check("""
      struct Res { var id: int; }
      impl Res { func __del__() {} }
      func main() {
        var m: [String: Res] = {"a": Res { id = 4 }};
        let xs: [Res?] = [m.get("a")];
      }
      """)
    self.assertIn(".get()", str(ctx_arr_get.exception))

    with self.assertRaises(SemanticError) as ctx_struct_get:
      self._check("""
      struct Res { var id: int; }
      impl Res { func __del__() {} }
      struct Box { var opt: Res?; }
      func main() {
        var m: [String: Res] = {"a": Res { id = 4 }};
        let b = Box { opt = m.get("a") };
      }
      """)
    self.assertIn(".get()", str(ctx_struct_get.exception))

  def test_sem12_while_cond_move_and_live_closure_move_rejected(self):
    """SEM-12: while-condition moves survive false exit; live closures block moving captures."""
    # 1. Move in `while` condition masked by reassignment in body -> use-after-move
    with self.assertRaises(SemanticError) as ctx_while:
      self._check("""
      struct Res { var id: int; }
      impl Res { func __del__() {} }
      func check_res(r: Res): bool { return false; }
      func main() {
        var r = Res { id = 1 };
        while check_res(move r) {
          r = Res { id = 2 };
        }
        let x = r.id;
      }
      """)
    self.assertIn("Use of moved variable 'r'", str(ctx_while.exception))

    # 2. Explicit move of RAII variable captured by live closure -> error
    with self.assertRaises(SemanticError) as ctx_clos_move:
      self._check("""
      struct Res { var id: int; }
      impl Res { func __del__() {} }
      func consume(r: Res) {}
      func main() {
        var r = Res { id = 1 };
        let f = () -> r.id;
        consume(move r);
        let x = f();
      }
      """)
    self.assertIn("live closure 'f'", str(ctx_clos_move.exception))

    # 3. Implicit move of non-trivial struct captured by live closure -> error
    with self.assertRaises(SemanticError) as ctx_imp_move:
      self._check("""
      struct Box { var v: int; }
      func sink(var dst: [Box], b: Box) { dst.push(copy b); }
      func main() {
        var b = Box { v = 1 };
        var dst: [Box] = [];
        let f = () -> b.v;
        dst.push(b);
        let x = f();
      }
      """)
    self.assertIn("live closure 'f'", str(ctx_imp_move.exception))

    # 4. Closure pushed into array still blocks moving captured variable while array live
    with self.assertRaises(SemanticError) as ctx_arr_clos:
      self._check("""
      struct Res { var id: int; }
      impl Res { func __del__() {} }
      func consume(r: Res) {}
      func main() {
        var cbs: [() -> int] = [];
        var r = Res { id = 1 };
        cbs.push(() -> r.id);
        consume(move r);
        let x = cbs[0]();
      }
      """)
    self.assertIn("live closure 'cbs'", str(ctx_arr_clos.exception))

    # 5. Positive: moving after closure's last use and mutating captured `var`
    #    without moving remain allowed under NLL
    self._check("""
    struct Res { var id: int; }
    impl Res { func __del__() {} }
    func consume(r: Res) {}
    func main() {
      var r = Res { id = 1 };
      let f = () -> r.id;
      let a = f();
      consume(move r);

      var count = 0;
      let read = () -> count;
      count = 5;
      let b = read();
    }
    """)

  def test_container_get_scoped_local_borrow_aot_safety_invariants(self):
    """Validates all 5 native AOT safety invariants for `let`/`var x = c.get(k)`."""
    # 1. Structural mutation rejected while `let x = map.get(k)` is live, allowed after last use.
    with self.assertRaises(SemanticError) as ctx_mut:
      self._check("""
      struct Unit { var hp: int; }
      func main() {
        var m: [String: Unit] = {"a": Unit { hp = 10 }};
        let u = m.get("a");
        m.remove("a");
        if let inner ?= u {
          print(String.from(inner.hp));
        }
      }
      """)
    self.assertIn("frozen", str(ctx_mut.exception))

    self._check("""
    struct Unit { var hp: int; }
    func main() {
      var m: [String: Unit] = {"a": Unit { hp = 10 }};
      let u = m.get("a");
      if let inner ?= u {
        print(String.from(inner.hp));
      }
      m.remove("a");
    }
    """)

    # 2. Whole-variable rebinding of borrowed `.get()` local is rejected.
    with self.assertRaises(SemanticError) as ctx_rebind:
      self._check("""
      struct Unit { var hp: int; }
      func main() {
        var m: [String: Unit] = {"a": Unit { hp = 10 }};
        var u = m.get("a");
        u = none;
      }
      """)
    self.assertIn(
      "Cannot reassign borrowed local variable 'u'", str(ctx_rebind.exception)
    )

    # 3. `var x = map.get(k)` rejects immutable / SharedRef maps and blocks concurrent reads.
    with self.assertRaises(SemanticError) as ctx_let_map:
      self._check("""
      struct Unit { var hp: int; }
      func main() {
        let m: [String: Unit] = {"a": Unit { hp = 10 }};
        var u = m.get("a");
      }
      """)
    self.assertIn(
      "Cannot mutably borrow immutable variable 'm'", str(ctx_let_map.exception)
    )

    with self.assertRaises(SemanticError) as ctx_shared:
      self._check("""
      struct Unit { var hp: int; }
      func main() {
        var m = SharedRef({"a": Unit { hp = 10 }});
        var u = m.get("a");
      }
      """)
    self.assertIn("SharedRef", str(ctx_shared.exception))

    # 4. Escaping `return x`, `move x`, or storing without `copy` is rejected.
    with self.assertRaises(SemanticError) as ctx_ret:
      self._check("""
      struct Unit { var hp: int; }
      func leak(): Unit? {
        var m: [String: Unit] = {"a": Unit { hp = 10 }};
        let u = m.get("a");
        return u;
      }
      """)
    self.assertIn("Cannot implicitly copy borrowed", str(ctx_ret.exception))

    # 5a. Chained `if var v ?= u` propagates freeze to `m` and blocks whole-var rebind of `v`.
    with self.assertRaises(SemanticError) as ctx_chain_mut:
      self._check("""
      struct Unit { var hp: int; }
      func main() {
        var m: [String: Unit] = {"a": Unit { hp = 10 }};
        var u = m.get("a");
        if var v ?= u {
          m.remove("a");
          v.hp += 1;
        }
      }
      """)
    self.assertIn("frozen", str(ctx_chain_mut.exception))

    with self.assertRaises(SemanticError) as ctx_chain_rebind:
      self._check("""
      struct Unit { var hp: int; }
      func main() {
        var m: [String: Unit] = {"a": Unit { hp = 10 }};
        var u = m.get("a");
        if var v ?= u {
          v = Unit { hp = 99 };
        }
      }
      """)
    self.assertIn(
      "Cannot reassign borrowed local variable 'v'",
      str(ctx_chain_rebind.exception),
    )

    # 5b. Positive: chained `if var v ?= u { v.hp += 1; }` mutates in place, then `m` unfreezes.
    self._check("""
    struct Unit { var hp: int; }
    func main() {
      var m: [String: Unit] = {"a": Unit { hp = 10 }};
      var u = m.get("a");
      if var v ?= u {
        v.hp += 5;
      }
      m.remove("a");
    }
    """)

    # 5c. Temporary receiver `make_map().get(k)` does NOT create a dangling borrow.
    self._check("""
    struct Unit { var hp: int; }
    func make_map(): [String: Unit] {
      return {"a": Unit { hp = 10 }};
    }
    func main() {
      var u = make_map().get("a");
      u = none;
    }
    """)

  def test_if_let_map_get_freeze_prevents_remove_before_read(self):
    """`if let n ?= map.get(k)` must reject `map.remove(k)` before `n` is last read."""
    with self.assertRaises(SemanticError) as ctx_uaf:
      self._check("""
      struct Npc { var tile_x: int; }
      func main() {
        var npcs: [String: Npc] = {"e": Npc { tile_x = 3 }};
        if let n ?= npcs.get("e") {
          npcs.remove("e");
          print(String.from(n.tile_x));
        }
      }
      """)
    self.assertIn("frozen", str(ctx_uaf.exception))

    # Reading before remove succeeds under NLL.
    self._check("""
    struct Npc { var tile_x: int; }
    func main() {
      var npcs: [String: Npc] = {"e": Npc { tile_x = 3 }};
      if let n ?= npcs.get("e") {
        let tx = n.tile_x;
        npcs.remove("e");
        print(String.from(tx));
      }
    }
    """)

    # RHS-before-LHS last-use share assignment into the same map succeeds.
    self._check("""
    struct Asset { var id: int; }
    func main() {
      var assets: [String: SharedRef<Asset>] = {
        "Elena": SharedRef(Asset { id = 1 }),
      };
      if let elena ?= assets.get("Elena") {
        assets["Player"] = elena.share();
      }
    }
    """)

  def test_phase4_ownership_copy_del_string_concat_and_global_move_edges(self):
    """Covers copy self in __del__, String +=, (move x).field, and global move."""
    # 1. String += is allowed on mutable String, rejected on immutable let String
    self._check("""
    func main(): String {
      var s: String = "a";
      s += "b";
      return s;
    }
    """)
    with self.assertRaises(SemanticError):
      self._check("""
      func main() {
        let s: String = "a";
        s += "b";
      }
      """)

    # 2. copy self inside __del__ is rejected
    with self.assertRaises(SemanticError):
      self._check("""
      struct BadDel { var id: int; }
      impl BadDel {
        func __del__() {
          let _ = copy self;
        }
      }
      """)

    # 3. Assigning field of a moved rvalue `(move x).field = ...` is rejected
    with self.assertRaises(SemanticError):
      self._check("""
      struct Box { var v: int; }
      func main() {
        var b = Box { v = 1 };
        (move b).v = 2;
      }
      """)

    # 4. Copying a non-copyable field from SharedRef is rejected
    with self.assertRaises(SemanticError):
      self._check("""
      struct Res { var id: int; }
      impl Res { func __del__() {} }
      struct Wrap { var r: Res; }
      func main() {
        let s = SharedRef(Wrap { r = Res { id = 1 } });
        let _ = copy s.r;
      }
      """)

    # 5. Implicit move of module-global move-only variable is rejected
    with self.assertRaises(SemanticError):
      self._check("""
      struct Res { var id: int; }
      impl Res { func __del__() {} }
      var G_RES: Res = Res { id = 1 };
      func main() {
        let local_r = G_RES;
      }
      """)

  def test_borrowed_collection_view_escapes_require_explicit_copy_or_share(
    self,
  ):
    """Escaping `.get()`/`.first()`/`.last()` views require `copy`/`.share()`."""
    # 1. Tier 2 return / coalesce / sink escapes require explicit `copy`.
    tier2_rejects = [
      (
        "return Map.get",
        """
        struct Item { var x: int; }
        func f(m: [String: Item]): Item? { return m.get("a"); }
        """,
      ),
      (
        "return chained Map.get",
        """
        struct Item { var x: int; }
        func f(g: [int: [int: Item]]): Item? { return g.get(1)?.get(2); }
        """,
      ),
      (
        "return field-projected Map.get",
        """
        struct Item { var x: int; }
        struct Bucket { var items: [String: Item]; }
        func f(m: [String: Bucket]): Item? {
          return m.get("a")?.items?.get("b");
        }
        """,
      ),
      (
        "return indexed Map.get",
        """
        struct Item { var x: int; }
        func f(buckets: [[String: Item]]): Item? {
          return buckets[0].get("a");
        }
        """,
      ),
      (
        "return Array.get",
        """
        struct Item { var x: int; }
        func f(xs: [Item]): Item? { return xs.get(0); }
        """,
      ),
      (
        "return Array.first",
        """
        struct Item { var x: int; }
        func f(xs: [Item]): Item? { return xs.first(); }
        """,
      ),
      (
        "return Array.last",
        """
        struct Item { var x: int; }
        func f(xs: [Item]): Item? { return xs.last(); }
        """,
      ),
      (
        "null-coalesce Map.get",
        """
        func f(g: [int: [int: int]]) {
          var row = g.get(1) ?? {};
          row[2] = 3;
        }
        """,
      ),
      (
        "push Map.get",
        """
        struct Item { var x: int; }
        func f(m: [String: Item], var dst: [Item?]) {
          dst.push(m.get("a"));
        }
        """,
      ),
      (
        "struct init Map.get",
        """
        struct Item { var x: int; }
        struct Holder { var item: Item?; }
        func f(m: [String: Item]): Holder {
          return Holder { item = m.get("a") };
        }
        """,
      ),
    ]
    for label, code in tier2_rejects:
      with self.subTest(label=label):
        with self.assertRaises(SemanticError) as ctx:
          self._check(code)
        self.assertIn("borrowed collection view", str(ctx.exception))
        self.assertIn("copy", str(ctx.exception))

    # 2. Explicit `copy`, Tier 1 returns, and scoped borrows succeed.
    self._check("""
    struct Item { var x: int; }
    struct Holder { var item: Item?; }
    func f1(m: [String: Item]): Item? { return copy m.get("a"); }
    func f2(g: [int: [int: Item]]): Item? { return copy g.get(1)?.get(2); }
    func f3(xs: [Item]): Item? { return copy xs.first(); }
    func f4(xs: [Item]): Item? { return copy xs.last(); }
    func f5(g: [int: [int: int]]): [int: int] {
      return (copy g.get(1)) ?? {};
    }
    func f6(m: [String: Item]): Holder {
      return Holder { item = copy m.get("a") };
    }
    func f7(counts: [String: int]): int? { return counts.get("a"); }
    func f8(m: [String: Item]) {
      let borrowed = m.get("a");
      if let item ?= borrowed {
        let _ = item.x;
      }
    }
    """)

    # 3. SharedRef values from borrowed collection views require `.share()`.
    for label, code in [
      (
        "return SharedRef Map.get",
        """
        struct Data { var v: int; }
        func f(m: [String: SharedRef<Data>]): SharedRef<Data>? {
          return m.get("a");
        }
        """,
      ),
      (
        "return SharedRef Array.first",
        """
        struct Data { var v: int; }
        func f(xs: [SharedRef<Data>]): SharedRef<Data>? {
          return xs.first();
        }
        """,
      ),
    ]:
      with self.subTest(label=label):
        with self.assertRaises(SemanticError) as ctx:
          self._check(code)
        self.assertIn("call '.share()' explicitly", str(ctx.exception))

    self._check("""
    struct Data { var v: int; }
    func f1(m: [String: SharedRef<Data>]): SharedRef<Data>? {
      return m.get("a")?.share();
    }
    func f2(xs: [SharedRef<Data>]): SharedRef<Data>? {
      return xs.first()?.share();
    }
    """)

    # 4. Tier 3 move-only values from Array.first() / Array.last() rejected.
    for method in ("first", "last"):
      with self.subTest(method=method):
        with self.assertRaises(SemanticError) as ctx:
          self._check(f"""
          struct Handle {{ var fd: int; }}
          impl Handle {{ func __del__() {{}} }}
          func f(xs: [Handle]): Handle? {{
            return xs.{method}();
          }}
          """)
        self.assertIn(f"from '.{method}()'", str(ctx.exception))


if __name__ == "__main__":
  unittest.main()
