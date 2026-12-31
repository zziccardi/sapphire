"""Unit and semantic regression tests for `ExprDataflowWalker` and walkers."""

from __future__ import annotations

import unittest
from typing import Any, override

from sapphire.parser.ast import (
  ASTNode,
  CallNode,
  IdentifierNode,
  IndexExprNode,
  LiteralNode,
  MemberAccessNode,
)
from sapphire.semantics.expr_dataflow_walker import (
  ExprDataflowWalker,
  get_lvalue_root_identifier,
)
from sapphire.semantics.type_checker import SemanticError, TypeChecker
from testing.test_utils import TypeCheckerTestBase, parse_source


class _TagWalker(ExprDataflowWalker[set[str]]):
  """Minimal set-lattice walker that tracks outer identifier tags."""

  track_container_mutations = True

  @override
  def empty(self) -> set[str]:
    return set()

  @override
  def merge(self, acc: set[str], other: set[str]) -> set[str]:
    return acc | other

  @override
  def copy_value(self, val: set[str]) -> set[str]:
    return set(val)

  @override
  def eval_ident(
    self,
    name: str,
    *,
    is_move: bool,
    node: ASTNode,
    env: dict[str, set[str]],
    extra: Any,
  ) -> set[str]:
    prefix = "move:" if is_move else ""
    return {f"{prefix}{name}"}


def _first_match_expr(code: str) -> ASTNode:
  ast = parse_source(code)
  func = ast.declarations[0]
  stmt = func.body.statements[-1]
  return stmt.expressions[0]


class ExprDataflowWalkerTest(unittest.TestCase):
  """Direct unit tests for `ExprDataflowWalker` scoping and helpers."""

  def test_get_lvalue_root_identifier(self) -> None:
    root = IdentifierNode("arr")
    indexed = IndexExprNode(
      MemberAccessNode(root, "items", False), LiteralNode(0, "int")
    )
    self.assertIs(get_lvalue_root_identifier(root), root)
    self.assertIs(get_lvalue_root_identifier(indexed), root)
    self.assertIsNone(get_lvalue_root_identifier(None))
    self.assertIsNone(get_lvalue_root_identifier(CallNode(root, [])))

  def test_if_let_binding_scoped_to_then_branch(self) -> None:
    code = """
    func f(flag: bool, opt_a: int?, opt_b: int): int {
      return match flag {
        true -> {
          if let x = opt_a {
            yield x;
          } else {
            yield opt_b;
          }
        },
        ... -> opt_b
      };
    }
    """
    tags = _TagWalker().eval_expr(_first_match_expr(code))
    self.assertEqual(tags, {"opt_a", "opt_b"})

  def test_guard_let_binding_visible_after_guard_not_in_else(self) -> None:
    code = """
    func f(flag: bool, opt_a: int?, fallback: int): int {
      return match flag {
        true -> {
          guard let val = opt_a else {
            yield fallback;
          }
          yield val;
        },
        ... -> fallback
      };
    }
    """
    tags = _TagWalker().eval_expr(_first_match_expr(code))
    self.assertEqual(tags, {"opt_a", "fallback"})

  def test_for_loop_bindings_and_container_mutation_tracking(self) -> None:
    code = """
    func f(flag: bool, src: [int], extra: int): [int] {
      return match flag {
        true -> {
          var out: [int] = [];
          for item in src {
            out.push(item);
          }
          out.push(extra);
          yield out;
        },
        ... -> []
      };
    }
    """
    tags = _TagWalker().eval_expr(_first_match_expr(code))
    self.assertEqual(tags, {"src", "extra"})

  def test_assignment_rebind_and_field_merge_inside_match_arm(self) -> None:
    code = """
    func f(flag: bool, a: int, b: int, c: int): int {
      return match flag {
        true -> {
          var local = a;
          local = b;
          local.field = c;
          yield local;
        },
        ... -> a
      };
    }
    """
    tags = _TagWalker().eval_expr(_first_match_expr(code))
    self.assertEqual(tags, {"a", "b", "c"})

  def test_ternary_null_coalesce_and_literals(self) -> None:
    code = """
    func f(flag: bool, a: int?, b: int, c: int): [int] {
      return [flag ? (a ?? b) : c];
    }
    """
    ast = parse_source(code)
    ret_expr = ast.declarations[0].body.statements[0].expressions[0]
    tags = _TagWalker().eval_expr(ret_expr)
    self.assertEqual(tags, {"a", "b", "c"})


class SemanticWalkerRegressionTest(TypeCheckerTestBase, unittest.TestCase):
  """Regression tests for bugs fixed by migrating to unified walkers."""

  def test_borrow_checker_tracks_closure_bound_by_if_let_in_match(self) -> None:
    code = """
    func make_reader(flag: bool): () -> int {
      var x: int = 10;
      let opt_fn: (() -> int)? = () -> x;
      let chosen = match flag {
        true -> {
          if let cb = opt_fn {
            yield cb;
          } else {
            yield () -> 0;
          }
        },
        ... -> () -> 0
      };
      return chosen;
    }
    """
    with self.assertRaises(SemanticError) as ctx:
      self._check(code)
    self.assertIn("capture", str(ctx.exception).lower())

  def test_borrow_checker_tracks_closure_bound_by_guard_let_in_match(
    self,
  ) -> None:
    code = """
    func make_reader(flag: bool): () -> int {
      var x: int = 10;
      let opt_fn: (() -> int)? = () -> x;
      let chosen = match flag {
        true -> {
          guard let cb = opt_fn else {
            yield () -> 0;
          }
          yield cb;
        },
        ... -> () -> 0
      };
      return chosen;
    }
    """
    with self.assertRaises(SemanticError) as ctx:
      self._check(code)
    self.assertIn("capture", str(ctx.exception).lower())

  def test_borrow_checker_tracks_proto_ancestor_bound_by_guard_let_in_match(
    self,
  ) -> None:
    code = """
    proto Node { var val: int; }
    func pair(var parent: Node, child: Node): int {
      parent.val = 2;
      return child.val;
    }
    func test_alias(flag: bool): int {
      var a = Arena();
      var base = Node { val = 1 } in a;
      let opt_c: Node? = clone base in a;
      let other = Node { val = 9 } in a;
      let chosen = match flag {
        true -> {
          guard let c = opt_c else {
            return 0;
          }
          yield c;
        },
        ... -> other
      };
      return pair(base, chosen);
    }
    """
    with self.assertRaises(SemanticError) as ctx:
      self._check(code)
    self.assertIn("base", str(ctx.exception))

  def test_effect_scanner_walks_explicit_lambda_captures_of_globals(
    self,
  ) -> None:
    code = """
    func reader(): int {
      let f = [copy g_num]() -> g_num;
      return f();
    }

    func mover(): int {
      let f = [move g_box]() -> g_box;
      return f();
    }
    """
    ast = parse_source(code)
    checker = TypeChecker(source_content=code)
    checker.module_var_globals.update({"g_num", "g_box"})
    checker._scan_func_global_accesses("reader", ast.declarations[0])
    checker._scan_func_global_accesses("mover", ast.declarations[1])
    self.assertIn("g_num", checker.func_direct_globals.get("reader", set()))
    self.assertIn("g_box", checker.func_direct_globals.get("mover", set()))
    self.assertIn(
      "g_box", checker.func_direct_global_writes.get("mover", set())
    )


if __name__ == "__main__":
  unittest.main()
