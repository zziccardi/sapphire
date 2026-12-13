"""Unit tests for StructLayoutPass in src/semantics/struct_layout_pass.py."""

import unittest

from antlr4 import CommonTokenStream, InputStream

from sapphire.parser.ast import (
  ArrayTypeNode,
  BasicTypeNode,
  FunctionTypeNode,
  LiteralNode,
  MapTypeNode,
  OptionalTypeNode,
  ProgramNode,
  StructDeclNode,
  StructFieldNode,
)
from sapphire.parser.ast_builder import ASTBuilder
from sapphire.parser.gen.SapphireLexer import SapphireLexer
from sapphire.parser.gen.SapphireParser import SapphireParser
from sapphire.semantics.struct_layout_pass import StructLayoutPass
from sapphire.semantics.symbol_table import (
  PrimitiveType,
  StructField,
  StructType,
)
from sapphire.semantics.type_checker import SemanticError, TypeChecker


class TestStructLayoutPass(unittest.TestCase):
  """Unit tests for struct layout inheritance, generics, and arena ordering."""

  def _check(self, code: str) -> TypeChecker:
    input_stream = InputStream(code)
    lexer = SapphireLexer(input_stream)
    lexer.removeErrorListeners()
    stream = CommonTokenStream(lexer)
    parser = SapphireParser(stream)
    parser.removeErrorListeners()
    tree = parser.program()
    self.assertEqual(
      parser.getNumberOfSyntaxErrors(),
      0,
      f"Unexpected syntax error while parsing:\n{code}",
    )
    ast = ASTBuilder().visit(tree)
    checker = TypeChecker()
    checker.check(ast)
    return checker

  def _assert_error(self, code: str, expected_substring: str) -> None:
    with self.assertRaises(SemanticError) as ctx:
      self._check(code)
    self.assertIn(expected_substring, str(ctx.exception))

  def test_circular_inheritance_detection(self):
    checker = TypeChecker()
    s_a = StructDeclNode("A", parent_names=["B"])
    s_b = StructDeclNode("B", parent_names=["A"])
    prog = ProgramNode(declarations=[s_a, s_b])

    # Declare them first
    checker._declare_globals(prog)
    StructLayoutPass.resolve_struct_layouts(checker, prog)

    self.assertTrue(
      any("Circular inheritance detected" in err for err in checker.errors)
    )

  def test_parent_struct_not_found(self):
    checker = TypeChecker()
    s_a = StructDeclNode("A", parent_names=["MissingParent"])
    prog = ProgramNode(declarations=[s_a])

    checker._declare_globals(prog)
    StructLayoutPass.resolve_struct_layouts(checker, prog)

    self.assertTrue(
      any(
        "Parent struct 'MissingParent' not found" in err
        for err in checker.errors
      )
    )

  # ------------------------------------------------------------------
  # PG-5: Generic struct layout, parent, field, cycle & backfill checks
  # ------------------------------------------------------------------

  def test_generic_struct_duplicate_instance_fields(self):
    self._assert_error(
      """
      struct Dup<T> { var a: T; var a: T; }
      func main() {}
      """,
      "Duplicate field 'a' in struct 'Dup'.",
    )
    self._assert_error(
      """
      struct Dup<T> { var a: T; var a: T; }
      func main() { let d = Dup<int> { a = 1 }; }
      """,
      "Duplicate field 'a' in struct 'Dup'.",
    )

  def test_generic_struct_static_and_instance_field_collisions(self):
    self._assert_error(
      """
      struct Box<T> { static let x: int = 1; var x: T; }
      func main() {}
      """,
      "Duplicate field 'x' in struct 'Box'.",
    )
    self._assert_error(
      """
      struct Box<T> { var x: T; static let x: int = 1; }
      func main() {}
      """,
      "Duplicate field 'x' in struct 'Box'.",
    )
    self._assert_error(
      """
      struct Box<T> { static let x: int = 1; static let x: int = 2; }
      func main() {}
      """,
      "Duplicate field 'x' in struct 'Box'.",
    )

  def test_generic_struct_shadows_parent_field(self):
    # Uninstantiated generic struct shadowing concrete parent field
    self._assert_error(
      """
      struct Base { var x: int = 1; }
      struct Box<T>: Base { var x: T; }
      func main() {}
      """,
      "Field 'x' in struct 'Box' shadows inherited parent field.",
    )
    # Reverse declaration order (parent declared after generic child)
    self._assert_error(
      """
      struct Box<T>: Base { var x: T; }
      struct Base { var x: int = 1; }
      func main() {}
      """,
      "Field 'x' in struct 'Box' shadows inherited parent field.",
    )
    # Instantiated in Pass 1 (triggers monomorphized backfill)
    self._assert_error(
      """
      struct Base { var x: int = 1; }
      struct Box<T>: Base { var x: T; }
      func take(b: Box<int>) {}
      func main() {}
      """,
      "shadows inherited parent field.",
    )
    # Instantiated in Pass 4
    self._assert_error(
      """
      struct Base { var x: int = 1; }
      struct Box<T>: Base { var x: T; }
      func main() { let b = Box<int> { x = 2 }; }
      """,
      "Field 'x' in struct 'Box' shadows inherited parent field.",
    )
    # Static field colliding with inherited parent field
    self._assert_error(
      """
      struct Base { var x: int = 1; }
      struct Box<T>: Base { static let x: int = 2; var y: T; }
      func main() {}
      """,
      "Duplicate field 'x' in struct 'Box'.",
    )

  def test_generic_struct_multi_parent_diamond_collision(self):
    self._assert_error(
      """
      struct Base1 { var x: int = 1; }
      struct Base2 { var x: int = 2; }
      struct Box<T>: Base1, Base2 { var y: T; }
      func main() {}
      """,
      "Duplicate field 'x' in struct 'Box' inherited from multiple parents.",
    )
    self._assert_error(
      """
      struct Base1 { var x: int = 1; }
      struct Base2 { var x: int = 2; }
      struct Box<T>: Base1, Base2 { var y: T; }
      func take(b: Box<int>) {}
      func main() {}
      """,
      "inherited from multiple parents.",
    )

  def test_uninstantiated_generic_parent_rejected(self):
    # Non-generic child inheriting uninstantiated generic struct
    self._assert_error(
      """
      struct Dup<T> { var a: T; }
      struct Child: Dup { var c: int = 1; }
      func main() { let c = Child {}; }
      """,
      "cannot inherit from uninstantiated generic struct 'Dup'",
    )
    # Generic child inheriting uninstantiated generic struct
    self._assert_error(
      """
      struct Base<T> { var a: T; }
      struct Child<U>: Base { var c: U; }
      func main() {}
      """,
      "cannot inherit from uninstantiated generic struct 'Base'",
    )
    # Proto child inheriting uninstantiated generic proto
    self._assert_error(
      """
      proto PBase<T> { var a: T; }
      proto PChild: PBase { var c: int = 1; }
      func main() {}
      """,
      "cannot inherit from uninstantiated generic proto 'PBase'",
    )

  def test_generic_struct_missing_non_struct_and_kind_mismatch_parent(self):
    self._assert_error(
      """
      struct Box<T>: Missing { var x: T; }
      func main() {}
      """,
      "Parent struct 'Missing' not found for 'Box'.",
    )
    self._assert_error(
      """
      trait Printable { func show(); }
      struct Box<T>: Printable { var x: T; }
      func main() {}
      """,
      "Parent 'Printable' of 'Box' is not a struct type.",
    )
    self._assert_error(
      """
      struct Plain { var x: int = 1; }
      proto GenProto<T>: Plain { var v: T; }
      func main() {}
      """,
      "Proto 'GenProto' cannot inherit from non-proto struct 'Plain'",
    )
    self._assert_error(
      """
      proto ProtoBase { var x: int = 1; }
      struct GenStruct<T>: ProtoBase { var v: T; }
      func main() {}
      """,
      "Struct 'GenStruct' cannot inherit from proto 'ProtoBase'",
    )

  def test_generic_struct_circular_inheritance(self):
    # Self-inheritance
    self._assert_error(
      """
      struct A<T>: A { var x: T; }
      func main() {}
      """,
      "Circular inheritance detected involving struct 'A'.",
    )
    # Mutual cycle: generic first
    self._assert_error(
      """
      struct A<T>: B {}
      struct B: A {}
      func main() {}
      """,
      "Circular inheritance detected involving struct",
    )
    # Mutual cycle: concrete first
    self._assert_error(
      """
      struct B: A {}
      struct A<T>: B {}
      func main() {}
      """,
      "Circular inheritance detected involving struct",
    )
    # Mutual cycle: both generic
    self._assert_error(
      """
      struct A<T>: B {}
      struct B<U>: A {}
      func main() {}
      """,
      "Circular inheritance detected involving struct",
    )

  def test_generic_struct_static_field_nested_type_param(self):
    self._assert_error(
      """
      struct Box<T> {
        static let ARR: [T] = [];
        var v: T;
      }
      func main() {}
      """,
      "Static field 'ARR' in generic struct 'Box' cannot depend on type parameter 'T'.",
    )
    self._assert_error(
      """
      struct Box<T> {
        static let OPT: T? = none;
        var v: T;
      }
      func main() {}
      """,
      "Static field 'OPT' in generic struct 'Box' cannot depend on type parameter 'T'.",
    )
    self._assert_error(
      """
      struct Box<T> {
        static let MAP: [String: T] = {};
        var v: T;
      }
      func main() {}
      """,
      "Static field 'MAP' in generic struct 'Box' cannot depend on type parameter 'T'.",
    )
    self._assert_error(
      """
      struct Box<T> {
        static let REF_OPT: Ref<T>? = none;
        var v: T;
      }
      func main() {}
      """,
      "Static field 'REF_OPT' in generic struct 'Box' cannot depend on type parameter 'T'.",
    )
    # Direct unit checks of _find_type_param_in_type_node for all AST TypeNodes
    tp_set = {"T", "U"}
    self.assertIsNone(
      StructLayoutPass._find_type_param_in_type_node(None, tp_set)
    )
    self.assertIsNone(
      StructLayoutPass._find_type_param_in_type_node(
        BasicTypeNode("int"), tp_set
      )
    )
    self.assertEqual(
      StructLayoutPass._find_type_param_in_type_node(
        ArrayTypeNode(BasicTypeNode("T")), tp_set
      ),
      "T",
    )
    self.assertEqual(
      StructLayoutPass._find_type_param_in_type_node(
        OptionalTypeNode(BasicTypeNode("Wrapper", [BasicTypeNode("U")])),
        tp_set,
      ),
      "U",
    )
    self.assertEqual(
      StructLayoutPass._find_type_param_in_type_node(
        MapTypeNode(BasicTypeNode("T"), BasicTypeNode("int")), tp_set
      ),
      "T",
    )
    self.assertEqual(
      StructLayoutPass._find_type_param_in_type_node(
        MapTypeNode(BasicTypeNode("String"), BasicTypeNode("U")), tp_set
      ),
      "U",
    )
    self.assertEqual(
      StructLayoutPass._find_type_param_in_type_node(
        FunctionTypeNode([BasicTypeNode("T")], BasicTypeNode("int")), tp_set
      ),
      "T",
    )
    self.assertEqual(
      StructLayoutPass._find_type_param_in_type_node(
        FunctionTypeNode([BasicTypeNode("int")], BasicTypeNode("U")), tp_set
      ),
      "U",
    )
    self.assertIsNone(
      StructLayoutPass._find_type_param_in_type_node(
        FunctionTypeNode([BasicTypeNode("int")], BasicTypeNode("bool")), tp_set
      )
    )

  def test_generic_struct_valid_concrete_parent_and_pass3_let_const(self):
    # Valid generic struct with concrete parent, static non-T fields, and
    # instantiations across Pass 1 (signature), Pass 3 (module let), and Pass 4.
    self._check(
      """
      struct Base { var tag: int = 1; }
      struct Child<T>: Base {
        static let DEFAULT_TAG: int? = none;
        var val: T;
      }
      let GLOBAL_CHILD = Child<int> { tag = 10, val = 20 };
      func read_child(c: Child<int>): int {
        return c.tag + c.val;
      }
      func main(): int {
        let local_child = Child<String> { tag = 5, val = "ok" };
        return read_child(GLOBAL_CHILD) + local_child.tag;
      }
      """
    )

  def test_monomorphized_backfill_detects_collisions_directly(self):
    # Exercise monomorphized backfill collision checks directly (multi-parent
    # collision, own-field shadowing, static-field collision, and skipping
    # uninstantiated generic parents).
    checker = TypeChecker()
    p1_decl = StructDeclNode(
      "P1",
      fields=[StructFieldNode(True, "x", BasicTypeNode("int"))],
    )
    p2_decl = StructDeclNode(
      "P2",
      fields=[
        StructFieldNode(True, "x", BasicTypeNode("int")),
        StructFieldNode(True, "s", BasicTypeNode("int")),
      ],
    )
    mono_decl = StructDeclNode(
      "Mono__int",
      parent_names=["P1", "P2"],
      fields=[
        StructFieldNode(
          False, "s", BasicTypeNode("int"), LiteralNode(1, "int"), is_static=True
        ),
        StructFieldNode(True, "x", BasicTypeNode("int")),
        StructFieldNode(True, "y", BasicTypeNode("int")),
      ],
    )
    mono_decl.is_monomorphized = True

    prog = ProgramNode(declarations=[p1_decl, p2_decl, mono_decl])
    checker._declare_globals(prog)

    p1_t = checker.symbol_table.lookup_type("P1")
    p2_t = checker.symbol_table.lookup_type("P2")
    mono_t = checker.symbol_table.lookup_type("Mono__int")
    assert isinstance(p1_t, StructType)
    assert isinstance(p2_t, StructType)
    assert isinstance(mono_t, StructType)
    mono_t.parent_types = [p1_t, p2_t]
    mono_t.fields = {
      "x": StructField("x", PrimitiveType("int"), True),
      "y": StructField("y", PrimitiveType("int"), True),
    }
    mono_t.static_fields = {
      "s": StructField("s", PrimitiveType("int"), False, is_static=True),
    }

    StructLayoutPass.resolve_struct_layouts(checker, prog)

    joined = "\n".join(checker.errors)
    self.assertIn(
      "Duplicate field 'x' in struct 'Mono__int' inherited from multiple parents.",
      joined,
    )
    self.assertIn("Duplicate field 's' in struct 'Mono__int'.", joined)
    self.assertIn(
      "Field 'x' in struct 'Mono__int' shadows inherited parent field.", joined
    )

  def test_non_inherited_duplicate_field_vs_shadowing_message(self):
    self._assert_error(
      """
      struct Solo { var x: int = 1; var x: int = 2; }
      func main() {}
      """,
      "Duplicate field 'x' in struct 'Solo'.",
    )
    self._assert_error(
      """
      struct Base { var x: int = 1; }
      struct Child: Base { var x: int = 2; }
      func main() {}
      """,
      "Field 'x' in struct 'Child' shadows inherited parent field.",
    )

  # ------------------------------------------------------------------
  # PG-6: check_arena_field_ordering with nested Arena + proto structs
  # ------------------------------------------------------------------

  def test_arena_field_ordering_nested_struct_with_both_arena_and_proto(self):
    # Direct PG-6 repro: Sub contains BOTH Arena and proto, followed by Arena
    self._assert_error(
      """
      proto Node { var v: int = 1; }
      struct Sub { var a1: Arena; var n: Node?; }
      struct Outer { var sub: Sub; var a2: Arena; }
      func main() {}
      """,
      "Arena field 'a2' must be declared before prototype-referencing field 'sub'",
    )
    # Immutable Arena field after Sub (Sub has destructor via its Arena)
    self._assert_error(
      """
      proto Node { var v: int = 1; }
      struct Sub { var a1: Arena; var n: Node?; }
      struct Outer { var sub: Sub; let a2: Arena; }
      func main() {}
      """,
      "Arena field 'a2' must be declared before prototype-referencing field 'sub'",
    )
    # Two Sub fields in sequence: sub2's Arena tears down before sub1's proto
    self._assert_error(
      """
      proto Node { var v: int = 1; }
      struct Sub { var a1: Arena; var n: Node?; }
      struct Outer { var sub1: Sub; var sub2: Sub; }
      func main() {}
      """,
      "Arena field 'sub2' must be declared before prototype-referencing field 'sub1'",
    )
    # Immutable Sub after plain proto must still record destructible proto for
    # subsequent immutable Arena (no early continue skipping proto check)
    self._assert_error(
      """
      proto Node { var v: int = 1; }
      struct Sub { var a1: Arena; var n: Node?; }
      struct Outer { var p: Node?; let sub: Sub; let a2: Arena; }
      func main() {}
      """,
      "Arena field 'a2' must be declared before prototype-referencing field 'p'",
    )
    # Wrapped in Optional and Array
    self._assert_error(
      """
      proto Node { var v: int = 1; }
      struct Sub { var a1: Arena; var n: Node?; }
      struct Outer { var sub: Sub?; var a2: Arena; }
      func main() {}
      """,
      "Arena field 'a2' must be declared before prototype-referencing field 'sub'",
    )
    self._assert_error(
      """
      proto Node { var v: int = 1; }
      struct Sub { var a1: Arena; var n: Node?; }
      struct Outer { var subs: [Sub]; var a2: Arena; }
      func main() {}
      """,
      "Arena field 'a2' must be declared before prototype-referencing field 'subs'",
    )
    # Through generic struct monomorphization
    self._assert_error(
      """
      proto Node { var v: int = 1; }
      struct Sub { var a1: Arena; var n: Node?; }
      struct GenOuter<T> { var first: T; var a2: Arena; }
      func take(o: GenOuter<Sub>) {}
      func main() {}
      """,
      "Arena field 'a2' must be declared before prototype-referencing field 'first'",
    )

  def test_arena_field_ordering_valid_nested_cases(self):
    # Arena declared BEFORE Sub (which holds Arena + proto) is valid
    self._check(
      """
      proto Node { var v: int = 1; }
      struct Sub { var a1: Arena; var n: Node?; }
      struct Outer { var a2: Arena; var sub: Sub; }
      func main() {}
      """
    )
    # FP-21: immutable Arena-only owner after non-destructible proto remains valid
    self._check(
      """
      proto Node { var v: int = 1; }
      struct Owner { var a: Arena; }
      struct Cache { var cached: Node? = none; let owner: Owner; }
      func main() {}
      """
    )

  def test_pg19_forward_inherited_parent_with_intervening_let_const(self):
    """PG-19: Forward-inherited parent sees let constants declared before it."""
    self._check(
      """
      struct Child: Parent {}
      let K = 10;
      struct Parent {
        static let LIMIT: int = K;
        var x: int = K;
      }
      func main() {
        let c = Child {};
        let _ = c.x;
      }
      """
    )
    # Child declared BEFORE K still cannot reference K in its own field default
    self._assert_error(
      """
      struct Child: Parent { var y: int = K; }
      let K = 10;
      struct Parent { var x: int = K; }
      func main() { let c = Child {}; }
      """,
      "Undefined identifier 'K'",
    )

  def test_pg21_duplicate_field_vs_shadow_and_diagnostic_spans(self):
    """PG-21: Duplicate own fields vs shadowed parent fields have accurate spans."""
    from sapphire.semantics.type_checker import SemanticError, TypeChecker
    from testing.test_utils import parse_source

    src = (
      "struct S { var x: int = 1; var x: int = 2; }\n"
      "struct A {}\n"
      "struct A {}\n"
      "enum E { Red, Red }\n"
      "func main() {}\n"
    )
    checker = TypeChecker(source_content=src)
    with self.assertRaises(SemanticError):
      checker.check(parse_source(src))
    self.assertTrue(len(checker.diagnostics) >= 3)
    for diag in checker.diagnostics:
      self.assertIsNotNone(diag.line, msg=f"Missing line on {diag}")
      self.assertIsNotNone(diag.column, msg=f"Missing column on {diag}")
    dup_diag = next(
      d for d in checker.diagnostics if "Duplicate field 'x'" in d.message
    )
    self.assertEqual(dup_diag.code, "E_DUPLICATE_SYMBOL")


if __name__ == "__main__":
  unittest.main()
