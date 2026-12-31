"""Lambda stack-borrow and field-path capture mode scanners.

Extracted from `sapphire/semantics/effect_scanner.py`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from dataclasses import fields as dataclass_fields
from typing import TYPE_CHECKING, Any

from sapphire.parser.ast import (
  AssignmentNode,
  ASTNode,
  BlockNode,
  CallNode,
  ForNode,
  GuardStmtNode,
  IdentifierNode,
  IfNode,
  IndexExprNode,
  LambdaNode,
  LiteralNode,
  MemberAccessNode,
  MoveNode,
  TraitMemberNode,
  VarDeclNode,
)
from sapphire.semantics.arena_checker import ArenaChecker
from sapphire.semantics.borrow_checker import BorrowChecker
from sapphire.semantics.symbol_table import (
  ArrayType,
  CoroutineType,
  FunctionType,
  MapType,
  OptionalType,
  RefType,
  StructType,
  TraitType,
  VariableSymbol,
)

if TYPE_CHECKING:
  from sapphire.semantics.type_checker import TypeChecker as _TypeCheckerBase
else:
  _TypeCheckerBase = object

_COLLECTION_MUTATORS: frozenset[str] = frozenset(
  {
    "push",
    "pop",
    "insert",
    "get_or_insert",
    "remove",
    "clear",
    "swap",
    "reverse",
    "sort",
  }
)


@dataclass(slots=True)
class _LambdaCaptureState:
  """Mutable accumulator used while scanning a lambda's outer captures."""

  local_names: set[str]
  root_scope: Any
  mutated: set[str] = field(default_factory=set)
  read: set[str] = field(default_factory=set)
  value_reads: set[str] = field(default_factory=set)
  mutated_paths: set[tuple[str, tuple[str, ...]]] = field(default_factory=set)
  read_paths: set[tuple[str, tuple[str, ...]]] = field(default_factory=set)


class LambdaCaptureScannerMixin(_TypeCheckerBase):
  """Scans lambda bodies for stack borrows and field-path captures."""

  def _record_stack_borrow_ident(
    self, name: str, local_names: set[str], borrows: set[str]
  ) -> None:
    """Records *name* as a stack borrow if it binds an outer local/var."""
    if name in local_names:
      return
    sym = self.symbol_table.lookup(name)
    # Stack-allocated locals and mutable bindings cannot escape via closures
    # without risking dangling pointers or torn writes.
    if not (
      isinstance(sym, VariableSymbol)
      and sym.scope_defined is not None
      and sym.scope_defined.parent is not None
    ):
      return
    is_copyable = sym.symbol_type.is_implicitly_copyable_type(self.symbol_table)
    is_plain_stack = (
      not is_copyable
      and not sym.arena_dep_records
      and not sym.symbol_type.is_shared_ref_lvalue_type()
    )
    if sym.is_mutable or is_plain_stack or sym.stack_borrow_symbols:
      borrows.add(sym.name)
      borrows.update(sym.stack_borrow_symbols)

  def _walk_stack_borrow_node(
    self, node: Any, local_names: set[str], borrows: set[str]
  ) -> None:
    """Recursively collects outer stack-borrowed variable names."""
    if node is None:
      return
    if isinstance(node, list):
      for item in node:
        self._walk_stack_borrow_node(item, local_names, borrows)
      return
    if isinstance(node, (BlockNode, IfNode, GuardStmtNode, ForNode)):
      self._walk_stack_borrow_scoped(node, local_names, borrows)
      return
    if isinstance(node, VarDeclNode):
      for e in node.exprs:
        self._walk_stack_borrow_node(e, local_names, borrows)
      local_names.update(node.names)
      return
    if isinstance(node, LambdaNode):
      for cap in node.captures:
        self._record_stack_borrow_ident(cap.name, local_names, borrows)
      saved = set(local_names)
      local_names.update(p.name for p in node.parameters)
      local_names.update(c.name for c in node.captures)
      self._walk_stack_borrow_node(node.body, local_names, borrows)
      local_names.clear()
      local_names.update(saved)
      return
    if isinstance(node, (IdentifierNode, MoveNode)):
      self._record_stack_borrow_ident(node.name, local_names, borrows)
      return
    if isinstance(node, ASTNode):
      for f in dataclass_fields(node):
        v = getattr(node, f.name)
        if isinstance(v, (ASTNode, list)):
          self._walk_stack_borrow_node(v, local_names, borrows)

  def _walk_stack_borrow_scoped(
    self, node: ASTNode, local_names: set[str], borrows: set[str]
  ) -> None:
    """Walks scope-introducing statements while tracking lambda-local bindings.
    """
    if isinstance(node, BlockNode):
      saved = set(local_names)
      self._walk_stack_borrow_node(node.statements, local_names, borrows)
      local_names.clear()
      local_names.update(saved)
      return
    if isinstance(node, IfNode):
      saved = set(local_names)
      for b in node.bindings:
        self._walk_stack_borrow_node(b.expr, local_names, borrows)
        local_names.update(b.let_names or [b.let_name])
      self._walk_stack_borrow_node(node.condition, local_names, borrows)
      self._walk_stack_borrow_node(node.then_block, local_names, borrows)
      local_names.clear()
      local_names.update(saved)
      self._walk_stack_borrow_node(node.else_block, local_names, borrows)
      return
    if isinstance(node, GuardStmtNode):
      saved_for_else = set(local_names)
      for clause in node.clauses:
        if clause.binding is not None:
          self._walk_stack_borrow_node(
            clause.binding.expr, local_names, borrows
          )
          local_names.update(
            clause.binding.let_names or [clause.binding.let_name]
          )
        if clause.condition is not None:
          self._walk_stack_borrow_node(clause.condition, local_names, borrows)
      after_guard = set(local_names)
      local_names.clear()
      local_names.update(saved_for_else)
      self._walk_stack_borrow_node(node.else_block, local_names, borrows)
      local_names.clear()
      local_names.update(after_guard)
      return
    if isinstance(node, ForNode):
      self._walk_stack_borrow_node(node.iterable, local_names, borrows)
      saved = set(local_names)
      if node.key_var:
        local_names.add(node.key_var)
      if node.val_var:
        local_names.add(node.val_var)
      self._walk_stack_borrow_node(node.block, local_names, borrows)
      local_names.clear()
      local_names.update(saved)

  def _scan_lambda_stack_borrows(self, lambda_node: LambdaNode) -> set[str]:
    """Finds enclosing local stack non-copyable or var bindings in lambda."""
    local_names: set[str] = {p.name for p in lambda_node.parameters} | {
      c.name for c in lambda_node.captures
    }
    borrows: set[str] = set()
    self._walk_stack_borrow_node(lambda_node.body, local_names, borrows)
    return borrows

  def _classify_lambda_method_call(
    self, call_node: CallNode
  ) -> tuple[bool, set[str] | None]:
    """Returns `(is_mutating, struct_self_fields)` for a method call inside a
    lambda.
    """
    assert isinstance(call_node.callee, MemberAccessNode)
    recv = call_node.callee.receiver
    recv_type = self.node_types.get(recv)
    member = call_node.callee.member
    if (
      isinstance(recv_type, OptionalType)
      and not call_node.callee.is_optional
      and member == "extract"
    ):
      return (True, None)
    if isinstance(recv_type, OptionalType):
      recv_type = recv_type.base_type
    if isinstance(recv_type, RefType):
      recv_type = recv_type.inner_type
    is_mut = False
    method_fields: set[str] | None = None
    if isinstance(recv_type, StructType):
      m = recv_type.get_method(member, self.symbol_table)
      is_mut = bool(m and m.modifier == "var")
      method_fields = self._method_self_field_accesses.get(
        (recv_type.defining_module, recv_type.name, member)
      )
    elif isinstance(recv_type, TraitType):
      fn = recv_type.methods.get(member)
      is_mut = bool(
        fn
        and isinstance(fn.ast_decl, TraitMemberNode)
        and fn.ast_decl.modifier == "var"
      )
    elif isinstance(recv_type, (ArrayType, MapType)):
      if member in _COLLECTION_MUTATORS:
        is_mut = True
      elif member in ("map", "filter"):
        for a_idx, a in enumerate(call_node.arguments):
          # Treat any non-`false` literal (e.g. `true` or dynamic bool) as
          # potentially mutating in place.
          if (a.name == "in_place" or (a.name is None and a_idx == 1)) and not (
            isinstance(a.expr, LiteralNode)
            and a.expr.lit_type == "bool"
            and a.expr.value is False
          ):
            is_mut = True
            break
    elif isinstance(recv_type, CoroutineType) and member in ("step", "reset"):
      is_mut = True
    return (is_mut, method_fields)

  @staticmethod
  def _merge_symbol_closure_captures(
    sym: VariableSymbol, state: _LambdaCaptureState
  ) -> None:
    """Propagates transitive captures from a referenced closure variable."""
    state.mutated.update(sym.closure_mutated_captures)
    state.read.update(sym.closure_read_captures)
    state.mutated_paths.update(sym.closure_mutated_paths)
    state.read_paths.update(sym.closure_read_paths)
    covered_mut = {r for r, _ in sym.closure_mutated_paths}
    for r in sym.closure_mutated_captures - covered_mut:
      state.mutated_paths.add((r, ()))
    covered_read = {r for r, _ in sym.closure_read_paths}
    for r in sym.closure_read_captures - covered_read:
      state.read_paths.add((r, ()))

  def _walk_capture_lvalue_indices(
    self, expr: ASTNode, state: _LambdaCaptureState
  ) -> None:
    """Walks dynamic index subexpressions inside a captured lvalue chain."""
    cur: Any = expr
    while cur is not None:
      if isinstance(cur, IndexExprNode):
        self._walk_lambda_capture_node(cur.index, state)
        cur = cur.array
      elif isinstance(cur, MemberAccessNode):
        cur = cur.receiver
      else:
        break

  def _record_lambda_mutated(
    self,
    expr: ASTNode,
    state: _LambdaCaptureState,
    extra_fields: set[str] | None = None,
  ) -> bool:
    """Records a mutated outer lvalue (or `.get()` target) into *state*."""
    from sapphire.semantics.borrow_checker import BorrowChecker

    target_expr = expr
    if (
      isinstance(expr, CallNode)
      and isinstance(expr.callee, MemberAccessNode)
      and expr.callee.member == "get"
      and len(expr.arguments) == 1
    ):
      target_expr = expr.callee.receiver
    lval = BorrowChecker.get_lvalue_path(self.symbol_table, target_expr)
    if lval is not None:
      root, path = lval
      if root.split(".", 1)[0] in state.local_names:
        return False
      sym = BorrowChecker.lookup_lvalue_root_symbol(self.symbol_table, root)
      if isinstance(sym, VariableSymbol):
        state.mutated.add(root)
        if extra_fields:
          for field_name in extra_fields:
            state.mutated_paths.add((root, (*path, field_name)))
        else:
          state.mutated_paths.add((root, tuple(path)))
        return target_expr is expr
    root_id = ArenaChecker.get_root_identifier(expr)
    if root_id and root_id.name not in state.local_names:
      sym = self.symbol_table.lookup(root_id.name)
      if isinstance(sym, VariableSymbol):
        state.mutated.add(sym.name)
        state.mutated_paths.add((sym.name, ()))
    return False

  def _record_lambda_read_lvalue(
    self,
    expr: ASTNode,
    state: _LambdaCaptureState,
    extra_fields: set[str] | None = None,
  ) -> bool:
    """Records a read outer lvalue projection into *state*."""
    from sapphire.semantics.borrow_checker import BorrowChecker

    lval = BorrowChecker.get_lvalue_path(self.symbol_table, expr)
    if lval is None:
      return False
    root, path = lval
    if root.split(".", 1)[0] in state.local_names:
      return False
    sym = BorrowChecker.lookup_lvalue_root_symbol(self.symbol_table, root)
    if not isinstance(sym, VariableSymbol):
      return False
    if BorrowChecker.is_reference_type(sym.symbol_type):
      state.read.add(root)
      if extra_fields:
        for field_name in extra_fields:
          state.read_paths.add((root, (*path, field_name)))
      else:
        state.read_paths.add((root, tuple(path)))
    elif state.root_scope.symbols.get(sym.name) is not sym:
      state.value_reads.add(root)
    self._merge_symbol_closure_captures(sym, state)
    self._walk_capture_lvalue_indices(expr, state)
    return True

  def _walk_lambda_mut_or_full(
    self, expr: ASTNode, state: _LambdaCaptureState
  ) -> None:
    if self._record_lambda_mutated(expr, state):
      self._walk_capture_lvalue_indices(expr, state)
    else:
      self._walk_lambda_capture_node(expr, state)

  def _walk_lambda_capture_call(
    self, node: CallNode, state: _LambdaCaptureState
  ) -> None:
    """Walks a lambda call, tracking method field subsets and var args."""
    if isinstance(node.callee, MemberAccessNode):
      recv = node.callee.receiver
      is_mut, method_fields = self._classify_lambda_method_call(node)
      extra = method_fields or None
      if is_mut:
        if self._record_lambda_mutated(recv, state, extra_fields=extra):
          self._walk_capture_lvalue_indices(recv, state)
        else:
          self._walk_lambda_capture_node(recv, state)
      elif not (
        extra
        and self._record_lambda_read_lvalue(recv, state, extra_fields=extra)
      ):
        self._walk_lambda_capture_node(recv, state)
    else:
      self._walk_lambda_capture_node(node.callee, state)
    callee_type = self.node_types.get(node.callee)
    mut_arg_indices: set[int] = set()
    if isinstance(callee_type, FunctionType):
      param_muts = callee_type.param_mutabilities or []
      param_names = callee_type.param_names or []
      if callee_type.has_self and isinstance(node.callee, MemberAccessNode):
        param_muts = param_muts[1:]
        param_names = param_names[1:] if param_names else []
      for idx, arg in enumerate(node.arguments):
        p_idx = idx
        if arg.name and param_names and arg.name in param_names:
          p_idx = param_names.index(arg.name)
        if p_idx < len(param_muts) and param_muts[p_idx]:
          mut_arg_indices.add(idx)
    for idx, arg in enumerate(node.arguments):
      if idx in mut_arg_indices:
        self._walk_lambda_mut_or_full(arg.expr, state)
      else:
        self._walk_lambda_capture_node(arg.expr, state)

  def _walk_lambda_capture_scoped(
    self, node: ASTNode, state: _LambdaCaptureState
  ) -> bool:
    """Handles scope-introducing statements for `_walk_lambda_capture_node`."""
    local_names = state.local_names
    if isinstance(node, BlockNode):
      saved = set(local_names)
      self._walk_lambda_capture_node(node.statements, state)
      local_names.clear()
      local_names.update(saved)
      return True
    if isinstance(node, IfNode):
      saved = set(local_names)
      for b in node.bindings:
        if b.is_mutable:
          self._walk_lambda_mut_or_full(b.expr, state)
        else:
          self._walk_lambda_capture_node(b.expr, state)
        for n in b.let_names or [b.let_name]:
          local_names.add(n)
      self._walk_lambda_capture_node(node.condition, state)
      self._walk_lambda_capture_node(node.then_block, state)
      local_names.clear()
      local_names.update(saved)
      self._walk_lambda_capture_node(node.else_block, state)
      return True
    if isinstance(node, GuardStmtNode):
      # Guard bindings are visible after the guard, not inside `else_block`.
      saved_for_else = set(local_names)
      for clause in node.clauses:
        if clause.binding is not None:
          if clause.binding.is_mutable:
            self._walk_lambda_mut_or_full(clause.binding.expr, state)
          else:
            self._walk_lambda_capture_node(clause.binding.expr, state)
          for n in clause.binding.let_names or [clause.binding.let_name]:
            local_names.add(n)
        if clause.condition is not None:
          self._walk_lambda_capture_node(clause.condition, state)
      after_guard = set(local_names)
      local_names.clear()
      local_names.update(saved_for_else)
      self._walk_lambda_capture_node(node.else_block, state)
      local_names.clear()
      local_names.update(after_guard)
      return True
    if isinstance(node, ForNode):
      if node.is_mutable:
        self._walk_lambda_mut_or_full(node.iterable, state)
      else:
        self._walk_lambda_capture_node(node.iterable, state)
      saved = set(local_names)
      if node.key_var:
        local_names.add(node.key_var)
      if node.val_var:
        local_names.add(node.val_var)
      self._walk_lambda_capture_node(node.block, state)
      local_names.clear()
      local_names.update(saved)
      return True
    return False

  def _record_lambda_ident_read(
    self, name: str, state: _LambdaCaptureState
  ) -> None:
    """Records a bare outer identifier read and any transitive captures."""
    if name in state.local_names:
      return
    sym = self.symbol_table.lookup(name)
    if not isinstance(sym, VariableSymbol):
      return
    if BorrowChecker.is_reference_type(sym.symbol_type):
      state.read.add(sym.name)
      state.read_paths.add((sym.name, ()))
    elif state.root_scope.symbols.get(sym.name) is not sym:
      state.value_reads.add(sym.name)
    self._merge_symbol_closure_captures(sym, state)

  def _walk_lambda_capture_node(
    self, node: Any, state: _LambdaCaptureState
  ) -> None:
    """Recursively walks *node* to collect outer read/mutated capture paths."""
    if node is None:
      return
    if isinstance(node, list):
      for item in node:
        self._walk_lambda_capture_node(item, state)
      return
    if isinstance(node, ASTNode) and self._walk_lambda_capture_scoped(
      node, state
    ):
      return
    if isinstance(node, VarDeclNode):
      for e in node.exprs:
        if node.is_mutable:
          self._walk_lambda_mut_or_full(e, state)
        else:
          self._walk_lambda_capture_node(e, state)
      state.local_names.update(node.names)
      return
    if isinstance(node, AssignmentNode):
      for target in node.targets:
        self._walk_lambda_mut_or_full(target, state)
      for e in node.exprs:
        self._walk_lambda_capture_node(e, state)
      return
    if isinstance(node, CallNode):
      self._walk_lambda_capture_call(node, state)
      return
    if isinstance(node, LambdaNode):
      for cap in node.captures:
        self._record_lambda_ident_read(cap.name, state)
      saved = set(state.local_names)
      state.local_names.update(p.name for p in node.parameters)
      state.local_names.update(c.name for c in node.captures)
      self._walk_lambda_capture_node(node.body, state)
      state.local_names.clear()
      state.local_names.update(saved)
      return
    if isinstance(node, (MemberAccessNode, IndexExprNode)) and (
      self._record_lambda_read_lvalue(node, state)
    ):
      return
    if isinstance(node, (IdentifierNode, MoveNode)):
      self._record_lambda_ident_read(node.name, state)
      return
    if isinstance(node, ASTNode):
      for f in dataclass_fields(node):
        v = getattr(node, f.name)
        if isinstance(v, (ASTNode, list)):
          self._walk_lambda_capture_node(v, state)

  def _scan_lambda_capture_modes(
    self, lambda_node: LambdaNode
  ) -> tuple[
    set[str],
    set[str],
    set[str],
    set[tuple[str, tuple[str, ...]]],
    set[tuple[str, tuple[str, ...]]],
  ]:
    """Returns `(mutated, read, value_reads, mutated_paths, read_paths)` for
    outer variables in *lambda_node*.

    `read` tracks reference-type outer variables (for borrow/arena checks),
    while `read_paths` and `mutated_paths` preserve field/index projections for
    call-site exclusivity. `value_reads` tracks non-global value-type outer
    variables so codegen hoisting passes know whether the lambda depends on any
    enclosing local lexical scope.
    """
    root_scope = self.symbol_table.current_scope
    while root_scope.parent is not None:
      root_scope = root_scope.parent
    state = _LambdaCaptureState(
      local_names=(
        {p.name for p in lambda_node.parameters}
        | {c.name for c in lambda_node.captures}
      ),
      root_scope=root_scope,
    )
    self._walk_lambda_capture_node(lambda_node.body, state)
    state.read -= state.mutated
    state.read_paths -= state.mutated_paths
    state.value_reads -= state.mutated | state.read
    return (
      state.mutated,
      state.read,
      state.value_reads,
      state.mutated_paths,
      state.read_paths,
    )

  @staticmethod
  def _lambda_body_uses_names(lambda_node: LambdaNode) -> set[str]:
    """Collects free identifier names referenced inside *lambda_node.body*."""
    from typing import override

    from sapphire.parser.ast_walker import ScopedASTWalker

    used: set[str] = set()

    class _FreeNameWalker(ScopedASTWalker[set[str]]):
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
        _ = node
        state.add(name)

      @override
      def visit_node(self, node: ASTNode, state: set[str]) -> None:
        if isinstance(node, (IdentifierNode, MoveNode)):
          if node.name not in state:
            used.add(node.name)
          return
        if hasattr(node, "mode") and hasattr(node, "name"):
          cap_name = getattr(node, "name", None)
          if isinstance(cap_name, str) and cap_name not in state:
            used.add(cap_name)
          return
        self.walk_children(node, state)

    walker = _FreeNameWalker()
    walker.walk(lambda_node.body, {p.name for p in lambda_node.parameters})
    return used
