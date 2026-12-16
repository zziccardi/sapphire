"""Semantic validation for `std.testing` assertion calls.

Assertions in `std.testing` accept flexible named/positional aliases
(`actual`/`a`, `expected`/`b`, `tol`/`epsilon`, `msg`) and perform special
type narrowing (`assert_not_none(x)` narrows `T?` to `T`). Keeping this
logic in a dedicated module isolates it from general call resolution.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sapphire.parser.ast import (
  ArgumentNode,
  ASTNode,
  BinaryOpNode,
  CallNode,
  IdentifierNode,
  LiteralNode,
  MemberAccessNode,
)
from sapphire.semantics.types import (
  VOID_TYPE,
  ErrorType,
  InferredType,
  NoneType,
  OptionalType,
  PrimitiveType,
  StringType,
  Type,
  is_void_type,
)

type VisitedArg = tuple[ArgumentNode, Type]
type AssertionHandler = Callable[
  [Any, str, list[VisitedArg], MemberAccessNode, CallNode | None],
  Type,
]


def _is_str_or_none(t: Type) -> bool:
  if isinstance(t, (StringType, NoneType, ErrorType, InferredType)):
    return True
  if isinstance(t, OptionalType):
    return isinstance(t.base_type, (StringType, ErrorType, InferredType))
  return isinstance(t, PrimitiveType) and t.name in ("String", "none")


def _is_numeric(t: Type) -> bool:
  return isinstance(t, (ErrorType, InferredType)) or (
    isinstance(t, PrimitiveType) and t.name in ("int", "float")
  )


def _check_msg(checker: Any, member: str, entry: VisitedArg | None) -> None:
  if entry is not None and not _is_str_or_none(entry[1]):
    checker.error(
      f"'{member}' message argument expects 'String?', got '{entry[1]}'.",
      node=entry[0].expr,
    )


def _check_unknown_named_args(
  checker: Any,
  member: str,
  visited: list[VisitedArg],
  allowed: frozenset[str],
) -> None:
  for arg, _ in visited:
    if arg.name is not None and arg.name not in allowed:
      checker.error(
        f"Unknown named argument '{arg.name}' for '{member}'.",
        node=arg,
      )


def _pick_arg(
  visited: list[VisitedArg],
  positional: list[VisitedArg],
  names: tuple[str, ...],
  pos_index: int,
) -> VisitedArg | None:
  """Resolves an assertion argument by alias name, falling back to position."""
  return next(
    ((arg, typ) for arg, typ in visited if arg.name in names),
    positional[pos_index] if len(positional) > pos_index else None,
  )


def _check_optional_assertion(
  checker: Any,
  member: str,
  visited: list[VisitedArg],
  _callee_node: MemberAccessNode,
  call_node: CallNode | None,
) -> Type:
  if len(visited) > 2:
    checker.error(
      f"'{member}' takes at most 2 arguments, got {len(visited)}.",
      node=call_node,
    )
  opt_entry = next(
    ((a, t) for a, t in visited if a.name == "opt"),
    visited[0] if visited and visited[0][0].name is None else None,
  )
  msg_entry = next(
    ((a, t) for a, t in visited if a.name == "msg"),
    visited[1] if len(visited) >= 2 and visited[1][0].name is None else None,
  )
  _check_unknown_named_args(checker, member, visited, frozenset({"opt", "msg"}))
  _check_msg(checker, member, msg_entry)
  if opt_entry is None:
    checker.error(
      f"'{member}' requires an optional argument.",
      node=call_node,
    )
    return VOID_TYPE
  opt_arg, opt_type = opt_entry
  is_none_type = isinstance(opt_type, NoneType) or (
    isinstance(opt_type, PrimitiveType) and opt_type.name == "none"
  )
  if not isinstance(opt_type, OptionalType) and not is_none_type:
    checker.error(
      f"'{member}' expects an optional argument (T?), got '{opt_type}'.",
      node=opt_arg.expr,
    )
    return VOID_TYPE
  # `assert_not_none` aborts on `none`, so it safely narrows `T?` -> `T`;
  # soft `expect_not_none` continues execution and therefore returns `void`.
  if member == "assert_not_none" and isinstance(opt_type, OptionalType):
    return opt_type.base_type
  return VOID_TYPE


def _warn_unidiomatic_bool_assertion(
  checker: Any,
  member: str,
  bin_expr: BinaryOpNode,
  callee_node: MemberAccessNode,
  call_node: CallNode | None,
) -> None:
  prefix = "assert" if member.startswith("assert_") else "expect"
  is_positive = (member.endswith("_true") and bin_expr.op == "==") or (
    member.endswith("_false") and bin_expr.op == "!="
  )
  is_none_cmp = (
    isinstance(bin_expr.left, LiteralNode) and bin_expr.left.value is None
  ) or (
    isinstance(bin_expr.right, LiteralNode) and bin_expr.right.value is None
  )
  if is_none_cmp:
    suggested = f"{prefix}_none" if is_positive else f"{prefix}_not_none"
  else:
    suggested = f"{prefix}_eq" if is_positive else f"{prefix}_ne"
  recv_prefix = (
    f"{callee_node.receiver.name}."
    if isinstance(callee_node.receiver, IdentifierNode)
    else ""
  )
  checker.warning(
    f"Unidiomatic assertion '{member}' with '{bin_expr.op}' comparison.",
    node=call_node,
    hint=(
      f"Use '{recv_prefix}{suggested}(...)' for clearer failure diagnostics."
    ),
  )


def _check_bool_assertion(
  checker: Any,
  member: str,
  visited: list[VisitedArg],
  callee_node: MemberAccessNode,
  call_node: CallNode | None,
) -> Type:
  if len(visited) > 2:
    checker.error(
      f"'{member}' takes at most 2 arguments, got {len(visited)}.",
      node=call_node,
    )
  cond_entry = next(
    ((a, t) for a, t in visited if a.name == "cond"),
    visited[0] if visited and visited[0][0].name is None else None,
  )
  msg_entry = next(
    ((a, t) for a, t in visited if a.name == "msg"),
    visited[1] if len(visited) >= 2 and visited[1][0].name is None else None,
  )
  _check_unknown_named_args(
    checker, member, visited, frozenset({"cond", "msg"})
  )
  _check_msg(checker, member, msg_entry)
  if cond_entry is None:
    checker.error(
      f"'{member}' requires a boolean condition argument.", node=call_node
    )
    return VOID_TYPE
  if not isinstance(cond_entry[1], (ErrorType, InferredType)) and (
    cond_entry[1] != PrimitiveType("bool")
  ):
    checker.error(
      f"'{member}' expects 'bool', got '{cond_entry[1]}'.",
      node=cond_entry[0].expr,
    )
  if isinstance(cond_entry[0].expr, BinaryOpNode) and cond_entry[0].expr.op in (
    "==",
    "!=",
  ):
    _warn_unidiomatic_bool_assertion(
      checker, member, cond_entry[0].expr, callee_node, call_node
    )
  return VOID_TYPE


def _check_equality_assertion(
  checker: Any,
  member: str,
  visited: list[VisitedArg],
  _callee_node: MemberAccessNode,
  call_node: CallNode | None,
) -> Type:
  if len(visited) < 2 or len(visited) > 3:
    checker.error(
      f"'{member}' expects 2 to 3 arguments, got {len(visited)}.",
      node=call_node,
    )
  _check_unknown_named_args(
    checker,
    member,
    visited,
    frozenset({"actual", "expected", "a", "b", "msg"}),
  )
  pos = [entry for entry in visited if entry[0].name is None]
  a_entry = _pick_arg(visited, pos, ("actual", "a"), 0)
  b_entry = _pick_arg(visited, pos, ("expected", "b"), 1)
  msg_entry = _pick_arg(visited, pos, ("msg",), 2)
  _check_msg(checker, member, msg_entry)
  if a_entry is not None and b_entry is not None:
    at, bt = a_entry[1], b_entry[1]
    if (
      not isinstance(at, (ErrorType, InferredType))
      and not isinstance(bt, (ErrorType, InferredType))
      and not at.is_compatible(bt)
      and not bt.is_compatible(at)
    ):
      checker.error(
        f"'{member}' cannot compare incompatible types '{at}' and '{bt}'.",
        node=call_node,
      )
  return VOID_TYPE


def _check_almost_eq_assertion(
  checker: Any,
  member: str,
  visited: list[VisitedArg],
  _callee_node: MemberAccessNode,
  call_node: CallNode | None,
) -> Type:
  if len(visited) < 2 or len(visited) > 4:
    checker.error(
      f"'{member}' expects 2 to 4 arguments, got {len(visited)}.",
      node=call_node,
    )
  _check_unknown_named_args(
    checker,
    member,
    visited,
    frozenset({"actual", "expected", "a", "b", "tol", "epsilon", "msg"}),
  )
  pos = [entry for entry in visited if entry[0].name is None]
  a_entry = _pick_arg(visited, pos, ("actual", "a"), 0)
  b_entry = _pick_arg(visited, pos, ("expected", "b"), 1)
  tol_entry = _pick_arg(visited, pos, ("tol", "epsilon"), 2)
  msg_entry = _pick_arg(visited, pos, ("msg",), 3)
  for label, entry in (("actual", a_entry), ("expected", b_entry)):
    if entry is not None and not _is_numeric(entry[1]):
      checker.error(
        f"'{member}' {label} argument expects 'float', got '{entry[1]}'.",
        node=entry[0].expr,
      )
  if tol_entry is not None and not _is_numeric(tol_entry[1]):
    checker.error(
      f"'{member}' tolerance argument expects 'float', got '{tol_entry[1]}'.",
      node=tol_entry[0].expr,
    )
  _check_msg(checker, member, msg_entry)
  return VOID_TYPE


def _check_fail_assertion(
  checker: Any,
  member: str,
  visited: list[VisitedArg],
  _callee_node: MemberAccessNode,
  call_node: CallNode | None,
) -> Type:
  if len(visited) > 1:
    checker.error(
      f"'fail' takes at most 1 argument, got {len(visited)}.",
      node=call_node,
    )
  _check_unknown_named_args(checker, member, visited, frozenset({"msg"}))
  _check_msg(checker, member, visited[0] if visited else None)
  return VOID_TYPE


ASSERTION_HANDLERS: dict[str, AssertionHandler] = {
  "assert_not_none": _check_optional_assertion,
  "assert_none": _check_optional_assertion,
  "expect_not_none": _check_optional_assertion,
  "expect_none": _check_optional_assertion,
  "assert_true": _check_bool_assertion,
  "assert_false": _check_bool_assertion,
  "expect_true": _check_bool_assertion,
  "expect_false": _check_bool_assertion,
  "assert_eq": _check_equality_assertion,
  "assert_ne": _check_equality_assertion,
  "expect_eq": _check_equality_assertion,
  "expect_ne": _check_equality_assertion,
  "assert_almost_eq": _check_almost_eq_assertion,
  "expect_almost_eq": _check_almost_eq_assertion,
  "fail": _check_fail_assertion,
}


def check_testing_assertion_call(
  checker: Any,
  arguments: list[ArgumentNode],
  callee_node: ASTNode | None = None,
  call_node: CallNode | None = None,
) -> Type:
  """Validates `std.testing` assertion calls and resolves their return type."""
  seen_named = False
  visited: list[VisitedArg] = []
  for arg in arguments:
    if arg.name:
      seen_named = True
    elif seen_named:
      checker.error(
        "Positional argument cannot follow a named argument.",
        node=arg,
      )
    arg_type = checker._visit_call_arg_expr(arg.expr, None)
    if checker._is_type_expression(arg.expr):
      checker.error(
        f"Cannot pass type '{arg_type}' as a runtime value.",
        node=arg,
      )
    elif is_void_type(arg_type):
      checker.error(
        "Cannot pass 'void' expression as argument.",
        node=arg,
      )
    visited.append((arg, arg_type))

  if not isinstance(callee_node, MemberAccessNode):
    return VOID_TYPE

  handler = ASSERTION_HANDLERS.get(callee_node.member)
  if handler is None:
    return VOID_TYPE
  return handler(checker, callee_node.member, visited, callee_node, call_node)
