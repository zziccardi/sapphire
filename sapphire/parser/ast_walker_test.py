"""Unit tests for sapphire.parser.ast_walker."""

from __future__ import annotations

import unittest
from typing import override

from sapphire.parser.ast import ASTNode, IdentifierNode, LiteralNode
from sapphire.parser.ast_walker import ScopedASTWalker, iter_child_nodes
from testing.test_utils import parse_source


class _FreeIdentifierCollector(ScopedASTWalker[set[str]]):
  """Test walker recording identifier reads that are not lexically shadowed."""

  def __init__(self) -> None:
    self.free_reads: list[str] = []

  @override
  def snapshot_scope(self, state: set[str]) -> set[str]:
    return set(state)

  @override
  def restore_scope(self, state: set[str], saved: set[str]) -> None:
    state.clear()
    state.update(saved)

  @override
  def bind_name(
    self, state: set[str], name: str, *, node: ASTNode | None = None
  ) -> None:
    state.add(name)

  @override
  def visit_node(self, node: ASTNode, state: set[str]) -> None:
    if isinstance(node, IdentifierNode):
      if node.name != "_" and node.name not in state:
        self.free_reads.append(node.name)
      return
    self.walk_children(node, state)


class IterChildNodesTest(unittest.TestCase):
  """Verifies `iter_child_nodes` across AST node families and containers."""

  def test_traverses_parsed_program_without_errors(self) -> None:
    src = """
    func demo(x: int): int {
      let arr = [1, x];
      let m = {"k": x};
      return arr[0] + m["k"];
    }
    """
    program = parse_source(src)
    visited: list[ASTNode] = []
    stack: list[ASTNode] = [program]
    while stack:
      cur = stack.pop()
      visited.append(cur)
      stack.extend(iter_child_nodes(cur))
    ident_names = {
      n.name for n in visited if isinstance(n, IdentifierNode)
    }
    self.assertIn("x", ident_names)
    self.assertIn("arr", ident_names)
    self.assertIn("m", ident_names)

  def test_yields_nodes_from_dict_field(self) -> None:
    # Exercise the dict-value branch directly with a lightweight node.
    lit = LiteralNode(42, "int")
    ident = IdentifierNode("v")

    class _FakeDictNode(ASTNode):
      def iter_fields(self):
        yield "mapping", {"a": lit, "b": "non_node", "c": ident}
        yield "_private", LiteralNode(99, "int")
        yield "empty", None

    children = list(iter_child_nodes(_FakeDictNode()))
    self.assertEqual(children, [lit, ident])


class ScopedASTWalkerTest(unittest.TestCase):
  """Verifies lexical scoping invariants of `ScopedASTWalker`."""

  def _collect_free(self, body_src: str) -> list[str]:
    program = parse_source(f"func f(): int {{\n{body_src}\n  return 0;\n}}\n")
    func = program.declarations[0]
    collector = _FreeIdentifierCollector()
    collector.walk(func.body, set())
    return collector.free_reads

  def test_var_decl_evaluates_rhs_before_binding_lhs(self) -> None:
    reads = self._collect_free("let x = outer_x;\nlet y = x;")
    self.assertEqual(reads, ["outer_x"])

  def test_block_scope_restores_shadowed_names(self) -> None:
    reads = self._collect_free(
      "{\n  let x = 1;\n  let a = x;\n}\nlet b = x;"
    )
    self.assertEqual(reads, ["x"])

  def test_if_binding_visible_in_then_not_else(self) -> None:
    reads = self._collect_free(
      "if let v = opt_val; v > 0 {\n"
      "  let a = v;\n"
      "} else {\n"
      "  let b = v;\n"
      "}"
    )
    self.assertEqual(reads, ["opt_val", "v"])

  def test_guard_binding_visible_after_guard_not_in_else(self) -> None:
    reads = self._collect_free(
      "guard let v = opt_val; v > 0 else {\n"
      "  let b = v;\n"
      "  return 1;\n"
      "}\n"
      "let c = v;"
    )
    self.assertEqual(reads, ["opt_val", "v"])

  def test_for_and_while_scoping(self) -> None:
    reads = self._collect_free(
      "for k, v in items {\n"
      "  let pair = k + v;\n"
      "}\n"
      "while cond {\n"
      "  let after_loop = k;\n"
      "}"
    )
    self.assertEqual(reads, ["items", "cond", "k"])

  def test_match_and_lambda_scoping(self) -> None:
    reads = self._collect_free(
      "let r = match subj {\n"
      "  1 -> { let m = 10; yield m; },\n"
      "  _ -> { yield m; },\n"
      "};\n"
      "let fn = (p: int) -> p + captured;\n"
      "let outside = p;"
    )
    self.assertEqual(reads, ["subj", "m", "captured", "p"])


if __name__ == "__main__":
  unittest.main()
