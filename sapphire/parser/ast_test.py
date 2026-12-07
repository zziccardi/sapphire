"""Unit tests for Sapphire AST nodes defined in ast.py.

This module verifies that the AST node representations, fields, and recursive
serialization to dictionaries work correctly.
"""

import unittest

from sapphire.parser.ast import (
  BasicTypeNode,
  BinaryOpNode,
  IdentifierNode,
  LiteralNode,
  VarDeclNode,
)


class TestASTNodes(unittest.TestCase):
  """Unit tests for AST node creations and representations."""

  def test_basic_type_node(self):
    """Verifies BasicTypeNode creation and conversion to dictionary."""
    node = BasicTypeNode("int")
    self.assertEqual(node.name, "int")

    node_dict = node.to_dict()
    self.assertEqual(node_dict["node_type"], "BasicTypeNode")
    self.assertEqual(node_dict["name"], "int")

  def test_array_type_node(self):
    from sapphire.parser.ast import ArrayTypeNode

    node = ArrayTypeNode(BasicTypeNode("int"))
    self.assertEqual(node.element_type.name, "int")
    self.assertIsNone(node.size)
    node_dict = node.to_dict()
    self.assertEqual(node_dict["node_type"], "ArrayTypeNode")
    self.assertEqual(node_dict["element_type"]["name"], "int")
    self.assertIsNone(node_dict["size"])

    fixed_node = ArrayTypeNode(BasicTypeNode("int"), size=3)
    self.assertEqual(fixed_node.element_type.name, "int")
    self.assertEqual(fixed_node.size, 3)
    fixed_dict = fixed_node.to_dict()
    self.assertEqual(fixed_dict["size"], 3)

  def test_literal_node(self):
    """Verifies LiteralNode creation and conversion to dictionary."""
    node = LiteralNode(42, "int")
    self.assertEqual(node.value, 42)
    self.assertEqual(node.lit_type, "int")

    node_dict = node.to_dict()
    self.assertEqual(node_dict["node_type"], "LiteralNode")
    self.assertEqual(node_dict["value"], 42)
    self.assertEqual(node_dict["lit_type"], "int")

  def test_recursive_serialization(self):
    """Verifies nested ASTNode structures serialize recursively."""
    type_node = BasicTypeNode("int")
    lit_node = LiteralNode(10, "int")
    decl_node = VarDeclNode(
        is_mutable=False, name="x", val_type=type_node, expr=lit_node
    )

    node_dict = decl_node.to_dict()
    self.assertEqual(node_dict["node_type"], "VarDeclNode")
    self.assertFalse(node_dict["is_mutable"])
    self.assertEqual(node_dict["name"], "x")

    # Check type node dict
    self.assertEqual(node_dict["val_type"]["node_type"], "BasicTypeNode")
    self.assertEqual(node_dict["val_type"]["name"], "int")

    # Check expression node dict
    self.assertEqual(node_dict["expr"]["node_type"], "LiteralNode")
    self.assertEqual(node_dict["expr"]["value"], 10)
    self.assertEqual(node_dict["expr"]["lit_type"], "int")

  def test_binary_op_node(self):
    """Verifies BinaryOpNode structure and serialization."""
    left = IdentifierNode("a")
    right = LiteralNode(5, "int")
    op_node = BinaryOpNode(left=left, op="+", right=right)

    node_dict = op_node.to_dict()
    self.assertEqual(node_dict["node_type"], "BinaryOpNode")
    self.assertEqual(node_dict["op"], "+")
    self.assertEqual(node_dict["left"]["name"], "a")
    self.assertEqual(node_dict["right"]["value"], 5)

  def test_move_node(self):
    """Verifies MoveNode structure and serialization."""
    from sapphire.parser.ast import MoveNode

    node = MoveNode("resource")
    self.assertEqual(node.name, "resource")

    node_dict = node.to_dict()
    self.assertEqual(node_dict["node_type"], "MoveNode")
    self.assertEqual(node_dict["name"], "resource")

  def test_copy_node(self):
    """Verifies CopyNode structure and serialization."""
    from sapphire.parser.ast import CopyNode

    inner = IdentifierNode("items")
    node = CopyNode(inner)
    self.assertIs(node.expr, inner)

    node_dict = node.to_dict()
    self.assertEqual(node_dict["node_type"], "CopyNode")
    self.assertEqual(node_dict["expr"]["name"], "items")

  def test_list_serialization_and_repr(self):
    """Verifies that lists containing AST nodes and non-AST elements serialize, and repr works."""
    from sapphire.parser.ast import ProgramNode


    node = ProgramNode(declarations=[BasicTypeNode("int"), "not-an-ast-node"])
    node_dict = node.to_dict()
    self.assertEqual(node_dict["node_type"], "ProgramNode")
    self.assertEqual(node_dict["declarations"][0]["name"], "int")
    self.assertEqual(node_dict["declarations"][1], "not-an-ast-node")
    self.assertTrue(len(repr(node)) > 0)

  def test_positioning_keys_skipped(self):
    """Verifies that positioning attributes are skipped in to_dict serialization."""
    node = BasicTypeNode("int")
    node.start_line = 12
    node.start_column = 34
    node_dict = node.to_dict()
    self.assertNotIn("start_line", node_dict)
    self.assertNotIn("start_column", node_dict)

  def test_node_properties_and_backward_compatibility_to_dict(self):
    """Verifies backward compatible properties and to_dict methods on AST nodes."""
    from sapphire.parser.ast import (
      AssignmentNode,
      ASTNode,
      BasicTypeNode,
      ExprStmtNode,
      FuncDeclNode,
      FunctionTypeNode,
      IdentifierNode,
      LiteralNode,
      ReturnNode,
      TraitMemberNode,
      VarDeclNode,
    )


    fn_type = FunctionTypeNode([BasicTypeNode("int")], BasicTypeNode("float"))
    self.assertEqual(fn_type.return_type.name, "float")

    func_decl = FuncDeclNode("f", [], return_type=BasicTypeNode("int"))
    self.assertEqual(func_decl.return_type.name, "int")

    func_decl_none = FuncDeclNode("f", [])
    self.assertIsNone(func_decl_none.return_type)

    trait_mem = TraitMemberNode("m", [], return_type=BasicTypeNode("int"))
    self.assertEqual(trait_mem.return_type.name, "int")

    trait_mem_none = TraitMemberNode("m", [])
    self.assertIsNone(trait_mem_none.return_type)

    var_node = VarDeclNode(False, name="x", val_type=BasicTypeNode("int"))
    self.assertEqual(var_node.name, "x")
    self.assertEqual(var_node.val_type.name, "int")
    self.assertIsNone(var_node.expr)

    var_empty = VarDeclNode(False)
    self.assertEqual(var_empty.name, "")

    assign_node = AssignmentNode(IdentifierNode("x"), "=", LiteralNode(5, "int"))
    self.assertEqual(assign_node.target.name, "x")
    self.assertEqual(assign_node.expr.value, 5)
    assign_dict = assign_node.to_dict()
    self.assertEqual(assign_dict["target"]["name"], "x")

    assign_empty = AssignmentNode([], "=", [])
    self.assertIsNone(assign_empty.to_dict()["target"])
    self.assertIsNone(assign_empty.to_dict()["expr"])

    ret_node = ReturnNode(LiteralNode(10, "int"))
    self.assertEqual(ret_node.expr.value, 10)
    ret_dict = ret_node.to_dict()
    self.assertEqual(ret_dict["expr"]["value"], 10)

    ret_empty = ReturnNode()
    self.assertIsNone(ret_empty.expr)
    self.assertIsNone(ret_empty.to_dict()["expr"])

    class DummySingleReturnTypeNode(ASTNode):
      return_type = BasicTypeNode("int")

    trait_single_type = TraitMemberNode("m", [], return_types=BasicTypeNode("int"))
    self.assertEqual(trait_single_type.return_types[0].name, "int")

    assign_target_kw = AssignmentNode(targets=None, op="=", exprs=None, target=IdentifierNode("x"), expr=LiteralNode(1, "int"))
    self.assertEqual(assign_target_kw.target.name, "x")
    self.assertEqual(assign_target_kw.expr.value, 1)

    ret_expr_kw = ReturnNode(exprs=None, expr=LiteralNode(1, "int"))
    self.assertEqual(ret_expr_kw.expr.value, 1)

    expr_stmt = ExprStmtNode(LiteralNode(1, "int"))
    self.assertEqual(expr_stmt.expr.value, 1)

  def test_struct_decl_node_parent_name(self):
    """Verifies StructDeclNode parent_name and parent_names initialization and property setter."""
    from sapphire.parser.ast import StructDeclNode


    node1 = StructDeclNode("Child", parent_name="Parent1")
    self.assertEqual(node1.parent_name, "Parent1")
    self.assertEqual(node1.parent_names, ["Parent1"])

    node2 = StructDeclNode("Child", parent_names="Parent2")
    self.assertEqual(node2.parent_name, "Parent2")

    node3 = StructDeclNode("Child")
    self.assertIsNone(node3.parent_name)

    node3.parent_name = "Parent3"
    self.assertEqual(node3.parent_names, ["Parent3"])
    self.assertEqual(node3.parent_name, "Parent3")

    node3.parent_name = None
    self.assertEqual(node3.parent_names, [])
    self.assertIsNone(node3.parent_name)

  def test_tuple_serialization_and_guard_if_init_bindings(self):
    """Verifies tuple serialization in to_dict and GuardStmtNode/IfNode init_binding helpers."""
    from dataclasses import dataclass

    from sapphire.parser.ast import (
      ASTNode,
      BlockNode,
      GuardClauseNode,
      GuardStmtNode,
      HeaderBindingNode,
      IfNode,
    )

    @dataclass(eq=False, slots=True)
    class _TupleTestNode(ASTNode):
      custom_tuple: tuple

    node = _TupleTestNode((LiteralNode(1, "int"), "raw"))
    serialized = node.to_dict()
    self.assertEqual(serialized["custom_tuple"][0]["value"], 1)
    self.assertEqual(serialized["custom_tuple"][1], "raw")

    hb = HeaderBindingNode(False, "x", None, LiteralNode(5, "int"), is_unwrap=True)
    cond = LiteralNode(True, "bool")
    clauses = [GuardClauseNode(binding=hb), GuardClauseNode(condition=cond)]
    guard = GuardStmtNode(clauses=clauses, else_block=BlockNode([]))
    self.assertEqual(guard.bindings, [hb])
    self.assertEqual(guard.condition, cond)

    if_node = IfNode(init_binding=hb, condition=cond, then_block=BlockNode([]))
    self.assertEqual(if_node.init_binding, hb)
    if_node.init_binding = None
    self.assertIsNone(if_node.init_binding)
    self.assertEqual(if_node.bindings, [])
    if_node.init_binding = hb
    self.assertEqual(if_node.bindings, [hb])

    if_empty = IfNode(condition=cond, then_block=BlockNode([]))
    self.assertEqual(if_empty.bindings, [])

  def test_source_span_and_dataclass_identity(self):
    """Verifies SourceSpan, ASTNode.span, identity hashing, and None defaults."""
    from sapphire.parser.ast import (
        CallNode,
        ImplBlockNode,
        ProgramNode,
        SourceSpan,
        StructInitializerNode,
        TraitDeclNode,
    )

    n1 = IdentifierNode("x")
    n2 = IdentifierNode("x")
    # eq=False preserves identity-based hashing for SemanticContext side-tables
    self.assertNotEqual(n1, n2)
    mapping = {n1: "first", n2: "second"}
    self.assertEqual(mapping[n1], "first")
    self.assertEqual(mapping[n2], "second")

    n1.start_line = 3
    n1.start_column = 4
    n1.end_line = 3
    n1.end_column = 5
    n1.length = 1
    n1.name_span = SourceSpan(3, 4, 3, 5, 1)
    self.assertEqual(n1.span, SourceSpan(3, 4, 3, 5, 1))
    self.assertNotIn("name_span", n1.to_dict())

    # Passing None explicitly for list fields normalizes cleanly to []
    self.assertEqual(BasicTypeNode("T", None).type_args, [])
    self.assertEqual(ProgramNode([], None).imports, [])
    self.assertEqual(ImplBlockNode("S", None, [], None, None, None).type_params, [])
    self.assertEqual(TraitDeclNode("Tr", [], None).type_params, [])
    self.assertEqual(CallNode(n1, [], None).type_args, [])
    self.assertEqual(StructInitializerNode("S", [], None, None).type_args, [])

  def test_ast_nodes_reject_undeclared_attributes(self):
    """Verifies slots=True prevents dynamic monkey-patching on AST nodes."""
    ident = IdentifierNode("x")
    with self.assertRaises(AttributeError):
      ident.undeclared_attr = 123  # type: ignore[attr-defined]
    var_decl = VarDeclNode(False, ["x"], [None], [])
    with self.assertRaises(AttributeError):
      var_decl.undeclared_attr = 456  # type: ignore[attr-defined]


  def test_source_span_contains_offset_and_helpers(self):
    """Verifies SourceSpan.contains, offset, and AST dataclass defaults."""
    from sapphire.parser.ast import (
      BlockNode,
      ExportSpecifierNode,
      ForNode,
      MatchCaseNode,
      SourceSpan,
    )

    span = SourceSpan(2, 4, 2, 10, 6)
    self.assertTrue(span.contains(2, 4))
    self.assertTrue(span.contains(2, 9))
    self.assertFalse(span.contains(2, 10))
    self.assertFalse(span.contains(1, 5))

    shifted = span.offset(3, 2)
    self.assertEqual(shifted.start_line, 5)
    self.assertEqual(shifted.start_column, 4)
    self.assertEqual(shifted.end_line, 5)
    self.assertEqual(shifted.end_column, 10)

    line1_shifted = SourceSpan(1, 4, 1, 10, 6).offset(3, 2)
    self.assertEqual(line1_shifted.start_line, 4)
    self.assertEqual(line1_shifted.start_column, 6)
    self.assertEqual(line1_shifted.end_column, 12)

    spec1 = ExportSpecifierNode("foo")
    spec2 = ExportSpecifierNode("foo", alias="bar")
    self.assertEqual(spec1.exported_name, "foo")
    self.assertEqual(spec2.exported_name, "bar")

    for_node = ForNode(False, "item", IdentifierNode("arr"), BlockNode([]))
    self.assertEqual(for_node.val_var, "item")

    mc = MatchCaseNode([LiteralNode(1, "int")], LiteralNode(2, "int"))
    self.assertEqual(mc.pattern.value, 1)


if __name__ == "__main__":
  unittest.main()
