"""Semantic lint checks for Sapphire."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from sapphire.common.error_codes import WarningCode
from sapphire.parser.ast import (
  ArrayLiteralNode,
  AssignmentNode,
  ASTNode,
  BinaryOpNode,
  CallNode,
  CopyNode,
  ExprStmtNode,
  ForNode,
  FuncDeclNode,
  GuardStmtNode,
  IdentifierNode,
  IfNode,
  IndexExprNode,
  LambdaNode,
  LiteralNode,
  MapLiteralNode,
  MemberAccessNode,
  MoveNode,
  SourceSpan,
  TraitMemberNode,
  UnaryOpNode,
  VarDeclNode,
)
from sapphire.semantics.borrow_checker import BorrowChecker
from sapphire.semantics.semantic_context import TypeCheckerProtocol
from sapphire.semantics.symbol_table import (
  ArrayType,
  CoroutineType,
  FunctionType,
  MapType,
  NoneType,
  OptionalType,
  PrimitiveType,
  RefType,
  StructType,
  TraitType,
  VariableSymbol,
)

_STRUCTURAL_MAP_MUTATIONS = frozenset(
  {"remove", "clear", "insert", "get_or_insert", "set"}
)
_BUILTIN_MUTATING_METHODS = frozenset(
  {"push", "pop", "insert", "remove", "clear", "set", "sort"}
)


def node_for_span(span: SourceSpan | None, fallback: ASTNode) -> ASTNode:
  """Returns an ASTNode carrying *span* coordinates, or *fallback* if empty."""
  if span is None or span.start_line is None:
    return fallback
  node = ASTNode()
  node.start_line = span.start_line
  node.start_column = span.start_column
  node.end_line = span.end_line
  node.end_column = span.end_column
  node.length = span.length
  node.file_uri = fallback.file_uri
  return node


def _exprs_equal(a: ASTNode | None, b: ASTNode | None) -> bool:
  """Returns True when two AST expressions are structurally identical."""
  if a is None or b is None or type(a) is not type(b):
    return False
  if isinstance(a, IdentifierNode) and isinstance(b, IdentifierNode):
    return a.name == b.name
  if isinstance(a, MemberAccessNode) and isinstance(b, MemberAccessNode):
    return (
      a.member == b.member
      and a.is_optional == b.is_optional
      and _exprs_equal(a.receiver, b.receiver)
    )
  if isinstance(a, LiteralNode) and isinstance(b, LiteralNode):
    return a.value == b.value and a.lit_type == b.lit_type
  if isinstance(a, IndexExprNode) and isinstance(b, IndexExprNode):
    return _exprs_equal(a.array, b.array) and _exprs_equal(a.index, b.index)
  if isinstance(a, UnaryOpNode) and isinstance(b, UnaryOpNode):
    return a.op == b.op and _exprs_equal(a.expr, b.expr)
  if isinstance(a, BinaryOpNode) and isinstance(b, BinaryOpNode):
    return (
      a.op == b.op
      and _exprs_equal(a.left, b.left)
      and _exprs_equal(a.right, b.right)
    )
  return False


def _extract_map_contains(
  expr: ASTNode | None, node_types: dict[ASTNode, Any]
) -> tuple[CallNode, ASTNode, ASTNode] | None:
  """Extracts `(call, receiver, key_expr)` if `expr` is `map.contains(k)`."""
  if not (
    isinstance(expr, CallNode)
    and isinstance(expr.callee, MemberAccessNode)
    and expr.callee.member == "contains"
    and not expr.callee.is_optional
    and len(expr.arguments) == 1
  ):
    return None
  recv = expr.callee.receiver
  if not isinstance(node_types.get(recv), MapType):
    return None
  arg = expr.arguments[0]
  key_expr = arg.expr
  return (expr, recv, key_expr)


def _collect_contains_in_and_chain(
  cond: ASTNode | None, node_types: dict[ASTNode, Any]
) -> list[tuple[CallNode, ASTNode, ASTNode, list[ASTNode]]]:
  """Finds `map.contains(k)` checks in `cond` and the RHS subtrees guarded by
  them.
  """
  results: list[tuple[CallNode, ASTNode, ASTNode, list[ASTNode]]] = []
  if cond is None:
    return results

  # Flatten left- or right-associated `&&` chains in evaluation order.
  terms: list[ASTNode] = []

  def _flatten_and(node: ASTNode) -> None:
    if isinstance(node, BinaryOpNode) and node.op == "&&":
      _flatten_and(node.left)
      _flatten_and(node.right)
    else:
      terms.append(node)

  _flatten_and(cond)
  for idx, term in enumerate(terms):
    extracted = _extract_map_contains(term, node_types)
    if extracted:
      call_node, recv, key_expr = extracted
      results.append((call_node, recv, key_expr, terms[idx + 1 :]))
  return results


def _is_matching_map_get(node: ASTNode, recv: ASTNode, key: ASTNode) -> bool:
  if not (
    isinstance(node, CallNode)
    and isinstance(node.callee, MemberAccessNode)
    and node.callee.member == "get"
    and not node.callee.is_optional
    and len(node.arguments) == 1
  ):
    return False
  arg = node.arguments[0]
  arg_expr = arg.expr
  return _exprs_equal(node.callee.receiver, recv) and _exprs_equal(
    arg_expr, key
  )


def _is_rooted_at_matching_index(
  node: ASTNode | None, recv: ASTNode, key: ASTNode
) -> bool:
  """Returns True if `node` is `recv[key]` or a member/index chain rooted at it.
  """
  cur = node
  while cur is not None:
    if isinstance(cur, IndexExprNode):
      if _exprs_equal(cur.array, recv) and _exprs_equal(cur.index, key):
        return True
      cur = cur.array
    elif isinstance(cur, MemberAccessNode):
      cur = cur.receiver
    else:
      return False
  return False


@dataclass(slots=True)
class _MapAccessScanState:
  """Mutable accumulator for `_scan_subtrees_for_map_access`."""

  has_access: bool = False
  has_in_place_mutation: bool = False
  has_direct_overwrite: bool = False
  has_recv_mutation: bool = False


def _scan_subtrees_for_map_access(
  checker: TypeCheckerProtocol,
  roots: list[ASTNode],
  recv: ASTNode,
  key: ASTNode,
) -> tuple[bool, bool, bool, bool]:
  """Scans AST subtrees for matching map accesses and conflicting mutations.

  Returns `(has_access, has_in_place_mutation, has_direct_overwrite,
  has_recv_mutation)`.
  """
  state = _MapAccessScanState()

  def _walk(node: Any, in_assign_target: bool = False) -> None:
    if node is None:
      return
    if isinstance(node, list):
      for item in node:
        _walk(item, in_assign_target=in_assign_target)
      return
    if not isinstance(node, ASTNode):
      return
    if isinstance(node, (FuncDeclNode, LambdaNode)):
      return

    if isinstance(node, AssignmentNode):
      for tgt in node.targets:
        if _exprs_equal(tgt, recv) or _exprs_equal(tgt, key):
          state.has_recv_mutation = True
        elif isinstance(tgt, IndexExprNode) and _exprs_equal(tgt.array, recv):
          if _exprs_equal(tgt.index, key):
            if node.op == "=":
              state.has_direct_overwrite = True
            else:
              state.has_access = True
              state.has_in_place_mutation = True
          else:
            state.has_recv_mutation = True
        elif _is_rooted_at_matching_index(tgt, recv, key):
          state.has_access = True
          state.has_in_place_mutation = True
        _walk(tgt, in_assign_target=True)
      for expr in node.exprs:
        _walk(expr, in_assign_target=False)
      return

    if isinstance(node, IndexExprNode):
      if _exprs_equal(node.array, recv) and _exprs_equal(node.index, key):
        if not in_assign_target:
          state.has_access = True
        return
    elif _is_matching_map_get(node, recv, key):
      state.has_access = True
      return
    elif isinstance(node, CallNode):
      ctx = getattr(checker, "context", None)
      call_res = ctx.get_call(node) if ctx is not None else None
      if call_res is not None and call_res.var_param_slots:
        for arg_idx, arg in enumerate(node.arguments):
          if arg_idx in call_res.var_param_slots:
            if _exprs_equal(arg.expr, recv) or _exprs_equal(arg.expr, key):
              state.has_recv_mutation = True
            elif _is_rooted_at_matching_index(arg.expr, recv, key):
              state.has_access = True
              state.has_in_place_mutation = True
      if isinstance(node.callee, MemberAccessNode):
        callee_recv = node.callee.receiver
        if (
          _exprs_equal(callee_recv, recv)
          and node.callee.member in _STRUCTURAL_MAP_MUTATIONS
        ):
          state.has_recv_mutation = True
        elif _is_rooted_at_matching_index(callee_recv, recv, key):
          state.has_access = True
          recv_t = checker.node_types.get(callee_recv)
          if isinstance(recv_t, OptionalType):
            recv_t = recv_t.base_type
          if isinstance(recv_t, RefType):
            recv_t = recv_t.inner_type
          is_mut_method = node.callee.member in _BUILTIN_MUTATING_METHODS
          if not is_mut_method and isinstance(recv_t, StructType):
            m = recv_t.get_method(node.callee.member, checker.symbol_table)
            if m is not None and m.modifier == "var":
              is_mut_method = True
          elif not is_mut_method and isinstance(recv_t, TraitType):
            tm = recv_t.methods.get(node.callee.member)
            if (
              tm is not None
              and isinstance(tm.ast_decl, TraitMemberNode)
              and tm.ast_decl.modifier == "var"
            ):
              is_mut_method = True
          if is_mut_method:
            state.has_in_place_mutation = True

    for attr_name, value in node.iter_fields():
      if attr_name.startswith("_"):
        continue
      if isinstance(value, (ASTNode, list)):
        _walk(value, in_assign_target=in_assign_target)

  _walk(roots)
  return (
    state.has_access,
    state.has_in_place_mutation,
    state.has_direct_overwrite,
    state.has_recv_mutation,
  )


def _is_mutable_lvalue(checker: TypeCheckerProtocol, recv: ASTNode) -> bool:
  res = BorrowChecker.get_lvalue_path(checker.symbol_table, recv)
  if not res:
    return False
  sym = checker.symbol_table.lookup(res[0])
  if isinstance(sym, VariableSymbol):
    return sym.is_mutable
  return False


def _maybe_warn_contains_access(
  checker: TypeCheckerProtocol,
  call_node: CallNode,
  recv: ASTNode,
  key_expr: ASTNode,
  subtrees: list[ASTNode],
  kind: str,
) -> None:
  has_access, has_in_place_mutation, has_direct_overwrite, has_recv_mutation = (
    _scan_subtrees_for_map_access(checker, subtrees, recv, key_expr)
  )
  if not has_access or has_direct_overwrite or has_recv_mutation:
    return
  if has_in_place_mutation and not _is_mutable_lvalue(checker, recv):
    return

  kw = f"{kind} var" if has_in_place_mutation else f"{kind} let"
  else_hint = " else { ... }" if kind == "guard" else ""
  checker.warning(
    "Double lookup on map via '.contains(...)' followed by "
    "indexing/'.get(...)'.",
    node=call_node,
    code=str(WarningCode.W_DOUBLE_MAP_LOOKUP),
    hint=f"Prefer '{kw} v ?= <map>.get(<key>){else_hint}' for a single lookup.",
  )


def check_if_contains_access(
  checker: TypeCheckerProtocol, node: IfNode
) -> None:
  """Warns on `if map.contains(k)` followed by `map[k]` / `map.get(k)`."""
  if not node.condition or not node.then_block:
    return
  for call_node, recv, key_expr, rhs_exprs in _collect_contains_in_and_chain(
    node.condition, checker.node_types
  ):
    subtrees: list[ASTNode] = list(rhs_exprs)
    subtrees.append(node.then_block)
    _maybe_warn_contains_access(
      checker, call_node, recv, key_expr, subtrees, "if"
    )


def check_guard_contains_access(
  checker: TypeCheckerProtocol,
  guard_node: GuardStmtNode,
  remaining_stmts: Sequence[ASTNode],
) -> None:
  """Warns on `guard map.contains(k)` followed by `map[k]` / `map.get(k)`."""
  if not remaining_stmts:
    return
  clauses = guard_node.clauses
  conds = [c.condition for c in clauses if c.condition is not None]
  if not conds and guard_node.condition is not None:
    conds = [guard_node.condition]
  for cond in conds:
    for call_node, recv, key_expr, rhs_exprs in _collect_contains_in_and_chain(
      cond, checker.node_types
    ):
      subtrees: list[ASTNode] = list(rhs_exprs) + list(remaining_stmts)
      _maybe_warn_contains_access(
        checker, call_node, recv, key_expr, subtrees, "guard"
      )


def check_discarded_optional(
  checker: TypeCheckerProtocol, stmt_node: ASTNode, expr_type: Any
) -> None:
  """Warns when an expression statement discards an optional (`T?`) result."""
  if not isinstance(expr_type, OptionalType):
    return

  inner: Any = expr_type
  while isinstance(inner, OptionalType):
    inner = inner.base_type
  if isinstance(inner, NoneType) or (
    isinstance(inner, PrimitiveType) and inner.name in ("none", "void")
  ):
    return

  expr = getattr(stmt_node, "expr", None)
  if isinstance(expr, CallNode) and isinstance(expr.callee, MemberAccessNode):
    m_res = checker.context.get_member(expr.callee)
    if (
      m_res is not None
      and (m_res.is_array_method or m_res.is_map_method)
      and expr.callee.member in ("pop", "remove")
    ):
      return
    recv_type = checker.node_types.get(expr.callee.receiver)
    while isinstance(recv_type, RefType):
      recv_type = recv_type.inner_type
    if isinstance(recv_type, CoroutineType) and expr.callee.member == "step":
      return

  checker.warning(
    f"Discarded optional result of type '{expr_type}'.",
    node=stmt_node,
    code=str(WarningCode.W_DISCARDED_OPTIONAL),
    hint=(
      "Handle the value (e.g. with 'if let ?=') or explicitly discard it "
      "with 'let _ = ...;'."
    ),
  )


def _unwrap_move_or_copy_ident(expr: ASTNode | None) -> str | None:
  """Returns identifier name if *expr* is `x`, `move x`, or `copy x`."""
  if isinstance(expr, (IdentifierNode, MoveNode)):
    return expr.name
  if isinstance(expr, CopyNode) and isinstance(expr.expr, IdentifierNode):
    return expr.expr.name
  return None


def _subtree_references_root(node: Any, root_name: str) -> bool:
  """Returns True if any IdentifierNode in *node* references *root_name*."""
  if node is None:
    return False
  if isinstance(node, list):
    return any(_subtree_references_root(item, root_name) for item in node)
  if isinstance(node, IdentifierNode):
    return node.name == root_name
  if isinstance(node, ASTNode):
    for attr_name, value in node.iter_fields():
      if attr_name.startswith("_"):
        continue
      if isinstance(value, (ASTNode, list)) and _subtree_references_root(
        value, root_name
      ):
        return True
  return False


def _extract_map_get_call(
  checker: TypeCheckerProtocol, expr: ASTNode | None
) -> tuple[ASTNode, ASTNode] | None:
  """Returns `(map_recv, key_expr)` if *expr* is `map.get(key)` on a Map."""
  if not (
    isinstance(expr, CallNode)
    and isinstance(expr.callee, MemberAccessNode)
    and expr.callee.member == "get"
    and not expr.callee.is_optional
    and len(expr.arguments) == 1
  ):
    return None
  recv = expr.callee.receiver
  recv_t = checker.node_types.get(recv)
  while isinstance(recv_t, RefType):
    recv_t = recv_t.inner_type
  if not isinstance(recv_t, MapType):
    return None
  return recv, expr.arguments[0].expr


def _warn_unaliased_copy_writeback(
  checker: TypeCheckerProtocol,
  stmt: VarDeclNode,
  var_name: str,
  src: ASTNode,
  src_t: Any,
  later_stmts: Sequence[ASTNode],
) -> None:
  """Warns on `var p = copy slot; ... slot = p;` when parent is unaliased."""
  if src_t is None or src_t.is_implicitly_copyable_type(checker.symbol_table):
    return
  if not _is_mutable_lvalue(checker, src):
    return
  lval_path = BorrowChecker.get_lvalue_path(checker.symbol_table, src)
  if not lval_path:
    return
  parent_root = lval_path[0]

  intervening_uses_parent = False
  for later in later_stmts:
    if (
      isinstance(later, AssignmentNode)
      and later.op == "="
      and len(later.targets) == 1
      and len(later.exprs) == 1
      and _exprs_equal(later.targets[0], src)
      and _unwrap_move_or_copy_ident(later.exprs[0]) == var_name
    ):
      if not intervening_uses_parent:
        if isinstance(src_t, OptionalType):
          rec = (
            "'<slot>?.<method>(...)' or "
            f"'if var {var_name} ?= <slot> {{ ... }}'"
          )
        else:
          rec = (
            f"a scoped mutable borrow ('var {var_name} = <slot>;') or "
            "mutating '<slot>' directly (e.g. '<slot>.<method>(...)')"
          )
        checker.warning(
          f"Copying into '{var_name}' and assigning back deep-copies the "
          "value unnecessarily.",
          node=stmt,
          code=str(WarningCode.W_COPY_WRITEBACK),
          hint=f"Prefer {rec}.",
        )
      return
    if _subtree_references_root(later, parent_root):
      intervening_uses_parent = True


def check_block_copy_writeback_antipatterns(
  checker: TypeCheckerProtocol, stmts: Sequence[ASTNode]
) -> None:
  """Warns on coalesce-copy-and-writeback and unaliased copy-out/write-back."""
  for idx, stmt in enumerate(stmts):
    if not (
      isinstance(stmt, VarDeclNode)
      and stmt.is_mutable
      and len(stmt.names) == 1
      and len(stmt.exprs) == 1
    ):
      continue
    var_name = stmt.names[0]
    init_expr = stmt.exprs[0]

    # 1. Coalesce-copy-and-writeback:
    #    `var row = (copy map.get(k)) ?? {}; ... map[k] = row;`
    #    (or `var row = copy (map.get(k) ?? {}); ... map[k] = row;`).
    coalesce_expr = (
      init_expr.expr if isinstance(init_expr, CopyNode) else init_expr
    )
    if (
      isinstance(coalesce_expr, BinaryOpNode)
      and coalesce_expr.op == "??"
      and isinstance(coalesce_expr.right, (MapLiteralNode, ArrayLiteralNode))
    ):
      lhs_expr = (
        coalesce_expr.left.expr
        if isinstance(coalesce_expr.left, CopyNode)
        else coalesce_expr.left
      )
      map_get = _extract_map_get_call(checker, lhs_expr)
      if map_get is not None:
        map_recv, key_expr = map_get
        for later in stmts[idx + 1 :]:
          if (
            isinstance(later, AssignmentNode)
            and later.op == "="
            and len(later.targets) == 1
            and len(later.exprs) == 1
            and isinstance(later.targets[0], IndexExprNode)
            and _exprs_equal(later.targets[0].array, map_recv)
            and _exprs_equal(later.targets[0].index, key_expr)
            and _unwrap_move_or_copy_ident(later.exprs[0]) == var_name
          ):
            checker.warning(
              f"Coalescing '.get(...) ?? ...' into '{var_name}' copies any "
              "existing entry before writing it back.",
              node=stmt,
              code=str(WarningCode.W_COPY_WRITEBACK),
              hint=(
                f"Use 'if var {var_name} ?= <map>.get(<key>) {{ ... }} else "
                "{ <map>[<key>] = ...; }' to mutate in place without copying."
              ),
            )
            break
      continue

    # 2. Unaliased copy-out, mutate, write-back:
    #    `var p = copy arr[i]; ... arr[i] = p;`
    if isinstance(init_expr, CopyNode) and isinstance(
      init_expr.expr, (IndexExprNode, MemberAccessNode)
    ):
      src = init_expr.expr
      _warn_unaliased_copy_writeback(
        checker,
        stmt,
        var_name,
        src,
        checker.node_types.get(src),
        stmts[idx + 1 :],
      )


def _body_may_mutate_map(node: Any, map_recv: ASTNode) -> bool:
  """Returns True if *node* may structurally mutate or alias *map_recv*."""
  if node is None:
    return False
  if isinstance(node, list):
    return any(_body_may_mutate_map(item, map_recv) for item in node)
  if isinstance(node, AssignmentNode):
    for target in node.targets:
      if isinstance(target, IndexExprNode) and _exprs_equal(
        target.array, map_recv
      ):
        return True
      if _exprs_equal(target, map_recv):
        return True
  if isinstance(node, CallNode):
    if (
      isinstance(node.callee, MemberAccessNode)
      and _exprs_equal(node.callee.receiver, map_recv)
      and node.callee.member in _STRUCTURAL_MAP_MUTATIONS
    ):
      return True
    for arg in node.arguments:
      if _exprs_equal(arg.expr, map_recv):
        return True
  if isinstance(node, ASTNode):
    for attr_name, value in node.iter_fields():
      if attr_name.startswith("_"):
        continue
      if isinstance(value, (ASTNode, list)) and _body_may_mutate_map(
        value, map_recv
      ):
        return True
  return False


def check_for_keys_values_allocation(
  checker: TypeCheckerProtocol, node: ForNode
) -> None:
  """Warns on `for k in map.keys()` / `map.values()` without map mutation."""
  if node.key_var is not None or node.is_mutable:
    return
  it = node.iterable
  if not (
    isinstance(it, CallNode)
    and isinstance(it.callee, MemberAccessNode)
    and it.callee.member in ("keys", "values")
    and not it.callee.is_optional
    and not it.arguments
  ):
    return
  map_recv = it.callee.receiver
  recv_t = checker.node_types.get(map_recv)
  while isinstance(recv_t, RefType):
    recv_t = recv_t.inner_type
  if not isinstance(recv_t, MapType):
    return
  if _body_may_mutate_map(node.block, map_recv):
    return
  var_name = node.val_var
  if it.callee.member == "keys":
    checker.warning(
      "Iterating over '.keys()' allocates a temporary key array.",
      node=it,
      code=str(WarningCode.W_MAP_KEYS_VALUES_ALLOC),
      hint=f"Use 'for {var_name}, _ in <map>' to iterate without allocating.",
    )
  else:
    checker.warning(
      "Iterating over '.values()' allocates a temporary value array.",
      node=it,
      code=str(WarningCode.W_MAP_KEYS_VALUES_ALLOC),
      hint=f"Use 'for _, {var_name} in <map>' to iterate without allocating.",
    )


def _extract_array_method_receiver(
  checker: TypeCheckerProtocol, expr: ASTNode | None, method_name: str
) -> ASTNode | None:
  """Returns `<arr>` if *expr* is `<arr>.<method_name>()` on an Array."""
  if not (
    isinstance(expr, CallNode)
    and isinstance(expr.callee, MemberAccessNode)
    and expr.callee.member == method_name
    and not expr.callee.is_optional
    and not expr.arguments
  ):
    return None
  recv = expr.callee.receiver
  recv_t = checker.node_types.get(recv)
  while isinstance(recv_t, RefType):
    recv_t = recv_t.inner_type
  if not isinstance(recv_t, ArrayType):
    return None
  return recv


def _extract_testing_size_check(
  checker: TypeCheckerProtocol, stmt: ASTNode
) -> tuple[CallNode, str, bool, ASTNode] | None:
  """Extracts `(call, member, is_fatal, array_expr)` for testing size checks."""
  if not isinstance(stmt, ExprStmtNode) or not isinstance(stmt.expr, CallNode):
    return None
  call = stmt.expr
  if not isinstance(call.callee, MemberAccessNode):
    return None
  callee_t = checker.node_types.get(call.callee)
  if not (isinstance(callee_t, FunctionType) and callee_t.is_testing_assertion):
    return None

  member = call.callee.member
  is_fatal = member.startswith("assert_")

  if member in ("expect_eq", "assert_eq"):
    value_args = [a.expr for a in call.arguments if a.name != "msg"]
    for expr in value_args[:2]:
      arr = _extract_array_method_receiver(checker, expr, "size")
      if arr is not None:
        return (call, member, is_fatal, arr)
    return None

  if member in ("expect_true", "assert_true"):
    cond = next(
      (a.expr for a in call.arguments if a.name == "cond"),
      call.arguments[0].expr
      if call.arguments and call.arguments[0].name is None
      else None,
    )
    if isinstance(cond, BinaryOpNode):
      if cond.op in (">", ">=", "=="):
        arr = _extract_array_method_receiver(checker, cond.left, "size")
        if arr is not None:
          return (call, member, is_fatal, arr)
      if cond.op in ("<", "<=", "=="):
        arr = _extract_array_method_receiver(checker, cond.right, "size")
        if arr is not None:
          return (call, member, is_fatal, arr)
    elif isinstance(cond, UnaryOpNode) and cond.op == "!":
      arr = _extract_array_method_receiver(checker, cond.expr, "empty")
      if arr is not None:
        return (call, member, is_fatal, arr)
    return None

  if member in ("expect_false", "assert_false"):
    cond = next(
      (a.expr for a in call.arguments if a.name == "cond"),
      call.arguments[0].expr
      if call.arguments and call.arguments[0].name is None
      else None,
    )
    arr = _extract_array_method_receiver(checker, cond, "empty")
    if arr is not None:
      return (call, member, is_fatal, arr)

  return None


def _subtree_contains_expr(node: Any, target: ASTNode) -> bool:
  """Returns True if *node* contains a subexpression equal to *target*."""
  if node is None:
    return False
  if isinstance(node, list):
    return any(_subtree_contains_expr(item, target) for item in node)
  if isinstance(node, ASTNode):
    if _exprs_equal(node, target):
      return True
    for attr_name, value in node.iter_fields():
      if attr_name.startswith("_"):
        continue
      if isinstance(value, (ASTNode, list)) and _subtree_contains_expr(
        value, target
      ):
        return True
  return False


def _stmt_indexes_array(node: Any, arr_expr: ASTNode) -> bool:
  """Returns True if *node* indexes *arr_expr* without a nested length guard."""
  if node is None:
    return False
  if isinstance(node, list):
    return any(_stmt_indexes_array(item, arr_expr) for item in node)
  if isinstance(node, (FuncDeclNode, LambdaNode)):
    return False
  # Skip branches explicitly guarded by a condition referencing `arr_expr`
  # (e.g. `if arr.size() > 0 { ... arr[0] ... }`).
  if isinstance(node, IfNode) and _subtree_contains_expr(
    node.condition, arr_expr
  ):
    return _stmt_indexes_array(node.condition, arr_expr)
  if isinstance(node, IndexExprNode) and _exprs_equal(node.array, arr_expr):
    return True
  if isinstance(node, ASTNode):
    for attr_name, value in node.iter_fields():
      if attr_name.startswith("_"):
        continue
      if isinstance(value, (ASTNode, list)) and _stmt_indexes_array(
        value, arr_expr
      ):
        return True
  return False


def check_block_test_size_before_index(
  checker: TypeCheckerProtocol, stmts: Sequence[ASTNode]
) -> None:
  """Warns when a non-fatal `expect_*` checks array length before indexing."""
  for idx, stmt in enumerate(stmts):
    size_check = _extract_testing_size_check(checker, stmt)
    if size_check is None:
      continue
    call_node, member, is_fatal, arr_expr = size_check
    if is_fatal:
      continue

    for later in stmts[idx + 1 :]:
      if isinstance(later, AssignmentNode) and any(
        _exprs_equal(tgt, arr_expr) for tgt in later.targets
      ):
        break
      later_check = _extract_testing_size_check(checker, later)
      if (
        later_check is not None
        and later_check[2]
        and _exprs_equal(later_check[3], arr_expr)
      ):
        break
      if _stmt_indexes_array(later, arr_expr):
        fatal_member = "assert_" + member[len("expect_") :]
        recv_prefix = (
          f"{call_node.callee.receiver.name}."
          if isinstance(call_node.callee, MemberAccessNode)
          and isinstance(call_node.callee.receiver, IdentifierNode)
          else ""
        )
        checker.warning(
          f"Non-fatal '{member}' checks array length before indexing; "
          "subsequent indexing may panic out of bounds if the check fails.",
          node=call_node,
          code=str(WarningCode.W_NONFATAL_TEST_PRECONDITION),
          hint=(
            f"Use '{recv_prefix}{fatal_member}(...)' for length "
            "preconditions before indexing."
          ),
        )
        break
