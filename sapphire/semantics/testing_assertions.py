"""Semantic validation and canonical signatures for `std.testing` assertions.

Assertions in `std.testing` use canonical parameter names (`cond`, `opt`,
`actual`, `expected`, `epsilon`, `msg`), perform special type narrowing
(`assert_not_none(x)` narrows `T?` to `T`), and populate `CallResolution`
through `_finalize_call_eval_order` so both Python and Lua backends handle
named, reordered, and skipped-optional arguments consistently.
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
  FunctionType,
  GenericTypeParameter,
  InferredType,
  NoneType,
  OptionalType,
  PrimitiveType,
  StringType,
  Type,
  is_void_type,
)

type VisitedArg = tuple[ArgumentNode, Type]
type BoundArgs = dict[int, VisitedArg]
type AssertionHandler = Callable[
  [Any, str, BoundArgs, MemberAccessNode, CallNode | None],
  Type,
]

_TESTING_T = GenericTypeParameter("T")
_OPT_STR = OptionalType(StringType())
_BOOL_T = PrimitiveType("bool")
_FLOAT_T = PrimitiveType("float")

# Canonical specs for all `std.testing` assertions:
# name -> (param_names, param_types, num_defaults, return_type)
TESTING_ASSERTION_SPECS: dict[
  str, tuple[list[str], list[Type], int, Type]
] = {
  "assert_true": (["cond", "msg"], [_BOOL_T, _OPT_STR], 1, VOID_TYPE),
  "assert_false": (["cond", "msg"], [_BOOL_T, _OPT_STR], 1, VOID_TYPE),
  "assert_eq": (
    ["actual", "expected", "msg"],
    [_TESTING_T, _TESTING_T, _OPT_STR],
    1,
    VOID_TYPE,
  ),
  "assert_ne": (
    ["actual", "expected", "msg"],
    [_TESTING_T, _TESTING_T, _OPT_STR],
    1,
    VOID_TYPE,
  ),
  "assert_almost_eq": (
    ["actual", "expected", "epsilon", "msg"],
    [_FLOAT_T, _FLOAT_T, _FLOAT_T, _OPT_STR],
    2,
    VOID_TYPE,
  ),
  "assert_none": (
    ["opt", "msg"],
    [OptionalType(_TESTING_T), _OPT_STR],
    1,
    VOID_TYPE,
  ),
  "assert_not_none": (
    ["opt", "msg"],
    [OptionalType(_TESTING_T), _OPT_STR],
    1,
    _TESTING_T,
  ),
  "fail": (["msg"], [_OPT_STR], 1, VOID_TYPE),
  "expect_true": (["cond", "msg"], [_BOOL_T, _OPT_STR], 1, VOID_TYPE),
  "expect_false": (["cond", "msg"], [_BOOL_T, _OPT_STR], 1, VOID_TYPE),
  "expect_eq": (
    ["actual", "expected", "msg"],
    [_TESTING_T, _TESTING_T, _OPT_STR],
    1,
    VOID_TYPE,
  ),
  "expect_ne": (
    ["actual", "expected", "msg"],
    [_TESTING_T, _TESTING_T, _OPT_STR],
    1,
    VOID_TYPE,
  ),
  "expect_almost_eq": (
    ["actual", "expected", "epsilon", "msg"],
    [_FLOAT_T, _FLOAT_T, _FLOAT_T, _OPT_STR],
    2,
    VOID_TYPE,
  ),
  "expect_none": (
    ["opt", "msg"],
    [OptionalType(_TESTING_T), _OPT_STR],
    1,
    VOID_TYPE,
  ),
  "expect_not_none": (
    ["opt", "msg"],
    [OptionalType(_TESTING_T), _OPT_STR],
    1,
    VOID_TYPE,
  ),
}


def make_testing_assertion_type(name: str) -> FunctionType:
  """Builds the canonical `FunctionType` for a `std.testing` assertion."""
  param_names, param_types, num_defaults, return_type = (
    TESTING_ASSERTION_SPECS[name]
  )
  fn_t = FunctionType(
    param_types=list(param_types),
    return_type=return_type,
    param_names=list(param_names),
    num_defaults=num_defaults,
  )
  fn_t.is_testing_assertion = True
  return fn_t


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


def _check_testing_arity(
  checker: Any,
  member: str,
  arg_count: int,
  min_required: int,
  num_params: int,
  call_node: CallNode | None,
) -> bool:
  """Validates argument count for a `std.testing` assertion call."""
  if min_required >= 2 and (arg_count < min_required or arg_count > num_params):
    checker.error(
      f"'{member}' expects {min_required} to {num_params} arguments, "
      f"got {arg_count}.",
      node=call_node,
    )
    return True
  if min_required < 2 and arg_count > num_params:
    plural = "argument" if num_params == 1 else "arguments"
    checker.error(
      f"'{member}' takes at most {num_params} {plural}, got {arg_count}.",
      node=call_node,
    )
    return True
  return False


def _bind_testing_args(
  checker: Any,
  member: str,
  visited: list[VisitedArg],
  param_names: list[str],
  num_defaults: int,
  call_node: CallNode | None,
) -> tuple[BoundArgs, list[int | None], bool]:
  """Binds positional and canonical named args into parameter slots."""
  num_params = len(param_names)
  min_required = num_params - num_defaults
  has_binding_error = _check_testing_arity(
    checker, member, len(visited), min_required, num_params, call_node
  )

  # Map each positional or canonical named argument to its target slot so
  # both semantic checks and Lua call lowering see identical slot bindings.
  bound: BoundArgs = {}
  arg_param_indices: list[int | None] = []
  pos_idx = 0
  for arg, arg_t in visited:
    slot: int | None = None
    if arg.name is not None:
      if arg.name not in param_names:
        checker.error(
          f"Unknown named argument '{arg.name}' for '{member}'.",
          node=arg,
        )
        has_binding_error = True
      else:
        cand = param_names.index(arg.name)
        if cand in bound:
          checker.error(
            f"Multiple values provided for parameter '{arg.name}' in "
            f"'{member}'.",
            node=arg,
          )
          has_binding_error = True
        else:
          slot = cand
          bound[slot] = (arg, arg_t)
    else:
      if pos_idx < num_params:
        slot = pos_idx
        bound[slot] = (arg, arg_t)
      pos_idx += 1
    arg_param_indices.append(slot)

  if not has_binding_error:
    for req_idx in range(min_required):
      if req_idx not in bound:
        checker.error(
          f"Missing required argument '{param_names[req_idx]}' for '{member}'.",
          node=call_node,
        )
        has_binding_error = True

  return bound, arg_param_indices, has_binding_error


def _check_optional_assertion(
  checker: Any,
  member: str,
  bound: BoundArgs,
  _callee_node: MemberAccessNode,
  _call_node: CallNode | None,
) -> Type:
  opt_entry = bound.get(0)
  _check_msg(checker, member, bound.get(1))
  if opt_entry is None:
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
  bound: BoundArgs,
  callee_node: MemberAccessNode,
  call_node: CallNode | None,
) -> Type:
  cond_entry = bound.get(0)
  _check_msg(checker, member, bound.get(1))
  if cond_entry is None:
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
  bound: BoundArgs,
  _callee_node: MemberAccessNode,
  call_node: CallNode | None,
) -> Type:
  a_entry = bound.get(0)
  b_entry = bound.get(1)
  _check_msg(checker, member, bound.get(2))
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
  bound: BoundArgs,
  _callee_node: MemberAccessNode,
  _call_node: CallNode | None,
) -> Type:
  a_entry = bound.get(0)
  b_entry = bound.get(1)
  eps_entry = bound.get(2)
  for label, entry in (("actual", a_entry), ("expected", b_entry)):
    if entry is not None and not _is_numeric(entry[1]):
      checker.error(
        f"'{member}' {label} argument expects 'float', got '{entry[1]}'.",
        node=entry[0].expr,
      )
  if eps_entry is not None and not _is_numeric(eps_entry[1]):
    checker.error(
      f"'{member}' epsilon argument expects 'float', got '{eps_entry[1]}'.",
      node=eps_entry[0].expr,
    )
  _check_msg(checker, member, bound.get(3))
  return VOID_TYPE


def _check_fail_assertion(
  checker: Any,
  member: str,
  bound: BoundArgs,
  _callee_node: MemberAccessNode,
  _call_node: CallNode | None,
) -> Type:
  _check_msg(checker, member, bound.get(0))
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
  has_order_error = False
  visited: list[VisitedArg] = []
  for arg in arguments:
    if arg.name:
      seen_named = True
    elif seen_named:
      checker.error(
        "Positional argument cannot follow a named argument.",
        node=arg,
      )
      has_order_error = True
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

  member = callee_node.member
  spec = TESTING_ASSERTION_SPECS.get(member)
  handler = ASSERTION_HANDLERS.get(member)
  if spec is None or handler is None:
    return VOID_TYPE

  param_names, _, num_defaults, _ = spec
  bound, arg_param_indices, has_binding_error = _bind_testing_args(
    checker, member, visited, param_names, num_defaults, call_node
  )
  ret_type = handler(checker, member, bound, callee_node, call_node)

  if call_node is not None and not has_order_error and not has_binding_error:
    # Populate CallResolution (resolved_arguments, omitted_arg_slots,
    # eval_order_slots) so Lua emits canonical positional args with nil-padded
    # omitted optional slots and lifts reordered impure args to straight-line
    # local temps (avoiding LuaJIT FNEW IIFEs).
    bound_nodes = {slot: entry[0] for slot, entry in bound.items()}
    checker._finalize_call_eval_order(
      call_node,
      arguments,
      callee_node,
      bound_nodes,
      arg_param_indices,
      is_extern_callee=True,
    )

  return ret_type
