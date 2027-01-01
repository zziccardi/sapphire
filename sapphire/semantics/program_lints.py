"""Post-typecheck performance, idiom, and mutability lint pass for Sapphire.

Runs after Pass 4 completes with zero errors (and outside monomorphization) so
all types and call resolutions are available in `SemanticContext`. Delegates
unconditional-recursion and duplicate-`@export` checks to `recursion_lints.py`
and walks declarations to detect:

- ``W_PREFER_IN_PLACE``: ``arr = arr.sort/reverse/filter/map(...)`` on a
  dynamic array where ``in_place = true`` avoids an allocation.
- ``W_STRING_CONCAT_IN_LOOP``: ``s += ...`` or ``s = s + ...`` on an outer
  ``String`` inside a loop.
- ``W_REDUNDANT_COPY``: ``copy <expr>`` on an already implicitly-copyable type,
  or ``copy (opt ?? fresh_rvalue)`` copying a freshly constructed fallback.
- ``W_REDUNDANT_MOVE``: ``move <expr>`` on an implicitly-copyable type or on an
  owned Tier 2 local at an implicit-move sink.
- ``W_PREFER_OPTIONAL_CHAIN``: single-statement ``if let x ?= opt { x.m(); }``
  expressible with ``?.``.
- ``W_UNNECESSARY_VAR``: ``var`` locals, parameters, or unwrap/loop bindings
  that are never mutated.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from sapphire.common.error_codes import WarningCode
from sapphire.parser.ast import (
  ArrayLiteralNode,
  AssignmentNode,
  ASTNode,
  BinaryOpNode,
  BlockNode,
  CallNode,
  CastExprNode,
  CloneNode,
  CopyNode,
  ExprStmtNode,
  ForNode,
  FuncDeclNode,
  GuardStmtNode,
  HeaderBindingNode,
  IdentifierNode,
  IfNode,
  ImplBlockNode,
  IndexExprNode,
  InterpolatedStringNode,
  LambdaNode,
  MapLiteralNode,
  MatchExprNode,
  MemberAccessNode,
  MoveNode,
  ProgramNode,
  ReturnNode,
  StructInitializerNode,
  TernaryExprNode,
  TraitMemberNode,
  UnaryOpNode,
  VarDeclNode,
  WhileNode,
  YieldNode,
)
from sapphire.semantics.lints import (
  _exprs_equal,
)
from sapphire.semantics.lints import (
  node_for_span as _node_for_span,
)
from sapphire.semantics.recursion_lints import (
  check_duplicate_export_aliases,
  check_func_unconditional_recursion,
  find_ancestor_with_method,
)
from sapphire.semantics.symbol_table import (
  ArrayType,
  ErrorType,
  GenericTypeParameter,
  InferredType,
  NoneType,
  OptionalType,
  PrimitiveType,
  RefType,
  SharedRefType,
  StringType,
  StructType,
  TraitType,
  Type,
)

_IN_PLACE_ARRAY_METHODS = frozenset({"sort", "reverse", "filter", "map"})
_COROUTINE_MUTATING_METHODS = frozenset({"step", "reset"})
_CONTAINER_ELEMENT_BORROW_METHODS = frozenset({"get", "first", "last"})


def _is_fresh_owned_rvalue(checker: Any, expr: ASTNode) -> bool:
  """Returns True when *expr* constructs a fresh owned value (not a borrow)."""
  if isinstance(
    expr, (StructInitializerNode, ArrayLiteralNode, MapLiteralNode)
  ):
    return True
  if isinstance(expr, CallNode):
    from sapphire.semantics.collection_checker import CollectionChecker

    return not CollectionChecker.is_borrowed_collection_view(checker, expr)
  return False


def _collection_sink_arg_slots(checker: Any, call: CallNode) -> set[int]:
  """Returns parameter slot indices that implicitly move owned Tier 2 locals."""
  if not isinstance(call.callee, MemberAccessNode):
    return set()
  m_res = checker.context.get_member(call.callee)
  if m_res is None:
    return set()
  if m_res.is_array_method:
    if m_res.array_method == "push":
      return {0}
    if m_res.array_method in ("insert", "set"):
      return {1}
  if m_res.is_map_method and m_res.map_method in (
    "insert",
    "set",
    "get_or_insert",
  ):
    return {0, 1}
  return set()


def _is_extract_call(expr: ASTNode) -> bool:
  """Returns True for `opt.extract()` consuming optional extraction calls."""
  return (
    isinstance(expr, CallNode)
    and isinstance(expr.callee, MemberAccessNode)
    and expr.callee.member == "extract"
    and not expr.callee.is_optional
    and not expr.arguments
  )


def _root_ident_name(expr: ASTNode | None) -> str | None:
  """Returns the root identifier name of an lvalue or projection chain."""
  cur = expr
  while cur is not None:
    if isinstance(cur, IdentifierNode):
      return cur.name
    if isinstance(cur, MemberAccessNode):
      cur = cur.receiver
    elif isinstance(cur, IndexExprNode):
      cur = cur.array
    else:
      return None
  return None


def _borrow_source_root(expr: ASTNode | None) -> str | None:
  """Returns root identifier if *expr* borrows a container or lvalue."""
  if isinstance(expr, CallNode) and isinstance(expr.callee, MemberAccessNode):
    if expr.callee.member in _CONTAINER_ELEMENT_BORROW_METHODS:
      return _root_ident_name(expr.callee.receiver)
    return None
  return _root_ident_name(expr)


def _subtree_references_ident(node: Any, name: str) -> bool:
  """Returns True if *node* contains an `IdentifierNode` named *name*."""
  if node is None:
    return False
  if isinstance(node, list):
    return any(_subtree_references_ident(item, name) for item in node)
  if isinstance(node, IdentifierNode):
    return node.name == name
  if isinstance(node, MemberAccessNode):
    return _subtree_references_ident(node.receiver, name)
  if isinstance(node, ASTNode):
    for attr_name, value in node.iter_fields():
      if attr_name.startswith("_"):
        continue
      if isinstance(value, (ASTNode, list)) and _subtree_references_ident(
        value, name
      ):
        return True
  return False


def _is_void_or_none_type(typ: Type | None) -> bool:
  """Returns True when *typ* represents `void` or `none`."""
  if typ is None or isinstance(typ, NoneType):
    return True
  return isinstance(typ, PrimitiveType) and typ.name in ("void", "none")


def _is_mutating_method_call(checker: Any, call: CallNode) -> bool:
  """Returns True if *call* invokes a mutating method on its receiver."""
  if not isinstance(call.callee, MemberAccessNode):
    return False
  m_res = checker.context.get_member(call.callee)
  if m_res is not None:
    # `.extract()` overwrites the optional receiver slot with `none` in place.
    if m_res.is_optional_extract:
      return True
    # Delegate array/map mutability to the type checker so positional and
    # dynamic `in_place` arguments stay in sync with mutability enforcement.
    if m_res.is_array_method or m_res.is_map_method:
      return bool(checker._is_mutating_collection_call(call, m_res))
    if m_res.is_coroutine_method:
      return m_res.coroutine_method in _COROUTINE_MUTATING_METHODS

  member = call.callee.member
  recv_t = checker.node_types.get(call.callee.receiver)
  while isinstance(recv_t, (OptionalType, RefType, SharedRefType)):
    recv_t = (
      recv_t.base_type
      if isinstance(recv_t, OptionalType)
      else recv_t.inner_type
    )
  if recv_t is None or isinstance(
    recv_t, (ErrorType, GenericTypeParameter, InferredType)
  ):
    return True
  if isinstance(recv_t, StructType):
    method = recv_t.get_method(member, checker.symbol_table)
    return method is not None and method.modifier == "var"
  if isinstance(recv_t, TraitType):
    t_method = recv_t.methods.get(member)
    return (
      t_method is not None
      and isinstance(t_method.ast_decl, TraitMemberNode)
      and t_method.ast_decl.modifier == "var"
    )
  return False


@dataclass(slots=True)
class _TrackedVar:
  """Tracks usage, mutation, and ownership metadata of a lexical binding."""

  name: str
  node: ASTNode
  kind: str  # "local" | "param" | "for" | "unwrap" | "module"
  is_mutable: bool
  loop_depth: int
  fn_depth: int = 0
  is_owned_local: bool = False
  used: bool = False
  mutated: bool = False
  # Shared group id for multi-binding `var a, b = ...;` so we only warn if
  # none of the bindings sharing the same `var` keyword are mutated.
  decl_group: int | None = None


class _ProgramLintWalker:
  """Walks AST declarations to emit performance, idiom, and `var` lints."""

  def __init__(self, checker: Any, program: ProgramNode) -> None:
    self.checker = checker
    self.program = program
    self.scopes: list[dict[str, _TrackedVar | None]] = []
    self.tracked: list[_TrackedVar] = []
    self._group_counter = 0
    self._fn_depth = 0
    self._loop_depth = 0
    self._loop_id = 0
    self._in_guard_else = False
    self._in_generic = False
    # Deduplicate loop string-concat warnings to one per (loop_id, var_name).
    self._warned_loop_concats: set[tuple[int, str]] = set()

  def analyze(self) -> None:
    """Runs all post-typecheck lint checks on *self.program*."""
    check_duplicate_export_aliases(self.checker, self.program)

    module_scope: dict[str, _TrackedVar | None] = {}
    self.scopes.append(module_scope)
    self._register_module_vars(module_scope)

    for decl in self.program.declarations:
      if getattr(decl, "is_monomorphized", False):
        continue
      if isinstance(decl, FuncDeclNode):
        check_func_unconditional_recursion(self.checker, decl)
        self._walk_func(
          decl, check_var_params=self._should_check_func_params(decl)
        )
      elif isinstance(decl, ImplBlockNode):
        self._walk_impl(decl)
      elif isinstance(decl, VarDeclNode):
        for expr in decl.exprs:
          self._walk_expr(expr)

    self.scopes.pop()
    self._emit_unnecessary_var_warnings()

  def _register_module_vars(
    self, module_scope: dict[str, _TrackedVar | None]
  ) -> None:
    for decl in self.program.declarations:
      if not isinstance(decl, VarDeclNode):
        continue
      skip_mut_check = any(
        a.name in ("extern", "on_reload") for a in decl.annotations
      )
      group_id = self._next_group() if len(decl.names) > 1 else None
      for idx, name in enumerate(decl.names):
        if name.startswith("_"):
          module_scope[name] = None
          continue
        span = (
          decl.binding_spans[idx].span
          if idx < len(decl.binding_spans)
          else None
        )
        binding = _TrackedVar(
          name=name,
          node=_node_for_span(span, decl),
          kind="module",
          is_mutable=decl.is_mutable and not skip_mut_check,
          loop_depth=0,
          decl_group=group_id,
        )
        module_scope[name] = binding
        if binding.is_mutable:
          self.tracked.append(binding)

  def _next_group(self) -> int:
    self._group_counter += 1
    return self._group_counter

  def _lookup(self, name: str) -> _TrackedVar | None:
    for scope in reversed(self.scopes):
      if name in scope:
        return scope[name]
    return None

  def _mark_used(self, name: str | None) -> None:
    if name is None:
      return
    binding = self._lookup(name)
    if binding is not None:
      binding.used = True

  def _mark_mutated(self, name: str | None) -> None:
    if name is None:
      return
    binding = self._lookup(name)
    if binding is not None:
      binding.mutated = True

  def _should_check_func_params(self, func_decl: FuncDeclNode) -> bool:
    if func_decl.body is None:
      return False
    if any(
      a.name in ("extern", "export", "test", "on_reload")
      for a in func_decl.annotations
    ):
      return False
    return not (self._in_generic or bool(func_decl.type_params))

  def _walk_impl(self, impl: ImplBlockNode) -> None:
    prev_generic = self._in_generic
    if impl.type_params:
      self._in_generic = True
    try:
      for member in impl.members:
        fn = member.func_decl
        check_func_unconditional_recursion(
          self.checker,
          fn,
          struct_name=impl.struct_name,
          is_static=(member.modifier == "static"),
        )
        # Skip var-parameter lints on trait impls and ancestor overrides since
        # their parameter mutability is fixed by the trait or parent contract.
        is_override = (
          impl.trait_name is not None
          or find_ancestor_with_method(self.checker, impl.struct_name, fn.name)
          is not None
        )
        check_params = not is_override and self._should_check_func_params(fn)
        self._walk_func(fn, check_var_params=check_params)
    finally:
      self._in_generic = prev_generic

  def _walk_func(
    self, func_decl: FuncDeclNode, *, check_var_params: bool
  ) -> None:
    if func_decl.body is None:
      return
    prev_generic = self._in_generic
    prev_loop = self._loop_depth
    if func_decl.type_params:
      self._in_generic = True
    self._fn_depth += 1
    self._loop_depth = 0
    scope: dict[str, _TrackedVar | None] = {"self": None}
    for param in func_decl.parameters:
      if param.default_expr is not None:
        self._walk_expr(param.default_expr)
      if param.name.startswith("_"):
        scope[param.name] = None
        continue
      track_mut = check_var_params and param.is_mutable
      binding = _TrackedVar(
        name=param.name,
        node=param,
        kind="param",
        is_mutable=track_mut,
        loop_depth=0,
        fn_depth=self._fn_depth,
        is_owned_local=param.is_move,
        used=True,
      )
      scope[param.name] = binding
      if track_mut:
        self.tracked.append(binding)

    self.scopes.append(scope)
    try:
      for base_init in func_decl.base_initializers:
        self._walk_expr(base_init)
      self._walk_block(func_decl.body, push_scope=False)
    finally:
      self.scopes.pop()
      self._fn_depth -= 1
      self._loop_depth = prev_loop
      self._in_generic = prev_generic

  def _walk_block(self, block: BlockNode, *, push_scope: bool = True) -> None:
    if push_scope:
      self.scopes.append({})
    try:
      for stmt in block.statements:
        self._walk_stmt(stmt)
    finally:
      if push_scope:
        self.scopes.pop()

  def _register_header_binding(
    self, binding: HeaderBindingNode, scope: dict[str, _TrackedVar | None]
  ) -> None:
    self._walk_expr(binding.expr)
    if binding.is_mutable:
      self._mark_mutated(_borrow_source_root(binding.expr))
    names = binding.let_names or [binding.let_name]
    group_id = self._next_group() if len(names) > 1 else None
    is_owned_unwrap = isinstance(binding.expr, MoveNode) or _is_extract_call(
      binding.expr
    )
    for idx, name in enumerate(names):
      if name.startswith("_"):
        scope[name] = None
        continue
      span = (
        binding.binding_spans[idx].span
        if idx < len(binding.binding_spans)
        else binding.let_name_span
      )
      tracked = _TrackedVar(
        name=name,
        node=_node_for_span(span, binding),
        kind="unwrap",
        is_mutable=binding.is_mutable and not self._in_generic,
        loop_depth=self._loop_depth,
        fn_depth=self._fn_depth,
        is_owned_local=is_owned_unwrap,
        decl_group=group_id,
      )
      scope[name] = tracked
      if tracked.is_mutable:
        self.tracked.append(tracked)

  def _walk_stmt(self, stmt: ASTNode) -> None:
    match stmt:
      case VarDeclNode():
        self._walk_var_decl(stmt)
      case AssignmentNode():
        self._walk_assignment(stmt)
      case ExprStmtNode():
        self._walk_expr(stmt.expr)
      case ReturnNode():
        for expr in stmt.expressions:
          self._walk_expr(expr, implicit_move_sink=True)
      case YieldNode():
        for expr in stmt.expressions:
          self._walk_expr(expr, implicit_move_sink=True)
      case BlockNode():
        self._walk_block(stmt)
      case IfNode():
        self._walk_if(stmt)
      case GuardStmtNode():
        self._walk_guard(stmt)
      case WhileNode():
        self._walk_expr(stmt.condition)
        self._enter_loop(lambda: self._walk_block(stmt.block))
      case ForNode():
        self._walk_for(stmt)

  def _enter_loop(self, body_fn: Any) -> None:
    prev_loop_id = self._loop_id
    self._loop_depth += 1
    self._loop_id = self._next_group()
    try:
      body_fn()
    finally:
      self._loop_depth -= 1
      self._loop_id = prev_loop_id

  def _walk_var_decl(self, stmt: VarDeclNode) -> None:
    for expr in stmt.exprs:
      self._walk_expr(expr)
      # A local mutable borrow (`var b = x;` or `var b = m.get(k);`) requires
      # the source lvalue/container to be `var`.
      if stmt.is_mutable and not isinstance(expr, CopyNode):
        expr_t = self.checker.node_types.get(expr)
        is_copy_val = expr_t is not None and expr_t.is_implicitly_copyable_type(
          self.checker.symbol_table
        )
        if not is_copy_val:
          self._mark_mutated(_borrow_source_root(expr))

    scope = self.scopes[-1]
    group_id = self._next_group() if len(stmt.names) > 1 else None
    has_init = bool(stmt.exprs)
    is_borrowed_decl = stmt in self.checker.context.borrowed_decls
    for idx, name in enumerate(stmt.names):
      if name.startswith("_"):
        scope[name] = None
        continue
      span = (
        stmt.binding_spans[idx].span if idx < len(stmt.binding_spans) else None
      )
      # Uninitialized `var x: T;` must be mutable so it can be assigned later.
      track_mut = stmt.is_mutable and has_init and not self._in_generic
      tracked = _TrackedVar(
        name=name,
        node=_node_for_span(span, stmt),
        kind="local",
        is_mutable=track_mut,
        loop_depth=self._loop_depth,
        fn_depth=self._fn_depth,
        is_owned_local=not is_borrowed_decl,
        decl_group=group_id,
      )
      scope[name] = tracked
      if track_mut:
        self.tracked.append(tracked)

  def _walk_assignment(self, node: AssignmentNode) -> None:
    for tgt in node.targets:
      self._mark_mutated(_root_ident_name(tgt))
      self._walk_target_subexprs(tgt)
      if node.op != "=":
        self._mark_used(_root_ident_name(tgt))
    for expr in node.exprs:
      self._walk_expr(expr, implicit_move_sink=True)

    if len(node.targets) == 1 and len(node.exprs) == 1:
      target = node.targets[0]
      expr = node.exprs[0]
      self._check_prefer_in_place(node, target, expr)
      self._check_string_concat_in_loop(node, target, expr)

  def _walk_target_subexprs(self, target: ASTNode) -> None:
    """Walks sub-expressions inside an assignment target (e.g. indices)."""
    if isinstance(target, IndexExprNode):
      self._walk_target_subexprs(target.array)
      self._walk_expr(target.index)
    elif isinstance(target, MemberAccessNode):
      self._walk_target_subexprs(target.receiver)

  def _check_prefer_in_place(
    self, node: AssignmentNode, target: ASTNode, expr: ASTNode
  ) -> None:
    """Emits `W_PREFER_IN_PLACE` on `arr = arr.sort/reverse/filter/map(...)`."""
    if node.op != "=":
      return
    if not (
      isinstance(expr, CallNode)
      and isinstance(expr.callee, MemberAccessNode)
      and not expr.callee.is_optional
      and expr.callee.member in _IN_PLACE_ARRAY_METHODS
      and _exprs_equal(expr.callee.receiver, target)
    ):
      return
    # Respect explicit `in_place = false` opt-outs.
    if any(arg.name == "in_place" for arg in expr.arguments):
      return
    target_t = self.checker.node_types.get(target)
    if target_t is None:
      target_t = self.checker.node_types.get(expr.callee.receiver)
    while isinstance(target_t, RefType):
      target_t = target_t.inner_type
    if not (isinstance(target_t, ArrayType) and not target_t.is_fixed_size):
      return
    method = expr.callee.member
    self.checker.warning(
      f"Reassigning the result of '.{method}(...)' back to the same array "
      "allocates an unnecessary copy.",
      node=node,
      code=str(WarningCode.W_PREFER_IN_PLACE),
      hint=(
        f"Call '.{method}(..., in_place = true);' to mutate the array in "
        "place without allocating."
      ),
    )

  def _check_string_concat_in_loop(
    self, node: AssignmentNode, target: ASTNode, expr: ASTNode
  ) -> None:
    """Emits `W_STRING_CONCAT_IN_LOOP` on loop-accumulated String concat."""
    if self._loop_depth <= 0 or self._in_guard_else:
      return
    target_t = self.checker.node_types.get(target)
    if not isinstance(target_t, StringType):
      return
    is_concat = node.op == "+=" or (
      node.op == "="
      and isinstance(expr, BinaryOpNode)
      and expr.op == "+"
      and (_exprs_equal(expr.left, target) or _exprs_equal(expr.right, target))
    )
    if not is_concat:
      return
    # Only warn when the accumulated String lives outside the current loop;
    # per-iteration local string building is O(1) per iteration.
    root_name = _root_ident_name(target)
    binding = self._lookup(root_name) if root_name is not None else None
    if binding is not None and binding.loop_depth >= self._loop_depth:
      return
    dedupe_key = (self._loop_id, root_name or "")
    if dedupe_key in self._warned_loop_concats:
      return
    self._warned_loop_concats.add(dedupe_key)
    self.checker.warning(
      "Repeated String concatenation inside a loop causes O(N^2) allocations.",
      node=node,
      code=str(WarningCode.W_STRING_CONCAT_IN_LOOP),
      hint=(
        "Append chunks to 'var parts: [String] = [];' inside the loop and "
        "call 'parts.join(\"\")' afterward."
      ),
    )

  def _walk_if(self, node: IfNode) -> None:
    self._check_prefer_optional_chain(node)
    self.scopes.append({})
    try:
      for binding in node.bindings:
        self._register_header_binding(binding, self.scopes[-1])
      if node.condition is not None:
        self._walk_expr(node.condition)
      if node.then_block is not None:
        self._walk_block(node.then_block, push_scope=False)
    finally:
      self.scopes.pop()

    if node.else_block is not None:
      if isinstance(node.else_block, IfNode):
        self._walk_if(node.else_block)
      else:
        self._walk_block(node.else_block)

  def _check_prefer_optional_chain(self, node: IfNode) -> None:
    """Emits `W_PREFER_OPTIONAL_CHAIN` on single-call `if let/var ?=` blocks."""
    if (
      node.else_block is not None
      or node.condition is not None
      or len(node.bindings) != 1
      or node.then_block is None
      or len(node.then_block.statements) != 1
    ):
      return
    binding = node.bindings[0]
    names = binding.let_names or [binding.let_name]
    if not binding.is_unwrap or len(names) != 1:
      return
    name = names[0]
    if name.startswith("_"):
      return
    stmt = node.then_block.statements[0]
    if not (isinstance(stmt, ExprStmtNode) and isinstance(stmt.expr, CallNode)):
      return
    call = stmt.expr
    if not (
      isinstance(call.callee, MemberAccessNode)
      and not call.callee.is_optional
      and isinstance(call.callee.receiver, IdentifierNode)
      and call.callee.receiver.name == name
    ):
      return
    if any(_subtree_references_ident(arg.expr, name) for arg in call.arguments):
      return
    # Mutating `?.` calls only work on mutable lvalue receivers (not temporary
    # `.get(k)` results).
    is_mut_call = binding.is_mutable or _is_mutating_method_call(
      self.checker, call
    )
    if is_mut_call and not isinstance(
      binding.expr, (IdentifierNode, MemberAccessNode, IndexExprNode)
    ):
      return
    if not isinstance(
      binding.expr,
      (IdentifierNode, MemberAccessNode, IndexExprNode, CallNode),
    ):
      return

    call_t = self.checker.node_types.get(call)
    method = call.callee.member
    hint = (
      f"Replace with '<opt>?.{method}(...);'."
      if _is_void_or_none_type(call_t)
      else f"Replace with 'let _ = <opt>?.{method}(...);'."
    )
    self.checker.warning(
      f"Single-statement optional unwrap calling '.{method}(...)' can use "
      "optional chaining '?.'.",
      node=node,
      code=str(WarningCode.W_PREFER_OPTIONAL_CHAIN),
      hint=hint,
    )

  def _walk_guard(self, node: GuardStmtNode) -> None:
    target_scope = self.scopes[-1]
    if node.clauses:
      for clause in node.clauses:
        if clause.binding is not None:
          self._register_header_binding(clause.binding, target_scope)
        if clause.condition is not None:
          self._walk_expr(clause.condition)
    else:
      for binding in node.bindings:
        self._register_header_binding(binding, target_scope)
      if node.condition is not None:
        self._walk_expr(node.condition)
    if node.else_block is not None:
      # `guard ... else` always exits the enclosing block/loop once, so string
      # concatenation inside it is not repeated across iterations.
      prev_guard_else = self._in_guard_else
      self._in_guard_else = True
      try:
        self._walk_block(node.else_block)
      finally:
        self._in_guard_else = prev_guard_else

  def _walk_for(self, node: ForNode) -> None:
    self._walk_expr(node.iterable)
    if node.is_mutable:
      self._mark_mutated(_root_ident_name(node.iterable))

    def _run_body() -> None:
      loop_scope: dict[str, _TrackedVar | None] = {}
      if node.key_var is not None:
        loop_scope[node.key_var] = None
      val_name = node.val_var
      if val_name and not val_name.startswith("_"):
        span = node.val_var_span or node.loop_var_span
        tracked = _TrackedVar(
          name=val_name,
          node=_node_for_span(span, node),
          kind="for",
          is_mutable=node.is_mutable and not self._in_generic,
          loop_depth=self._loop_depth,
        )
        loop_scope[val_name] = tracked
        if tracked.is_mutable:
          self.tracked.append(tracked)
      elif val_name:
        loop_scope[val_name] = None
      self.scopes.append(loop_scope)
      try:
        self._walk_block(node.block, push_scope=False)
      finally:
        self.scopes.pop()

    self._enter_loop(_run_body)

  def _walk_expr(
    self, expr: ASTNode | None, *, implicit_move_sink: bool = False
  ) -> None:
    if expr is None:
      return
    match expr:
      case IdentifierNode():
        self._mark_used(expr.name)
      case MoveNode():
        self._mark_used(expr.name)
        self._check_redundant_move(expr, implicit_move_sink=implicit_move_sink)
      case CopyNode():
        self._check_redundant_copy(expr)
        self._walk_expr(expr.expr)
      case UnaryOpNode() | CastExprNode():
        self._walk_expr(expr.expr)
      case MemberAccessNode():
        self._walk_expr(expr.receiver)
      case CallNode():
        self._walk_call(expr)
      case IndexExprNode():
        self._walk_expr(expr.array)
        self._walk_expr(expr.index)
      case BinaryOpNode():
        propagate = implicit_move_sink and expr.op == "??"
        self._walk_expr(expr.left, implicit_move_sink=propagate)
        self._walk_expr(expr.right, implicit_move_sink=propagate)
      case TernaryExprNode():
        self._walk_expr(expr.condition)
        self._walk_expr(expr.true_expr, implicit_move_sink=implicit_move_sink)
        self._walk_expr(expr.false_expr, implicit_move_sink=implicit_move_sink)
      case InterpolatedStringNode():
        for part in expr.parts:
          self._walk_expr(part)
      case ArrayLiteralNode():
        for elem in expr.elements:
          self._walk_expr(elem, implicit_move_sink=True)
      case MapLiteralNode():
        for entry in expr.entries:
          self._walk_expr(entry.key, implicit_move_sink=True)
          self._walk_expr(entry.value, implicit_move_sink=True)
      case (
        StructInitializerNode() | CloneNode() | LambdaNode() | MatchExprNode()
      ):
        self._walk_scoped_expr(expr, implicit_move_sink=implicit_move_sink)

  def _walk_scoped_expr(
    self, expr: ASTNode, *, implicit_move_sink: bool = False
  ) -> None:
    match expr:
      case StructInitializerNode():
        for field_arg in expr.fields:
          self._walk_expr(field_arg.expr, implicit_move_sink=True)
        if expr.arena_expr is not None:
          self._mark_mutated(_root_ident_name(expr.arena_expr))
          self._walk_expr(expr.arena_expr)
      case CloneNode():
        self._walk_expr(expr.expr)
        if expr.arena_expr is not None:
          self._mark_mutated(_root_ident_name(expr.arena_expr))
          self._walk_expr(expr.arena_expr)
        if expr.initializer_block is not None:
          self.scopes.append({"self": None})
          try:
            for stmt in expr.initializer_block:
              self._walk_stmt(stmt)
          finally:
            self.scopes.pop()
      case LambdaNode():
        prev_loop = self._loop_depth
        self._fn_depth += 1
        self._loop_depth = 0
        self.scopes.append({p.name: None for p in expr.parameters})
        try:
          if isinstance(expr.body, BlockNode):
            self._walk_block(expr.body, push_scope=False)
          else:
            self._walk_expr(expr.body, implicit_move_sink=True)
        finally:
          self.scopes.pop()
          self._fn_depth -= 1
          self._loop_depth = prev_loop
      case MatchExprNode():
        self._walk_expr(expr.subject)
        for case in expr.cases:
          for pat in case.patterns:
            self._walk_expr(pat)
          if isinstance(case.body, BlockNode):
            self._walk_block(case.body)
          else:
            self._walk_expr(case.body, implicit_move_sink=implicit_move_sink)

  def _walk_call(self, call: CallNode) -> None:
    self._walk_expr(call.callee)
    if isinstance(call.callee, MemberAccessNode) and _is_mutating_method_call(
      self.checker, call
    ):
      self._mark_mutated(_root_ident_name(call.callee.receiver))

    # `var_param_slots` indexes canonical `resolved_arguments`, so named
    # arguments passed out of order are mapped to the right parameter slot.
    call_res = self.checker.context.get_call(call)
    if call_res is not None and call_res.var_param_slots:
      resolved = call_res.resolved_arguments
      for slot in call_res.var_param_slots:
        if 0 <= slot < len(resolved):
          self._mark_mutated(_root_ident_name(resolved[slot]))

    sink_slots = _collection_sink_arg_slots(self.checker, call)
    sink_arg_ids: set[int] = set()
    if sink_slots:
      resolved_args = (
        call_res.resolved_arguments
        if call_res is not None and call_res.resolved_arguments is not None
        else [a.expr for a in call.arguments]
      )
      for slot in sink_slots:
        if 0 <= slot < len(resolved_args):
          sink_arg_ids.add(id(resolved_args[slot]))

    for arg in call.arguments:
      self._walk_expr(
        arg.expr, implicit_move_sink=id(arg.expr) in sink_arg_ids
      )

  def _check_redundant_copy(self, node: CopyNode) -> None:
    if self._in_generic:
      return
    inner_t = self.checker.node_types.get(node.expr)
    if inner_t is None or isinstance(
      inner_t, (ErrorType, GenericTypeParameter, InferredType)
    ):
      return
    if inner_t.is_implicitly_copyable_type(self.checker.symbol_table):
      self.checker.warning(
        f"Redundant 'copy' on implicitly-copyable type '{inner_t}'.",
        node=node,
        code=str(WarningCode.W_REDUNDANT_COPY),
        hint="Remove 'copy'; this value already copies implicitly by value.",
      )
      return
    if (
      isinstance(node.expr, BinaryOpNode)
      and node.expr.op == "??"
      and _is_fresh_owned_rvalue(self.checker, node.expr.right)
    ):
      self.checker.warning(
        "Wrapping '??' in 'copy (...)' unnecessarily copies the fallback "
        "value when the optional is 'none'.",
        node=node,
        code=str(WarningCode.W_REDUNDANT_COPY),
        hint=(
          "Apply 'copy' only to the left operand: '(copy <lhs>) ?? <rhs>'."
        ),
      )

  def _check_redundant_move(
    self, node: MoveNode, *, implicit_move_sink: bool
  ) -> None:
    if self._in_generic:
      return
    move_t = self.checker.node_types.get(node)
    if move_t is None or isinstance(
      move_t, (ErrorType, GenericTypeParameter, InferredType)
    ):
      return
    if move_t.is_implicitly_copyable_type(self.checker.symbol_table):
      self.checker.warning(
        f"Redundant 'move' on implicitly-copyable type '{move_t}'.",
        node=node,
        code=str(WarningCode.W_REDUNDANT_MOVE),
        hint=(
          f"Remove 'move'; '{node.name}' already copies implicitly by value."
        ),
      )
      return
    if not implicit_move_sink:
      return
    if move_t.is_move_only_type(
      self.checker.symbol_table
    ) or move_t.is_shared_ref_lvalue_type():
      return
    binding = self._lookup(node.name)
    if (
      binding is None
      or not binding.is_owned_local
      or binding.fn_depth != self._fn_depth
      or binding.loop_depth != self._loop_depth
    ):
      return
    self.checker.warning(
      f"Redundant 'move' on owned local '{node.name}' of type '{move_t}'.",
      node=node,
      code=str(WarningCode.W_REDUNDANT_MOVE),
      hint=f"Remove 'move'; owned local '{node.name}' moves implicitly here.",
    )

  def _emit_unnecessary_var_warnings(self) -> None:
    mutated_groups: set[int] = {
      b.decl_group
      for b in self.tracked
      if b.decl_group is not None and b.mutated
    }
    for binding in self.tracked:
      if not binding.is_mutable or binding.mutated:
        continue
      if (
        binding.decl_group is not None and binding.decl_group in mutated_groups
      ):
        continue
      # Skip unread locals so we do not stack on top of W_UNUSED_VARIABLE.
      if not binding.used:
        continue
      if binding.kind == "param":
        msg = f"Mutable parameter 'var {binding.name}' is never mutated."
        hint = f"Remove 'var' from parameter '{binding.name}'."
      elif binding.kind == "for":
        msg = f"Mutable loop binding 'for var {binding.name}' is never mutated."
        hint = f"Use 'for {binding.name} in ...' instead."
      elif binding.kind == "unwrap":
        msg = f"Mutable unwrap binding 'var {binding.name}' is never mutated."
        hint = f"Use 'let {binding.name} ?=' instead."
      else:
        msg = f"Mutable variable 'var {binding.name}' is never mutated."
        hint = f"Declare '{binding.name}' with 'let' instead of 'var'."
      self.checker.warning(
        msg,
        node=binding.node,
        code=str(WarningCode.W_UNNECESSARY_VAR),
        hint=hint,
      )


def check_program_lints(checker: Any, program: ProgramNode) -> None:
  """Runs post-typecheck runtime-pitfall, performance, and idiom lints."""
  if getattr(checker, "_in_monomorphization", False) or checker.errors:
    return
  _ProgramLintWalker(checker, program).analyze()
