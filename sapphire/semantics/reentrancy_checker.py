"""Module-level mutable global reentrancy checking.

Prevents passing a mutable non-primitive module global by reference (or
invoking a method on it) when the callee's transitive call graph also accesses
or mutates that same global, which would violate Sapphire's exclusivity rules.
"""

from __future__ import annotations

from typing import Any

from sapphire.parser.ast import (
  ArgumentNode,
  CallNode,
  IdentifierNode,
  MemberAccessNode,
)
from sapphire.semantics.borrow_checker import BorrowChecker
from sapphire.semantics.symbol_table import FunctionSymbol, VariableSymbol
from sapphire.semantics.types import (
  ArrayType,
  CoroutineType,
  FunctionType,
  MapType,
  OptionalType,
  RefType,
  SharedRefType,
  StringType,
  StructType,
  TraitType,
)


def _resolve_callee_global_keys(
  checker: Any,
  node: CallNode,
  is_constructor: bool,
) -> tuple[list[str], bool]:
  """Returns `(matching_keys, has_dynamic_callee)` for reentrancy lookup."""
  callee_transitive = checker.func_transitive_globals
  callee_dynamic = checker.func_transitive_dynamic
  matching_keys: list[str] = []
  is_known_func = False

  if is_constructor and isinstance(node.callee, IdentifierNode):
    ctor_t = checker.symbol_table.lookup_type(node.callee.name)
    if isinstance(ctor_t, StructType):
      is_known_func = True
      matching_keys = [
        k
        for k in checker._resolve_struct_method_callees(ctor_t.name, "__init__")
        if k in callee_transitive
      ]
  elif isinstance(node.callee, IdentifierNode):
    callee_id = node.callee.name
    if isinstance(checker.symbol_table.lookup(callee_id), FunctionSymbol):
      is_known_func = True
    if callee_id in callee_transitive:
      matching_keys = [callee_id]
  elif isinstance(node.callee, MemberAccessNode):
    recv_t = checker.node_types.get(node.callee.receiver)
    recv_sn = checker._extract_struct_name_from_type(recv_t)
    is_known_func = True
    if recv_sn is not None:
      matching_keys = [
        k
        for k in checker._resolve_struct_method_callees(
          recv_sn, node.callee.member
        )
        if k in callee_transitive
      ]
    elif recv_t is None or isinstance(recv_t, TraitType):
      # Dynamic/trait dispatch can target any implementor's method; match all
      # methods sharing the suffix conservatively to prevent hidden aliasing.
      suffix = f".{node.callee.member}"
      matching_keys = [k for k in callee_transitive if k.endswith(suffix)]

  has_dynamic_callee = not is_known_func or any(
    k in callee_dynamic for k in matching_keys
  )
  return matching_keys, has_dynamic_callee


def _global_related_span(
  checker: Any,
  matching_keys: list[str],
  root_name: str,
  writes_only: bool,
) -> list[Any] | None:
  node_map = (
    checker.func_global_write_nodes
    if writes_only
    else checker.func_global_access_nodes
  )
  verb = "mutated" if writes_only else "accessed"
  for key in matching_keys:
    site = node_map.get((key, root_name))
    if site is not None:
      span = checker.make_related_span(
        f"global '{root_name}' {verb} here in '{key}'", site
      )
      if span is not None:
        return [span]
  return None


def _extract_param_metadata(
  node: CallNode,
  signature: FunctionType | None,
  is_constructor: bool,
) -> tuple[list[bool], list[str]]:
  if signature is None:
    return [], []
  expected_mutabilities = list(signature.param_mutabilities or [])
  expected_param_names = list(signature.param_names or [])
  # Strip implicit `self` from bound method signatures so parameter indices
  # align with `node.arguments` (constructors receive no explicit receiver).
  if (
    not is_constructor
    and signature.has_self
    and isinstance(node.callee, MemberAccessNode)
  ):
    expected_mutabilities = expected_mutabilities[1:]
    expected_param_names = (
      expected_param_names[1:] if expected_param_names else []
    )
  return expected_mutabilities, expected_param_names


def _emit_global_alias_error(
  checker: Any,
  msg: str,
  node: CallNode,
  hint: str,
  related: Any = None,
) -> None:
  """Emits a global reentrancy aliasing diagnostic with E_BORROW_ALIAS."""
  checker.error(
    msg, node=node, code="E_BORROW_ALIAS", hint=hint, related=related
  )


def _check_arg_reentrancy(
  checker: Any,
  node: CallNode,
  idx: int,
  arg: ArgumentNode,
  expected_mutabilities: list[bool],
  expected_param_names: list[str],
  matching_keys: list[str],
  has_dynamic_callee: bool,
) -> None:
  arg_path = BorrowChecker.get_lvalue_path(checker.symbol_table, arg.expr)
  if not arg_path:
    return
  root, _ = arg_path
  if root not in checker.module_var_globals:
    return
  root_sym = checker.symbol_table.lookup(root)
  if not isinstance(root_sym, VariableSymbol):
    return

  param_idx = (
    expected_param_names.index(arg.name)
    if arg.name and expected_param_names and arg.name in expected_param_names
    else idx
  )
  is_mut_param = param_idx < len(expected_mutabilities) and bool(
    expected_mutabilities[param_idx]
  )
  # Primitives passed by value cannot alias; `var` params borrow the global.
  if not is_mut_param and not BorrowChecker.is_reference_type(
    root_sym.symbol_type
  ):
    return

  if root in checker.exported_var_globals:
    _emit_global_alias_error(
      checker,
      f"Cannot pass exported mutable global '{root}' by reference.",
      node,
      f"Pass 'copy {root}' for a snapshot, or keep '{root}' private to this "
      "module.",
    )
  elif has_dynamic_callee:
    _emit_global_alias_error(
      checker,
      f"Cannot pass mutable global '{root}' by reference to a dynamic or "
      "higher-order function.",
      node,
      f"The compiler cannot prove the dynamic callee does not also access "
      f"'{root}'. Pass 'copy {root}' for a snapshot or call a concrete "
      "function directly.",
    )
  elif is_mut_param and any(
    root in checker.func_transitive_globals.get(k, set()) for k in matching_keys
  ):
    _emit_global_alias_error(
      checker,
      f"Cannot pass mutable global '{root}' by reference: the callee also "
      f"accesses '{root}' directly (mutable global aliasing conflict).",
      node,
      f"Pass 'copy {root}' if a snapshot is sufficient, or avoid accessing "
      f"'{root}' directly inside the callee while borrowing it via a "
      "parameter.",
      _global_related_span(checker, matching_keys, root, writes_only=False),
    )
  elif not is_mut_param and any(
    root in checker.func_transitive_global_writes.get(k, set())
    for k in matching_keys
  ):
    _emit_global_alias_error(
      checker,
      f"Cannot pass mutable global '{root}' by reference: the callee also "
      f"mutates '{root}' directly (mutable global aliasing conflict).",
      node,
      f"Pass 'copy {root}' if a snapshot is sufficient, or avoid mutating "
      f"'{root}' directly inside the callee while borrowing it via a "
      "parameter.",
      _global_related_span(checker, matching_keys, root, writes_only=True),
    )


def _is_receiver_mutating(checker: Any, callee: MemberAccessNode) -> bool:
  recv_t = checker.node_types.get(callee.receiver)
  if isinstance(recv_t, OptionalType):
    recv_t = recv_t.base_type
  if isinstance(recv_t, (RefType, SharedRefType)):
    recv_t = recv_t.inner_type
  if isinstance(recv_t, StructType):
    method_obj = recv_t.get_method(callee.member, checker.symbol_table)
    if method_obj is not None:
      return method_obj.modifier == "var"
    return True
  if isinstance(recv_t, (ArrayType, MapType, StringType)):
    return callee.member in checker._mutating_method_names
  if isinstance(recv_t, CoroutineType):
    return callee.member in ("step", "reset")
  return True


def _check_receiver_reentrancy(
  checker: Any,
  node: CallNode,
  callee: MemberAccessNode,
  matching_keys: list[str],
  has_dynamic_callee: bool,
) -> None:
  recv_path = BorrowChecker.get_lvalue_path(
    checker.symbol_table, callee.receiver
  )
  if not recv_path:
    return
  root, _ = recv_path
  if root not in checker.module_var_globals:
    return
  root_sym = checker.symbol_table.lookup(root)
  if not (
    isinstance(root_sym, VariableSymbol)
    and BorrowChecker.is_reference_type(root_sym.symbol_type)
  ):
    return

  is_mut_recv = _is_receiver_mutating(checker, callee)
  if has_dynamic_callee:
    checker.error(
      f"Cannot invoke method '{callee.member}' on mutable "
      f"global '{root}' through a dynamic or higher-order callee.",
      node=node,
      code="E_BORROW_ALIAS",
      hint=(
        f"The compiler cannot prove the dynamic call does not also access "
        f"'{root}'. Copy '{root}' into a local variable or avoid dynamic "
        "dispatch on the global."
      ),
    )
  elif is_mut_recv and any(
    root in checker.func_transitive_globals.get(k, set()) for k in matching_keys
  ):
    checker.error(
      f"Cannot invoke method '{callee.member}' on mutable "
      f"global '{root}': the method also accesses '{root}' directly "
      "(mutable global aliasing conflict).",
      node=node,
      code="E_BORROW_ALIAS",
      hint=(
        f"Avoid referencing '{root}' directly inside "
        f"'{callee.member}' (use 'self' instead)."
      ),
      related=_global_related_span(
        checker, matching_keys, root, writes_only=False
      ),
    )
  elif not is_mut_recv and any(
    root in checker.func_transitive_global_writes.get(k, set())
    for k in matching_keys
  ):
    checker.error(
      f"Cannot invoke method '{callee.member}' on mutable "
      f"global '{root}': the method also mutates '{root}' directly "
      "(mutable global aliasing conflict).",
      node=node,
      code="E_BORROW_ALIAS",
      hint=(
        f"Avoid mutating '{root}' directly inside "
        f"'{callee.member}' while borrowing '{root}' as 'self'."
      ),
      related=_global_related_span(
        checker, matching_keys, root, writes_only=True
      ),
    )


def check_module_var_reentrancy(
  checker: Any,
  node: CallNode,
  signature: FunctionType | None = None,
  is_constructor: bool = False,
) -> None:
  """Rejects passing mutable non-primitive globals that the callee mutates
  (or reads when passed mutably).
  """
  matching_keys, has_dynamic_callee = _resolve_callee_global_keys(
    checker, node, is_constructor
  )
  expected_mutabilities, expected_param_names = _extract_param_metadata(
    node, signature, is_constructor
  )
  for idx, arg in enumerate(node.arguments):
    _check_arg_reentrancy(
      checker,
      node,
      idx,
      arg,
      expected_mutabilities,
      expected_param_names,
      matching_keys,
      has_dynamic_callee,
    )
  if isinstance(node.callee, MemberAccessNode):
    _check_receiver_reentrancy(
      checker, node, node.callee, matching_keys, has_dynamic_callee
    )
