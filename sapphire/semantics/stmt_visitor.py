"""Statement AST visitor methods for TypeChecker."""

from __future__ import annotations

from sapphire.parser.ast import (
  AssignmentNode,
  ASTNode,
  BinaryOpNode,
  CallNode,
  CloneNode,
  CopyNode,
  ExprStmtNode,
  IdentifierNode,
  IndexExprNode,
  LambdaNode,
  MemberAccessNode,
  MoveNode,
  ReturnNode,
  TernaryExprNode,
  VarDeclNode,
  YieldNode,
)
from sapphire.semantics.arena_checker import ArenaChecker
from sapphire.semantics.borrow_checker import BorrowChecker
from sapphire.semantics.declaration_pass import DeclarationPass
from sapphire.semantics.lvalue_checker import LvalueCheckerMixin
from sapphire.semantics.symbol_table import (
  ArenaType,
  ArrayType,
  CoroutineType,
  ErrorType,
  FrozenLvalue,
  MultiReturnType,
  NoneType,
  OptionalType,
  PrimitiveType,
  StringType,
  StructType,
  TraitType,
  Type,
  VariableSymbol,
  describe_invariance_mismatch,
  is_invariant_compatible,
  is_void_or_none_return,
  is_void_type,
)


class StmtVisitorMixin(LvalueCheckerMixin):
  """Provides AST visitor methods for declarations, assignments, returns, and
  control flow.
  """

  def _define_uninitialized_vars(self, node: VarDeclNode) -> None:
    """Defines uninitialized variable declarations with explicit type
    annotations.
    """
    for name, val_type_node in zip(node.names, node.val_types, strict=False):
      if not val_type_node:
        self.error(
          f"Variable '{name}' requires an explicit type annotation or an "
          "initial value.",
          node=node,
        )
        v_type: Type = ErrorType()
      else:
        v_type = self._resolve_type_node(val_type_node)
        if is_void_type(v_type):
          self.error(
            f"Cannot declare variable '{name}' with type 'void'.",
            node=node,
          )
          v_type = ErrorType()

      if self.current_function is None and not isinstance(v_type, ErrorType):
        if not node.is_mutable:
          self.error(
            f"Module-level constant '{name}' must be initialized with a value.",
            node=node,
          )
        elif not self._has_implicit_default_value(v_type):
          self.error(
            f"Module-level variable '{name}' of type '{v_type}' requires an "
            "explicit initializer.",
            node=node,
          )

      if name == "_":
        continue
      sym = VariableSymbol(name, v_type, node.is_mutable, ast_decl=node)
      self.symbol_table.define(name, sym)
      if (
        self.current_function is not None
        and not self._has_implicit_default_value(v_type)
        and not isinstance(v_type, ErrorType)
        and not is_void_or_none_return(v_type)
      ):
        self.uninitialized_symbols.add(sym)

  def _is_void_call_result(self, expr_node: ASTNode, expr_type: Type) -> bool:
    """Returns True if *expr_node* is a call returning void/none."""
    if not isinstance(expr_node, CallNode):
      return False
    return is_void_or_none_return(expr_type)

  def _check_module_level_const_init(self, node: VarDeclNode) -> None:
    """Enforces compile-time constant initializers for module-level bindings."""
    from sapphire.semantics.const_eval import is_constant_expression

    if len(node.exprs) == 1:
      for name in node.names:
        is_const, err_reason = is_constant_expression(
          node.exprs[0], self.symbol_table
        )
        if not is_const:
          self.error(
            f"Module-level variable '{name}' must be initialized with a "
            f"compile-time constant expression. {err_reason}",
            node=node,
          )
      return

    for idx, expr_node in enumerate(node.exprs):
      name = node.names[idx] if idx < len(node.names) else node.names[-1]
      is_const, err_reason = is_constant_expression(
        expr_node, self.symbol_table
      )
      if not is_const:
        self.error(
          f"Module-level variable '{name}' must be initialized with a "
          f"compile-time constant expression. {err_reason}",
          node=node,
        )

  def _resolve_var_decl_binding_type(
    self,
    node: VarDeclNode,
    name: str,
    val_type_node: ASTNode | None,
    expr_node: ASTNode,
    expr_type: Type,
    *,
    is_type_expr: bool,
    rhs_had_errors: bool,
  ) -> tuple[Type, Type | None]:
    """Resolves the declared/inferred variable type and returns
    `(var_type, declared_val_type)`.
    """
    declared_val_type = (
      self._resolve_type_node(val_type_node) if val_type_node else None
    )
    if declared_val_type is not None and is_void_type(declared_val_type):
      self.error(
        f"Cannot declare variable '{name}' with type 'void'.", node=node
      )
      return ErrorType(), declared_val_type
    if is_type_expr and (node.is_mutable or val_type_node is not None):
      self.error(
        f"Cannot use type '{expr_type}' as a runtime value.", node=expr_node
      )
      return (
        declared_val_type if declared_val_type is not None else ErrorType(),
        declared_val_type,
      )
    if not rhs_had_errors and (
      is_void_type(expr_type) or self._is_void_call_result(expr_node, expr_type)
    ):
      msg = (
        f"Cannot assign void result of function call to variable '{name}'."
        if isinstance(expr_node, CallNode)
        else f"Cannot assign 'void' value to variable '{name}'."
      )
      self.error(msg, node=node)
      return (
        declared_val_type if declared_val_type is not None else ErrorType(),
        declared_val_type,
      )
    if declared_val_type is not None:
      if not expr_type.is_compatible(declared_val_type):
        self.error(
          f"Cannot assign expression of type '{expr_type}' to variable "
          f"'{name}' of type '{declared_val_type}'.",
          node=node,
        )
      var_type = declared_val_type
      # Keep inferred array literal length on dynamic array annotations.
      if (
        isinstance(var_type, ArrayType)
        and isinstance(expr_type, ArrayType)
        and expr_type.size is not None
        and var_type.size is None
      ):
        var_type = ArrayType(
          var_type.element_type, size=expr_type.size, is_fixed_size=False
        )
      return var_type, declared_val_type
    if isinstance(expr_type, NoneType) or (
      isinstance(expr_type, PrimitiveType) and expr_type.name == "none"
    ):
      self.error(
        f"Cannot infer type of '{name}' from 'none' alone. Specify an "
        "optional type annotation.",
        node=node,
      )
      return OptionalType(PrimitiveType("none")), None
    return expr_type, None

  def _register_local_borrow_binding(
    self,
    node: VarDeclNode,
    sym: VariableSymbol,
    name: str,
    expr_type: Type,
    declared_val_type: Type | None,
    lval_path: tuple[str, list[str]],
    borrow_target_node: ASTNode,
  ) -> None:
    """Validates and registers a local borrow freeze for *sym*."""
    freeze_reason = self.get_frozen_lvalue_reason(
      lval_path[0], lval_path[1], require_write=node.is_mutable
    )
    if freeze_reason is not None:
      verb = "mutably borrow" if node.is_mutable else "borrow"
      self.error(
        f"Cannot {verb} '{lval_path[0]}' while it is frozen "
        f"by {freeze_reason} (mutable aliasing violation).",
        node=node,
      )
    if node.is_mutable:
      self._check_borrow_source_mutable(borrow_target_node, node)
      if (
        declared_val_type is not None
        and not is_void_type(declared_val_type)
        and expr_type.is_compatible(declared_val_type)
        and not is_invariant_compatible(expr_type, declared_val_type)
      ):
        reason = describe_invariance_mismatch(expr_type, declared_val_type)
        suffix = f" ({reason})" if reason else ""
        self.error(
          f"Cannot mutably borrow expression of type '{expr_type}' as "
          f"'var {name}: {declared_val_type}'{suffix}.",
          node=node,
          code="E_TYPE_MISMATCH",
        )
    canon_root, canon_path = self.canonicalize_lvalue_path(
      lval_path[0], lval_path[1]
    )
    root_src = BorrowChecker.lookup_lvalue_root_symbol(
      self.symbol_table, lval_path[0]
    )
    if isinstance(root_src, VariableSymbol):
      sym.borrow_source_symbol = root_src
      sym.borrow_source_path = list(lval_path[1])
      sym.arena_owner_symbol = ArenaChecker._follow_arena_owner(root_src)
    sym.is_borrowed_unwrap = True
    sym.is_borrowed_local = True
    self.context.borrowed_decls.add(node)
    freeze_entry = FrozenLvalue(
      root=canon_root,
      path=canon_path,
      reason="active local borrow",
      kind="local_borrow",
      holder_name=name,
      bind_line=node.start_line,
      bind_node=node,
      is_mutable=node.is_mutable,
      holder_symbol=sym,
    )
    self.symbol_table.current_scope.frozen_lvalues.append(freeze_entry)
    if self._pending_guard_unwrap_freezes is not None:
      self._pending_guard_unwrap_freezes.append((name, freeze_entry))

  def visit_VarDeclNode(self, node: VarDeclNode) -> None:
    """Type-checks `let` and `var` declarations (including multi-value
    unpacking).
    """
    if node.annotations:
      DeclarationPass.validate_annotations(self, node.annotations, node=node)
    if any(a.name == "extern" for a in node.annotations):
      return

    from sapphire.semantics.shadowing_checker import check_var_decl_names

    if not check_var_decl_names(self, node):
      return
    if not node.exprs:
      self._define_uninitialized_vars(node)
      return
    if self.current_function is None:
      self._check_module_level_const_init(node)

    # Propagate expected_type for single-variable lambda/literal inference.
    old_expected = self.expected_type
    pre_rhs_errors = len(self.errors)
    if len(node.names) == 1 and node.val_types[0]:
      self.expected_type = self._resolve_type_node(node.val_types[0])
    try:
      if len(node.exprs) == 1:
        single_type = self.visit(node.exprs[0])
        rhs_types = (
          single_type.types
          if isinstance(single_type, MultiReturnType)
          else [single_type]
        )
      else:
        rhs_types = []
        for idx, e in enumerate(node.exprs):
          self.expected_type = (
            self._resolve_type_node(node.val_types[idx])
            if idx < len(node.val_types) and node.val_types[idx]
            else None
          )
          rhs_types.append(self.visit(e))
    finally:
      self.expected_type = old_expected

    if len(rhs_types) != len(node.names):
      self.error(
        f"Cannot unpack {len(rhs_types)} value(s) into {len(node.names)} "
        "variable(s).",
        node=node,
      )
      return

    rhs_had_errors = len(self.errors) > pre_rhs_errors
    from sapphire.semantics.collection_checker import CollectionChecker

    for i, (name, val_type_node, expr_type) in enumerate(
      zip(node.names, node.val_types, rhs_types, strict=False)
    ):
      expr_node = node.exprs[0] if len(node.exprs) == 1 else node.exprs[i]
      is_type_expr = self._is_type_expression(expr_node)
      var_type, declared_val_type = self._resolve_var_decl_binding_type(
        node,
        name,
        val_type_node,
        expr_node,
        expr_type,
        is_type_expr=is_type_expr,
        rhs_had_errors=rhs_had_errors,
      )
      if name == "_":
        if not CollectionChecker.is_map_get_or_insert(self, expr_node) and (
          expr_type.is_move_only_type(self.symbol_table)
          or isinstance(expr_node, MoveNode)
          or BorrowChecker.get_lvalue_path(self.symbol_table, expr_node) is None
        ):
          self._check_value_ownership_transfer(expr_node, expr_type, node=node)
        continue

      sym = self._init_var_decl_symbol(
        node, name, var_type, val_type_node, expr_node, is_type_expr
      )
      self._propagate_binding_metadata(sym, expr_node, replace=False)

      borrow_res = self._resolve_local_borrow_target(sym, expr_node, expr_type)
      if borrow_res is not None:
        self._register_local_borrow_binding(
          node, sym, name, expr_type, declared_val_type,
          borrow_res[0], borrow_res[1],
        )
      elif not sym.is_type_alias:
        self._check_value_ownership_transfer(expr_node, expr_type, node=node)

      ArenaChecker.validate_arena_escape(
        self.symbol_table, sym, expr_node,
        lambda msg: self.error(msg, node=node), checker=self,
      )
      BorrowChecker.validate_stack_borrow_escape(
        self.symbol_table, sym, expr_node,
        lambda msg: self.error(msg, node=node), checker=self,
      )

  def _resolve_local_borrow_target(
    self,
    sym: VariableSymbol,
    expr_node: ASTNode,
    expr_type: Type,
  ) -> tuple[tuple[str, list[str]], ASTNode] | None:
    """Resolves `(lvalue_path, target_node)` if *expr_node* binds a local
    borrow (lvalue, `container.get(k)`, or `map.get_or_insert(k, default)`).
    """
    if (
      self.current_function is None
      or sym.is_type_alias
      or isinstance(expr_node, (MoveNode, CopyNode))
      or expr_type.is_implicitly_copyable_type(self.symbol_table)
      or expr_type.is_shared_ref_lvalue_type()
    ):
      return None
    from sapphire.semantics.collection_checker import CollectionChecker

    if CollectionChecker.is_map_get_or_insert(self, expr_node):
      assert isinstance(expr_node, CallNode)
      assert isinstance(expr_node.callee, MemberAccessNode)
      recv = expr_node.callee.receiver
      recv_path = BorrowChecker.get_lvalue_path(self.symbol_table, recv)
      if recv_path is not None:
        return recv_path, recv
      return None
    if expr_type.is_move_only_type(self.symbol_table):
      return None
    lval_path = BorrowChecker.get_lvalue_path(self.symbol_table, expr_node)
    if lval_path is not None:
      return lval_path, expr_node
    container_get_info = self._resolve_container_get_unwrap(expr_node)
    if container_get_info is not None:
      return container_get_info[0], container_get_info[1]
    return None

  def _init_var_decl_symbol(
    self,
    node: VarDeclNode,
    name: str,
    var_type: Type,
    val_type_node: object,
    expr_node: ASTNode | None,
    is_type_expr: bool,
  ) -> VariableSymbol:
    """Creates, annotates, and defines a local/module variable symbol."""
    prev_sym = self.symbol_table.lookup_current_scope(name)
    sym = VariableSymbol(name, var_type, node.is_mutable)
    sym.ast_decl = node
    sym.loop_depth = self.loop_depth
    if not node.is_mutable and expr_node is not None and not is_type_expr:
      # Evaluate eagerly in the initializer's lexical scope while its
      # referenced bindings are in scope.
      sym.const_index_token = BorrowChecker.eval_const_index_token(
        self.symbol_table, expr_node
      )
    if self.current_function is None and not node.is_mutable:
      sym.is_constant_expr = True
    if (
      not node.is_mutable
      and val_type_node is None
      and (
        (isinstance(prev_sym, VariableSymbol) and prev_sym.is_type_alias)
        or is_type_expr
      )
    ):
      sym.is_type_alias = True
      self.symbol_table.define_type(name, var_type)
      self.context.type_alias_bindings.add((node, name))
    self.symbol_table.define(name, sym)
    return sym

  def _check_borrow_source_mutable(
    self, expr_node: ASTNode, diag_node: ASTNode
  ) -> None:
    """Verifies that the lvalue root of a `var` local borrow is mutable."""
    if self.has_shared_ref_base(expr_node):
      self.error(
        "Cannot mutably borrow through deeply immutable 'SharedRef'.",
        node=diag_node,
      )
      return
    encap = self._find_encapsulated_field_in_chain(expr_node)
    if encap is not None:
      self._emit_encapsulation_error(encap[0], encap[1], diag_node)
      return
    immut = BorrowChecker.find_immutable_target_in_chain(self, expr_node)
    if immut is not None:
      immut_field, immut_owner = immut
      self.error(
        f"Cannot mutably borrow immutable field '{immut_field}' of "
        f"'{immut_owner}'.",
        node=diag_node,
      )
      return
    lval = BorrowChecker.get_lvalue_path(self.symbol_table, expr_node)
    if lval is not None:
      root_sym = BorrowChecker.lookup_lvalue_root_symbol(
        self.symbol_table, lval[0]
      )
      if isinstance(root_sym, VariableSymbol) and not root_sym.is_mutable:
        self.error(
          f"Cannot mutably borrow immutable variable '{lval[0]}' into a "
          "'var' binding; use 'let' or 'copy' instead.",
          node=diag_node,
        )

  def _collect_expr_proto_ancestors(self, expr_node: ASTNode | None) -> set:
    """Collects prototype ancestor names propagated through an expression."""
    if expr_node is None:
      return set()
    if isinstance(expr_node, CloneNode):
      src_id = ArenaChecker.get_root_identifier(expr_node.expr)
      if src_id:
        src_sym = self.symbol_table.lookup(src_id.name)
        if isinstance(src_sym, VariableSymbol):
          return {src_sym.name} | set(src_sym.proto_ancestors)
      return set()
    if isinstance(expr_node, (IdentifierNode, MoveNode)):
      src_sym = self.symbol_table.lookup(expr_node.name)
      if isinstance(src_sym, VariableSymbol):
        return set(src_sym.proto_ancestors)
      return set()
    if isinstance(expr_node, TernaryExprNode):
      return self._collect_expr_proto_ancestors(
        expr_node.true_expr
      ) | self._collect_expr_proto_ancestors(expr_node.false_expr)
    if isinstance(expr_node, BinaryOpNode) and expr_node.op == "??":
      return self._collect_expr_proto_ancestors(
        expr_node.left
      ) | self._collect_expr_proto_ancestors(expr_node.right)
    return set()

  def _propagate_binding_metadata(
    self,
    target_sym: VariableSymbol,
    expr_node: ASTNode | None,
    replace: bool,
  ) -> None:
    """Propagates prototype ancestry and closure capture modes to *target_sym*.
    """
    ancestors = self._collect_expr_proto_ancestors(expr_node)
    if replace:
      target_sym.proto_ancestors = ancestors
    else:
      target_sym.proto_ancestors.update(ancestors)

    mut_caps: set[str] = set()
    read_caps: set[str] = set()
    mut_paths: set[tuple[str, tuple[str, ...]]] = set()
    read_paths: set[tuple[str, tuple[str, ...]]] = set()
    cap_types: dict[str, Type] | None = None
    if isinstance(expr_node, LambdaNode):
      caps = self.context.get_closure_captures(expr_node)
      if caps is not None:
        mut_caps = set(caps.mutated)
        read_caps = set(caps.read)
        mut_paths = set(caps.mutated_paths)
        read_paths = set(caps.read_paths)
        cap_types = dict(caps.captured_types)
    elif isinstance(expr_node, (IdentifierNode, MoveNode)):
      src_sym = self.symbol_table.lookup(expr_node.name)
      if isinstance(src_sym, VariableSymbol):
        mut_caps = set(src_sym.closure_mutated_captures)
        read_caps = set(src_sym.closure_read_captures)
        mut_paths = set(src_sym.closure_mutated_paths)
        read_paths = set(src_sym.closure_read_paths)
        if src_sym.closure_captured_types is not None:
          cap_types = dict(src_sym.closure_captured_types)
    if replace:
      target_sym.closure_mutated_captures = mut_caps
      target_sym.closure_read_captures = read_caps
      target_sym.closure_mutated_paths = mut_paths
      target_sym.closure_read_paths = read_paths
      target_sym.closure_captured_types = cap_types
    else:
      target_sym.closure_mutated_captures.update(mut_caps)
      target_sym.closure_read_captures.update(read_caps)
      target_sym.closure_mutated_paths.update(mut_paths)
      target_sym.closure_read_paths.update(read_paths)
      if cap_types is not None:
        if target_sym.closure_captured_types is None:
          target_sym.closure_captured_types = dict(cap_types)
        else:
          target_sym.closure_captured_types.update(cap_types)

  def _update_assignment_target(
    self,
    target: ASTNode,
    target_type: Type,
    expr_node: ASTNode,
    node: AssignmentNode,
  ) -> None:
    """Updates prototype ancestry, arena escape/generation, and container
    mutation
    state.
    """
    if isinstance(target, IdentifierNode):
      target_sym = self._get_target_symbol(target)
      if target_sym:
        self._propagate_binding_metadata(target_sym, expr_node, replace=True)
        ArenaChecker.validate_arena_escape(
          self.symbol_table,
          target_sym,
          expr_node,
          lambda msg: self.error(msg, node=node),
          checker=self,
        )
        BorrowChecker.validate_stack_borrow_escape(
          self.symbol_table,
          target_sym,
          expr_node,
          lambda msg: self.error(msg, node=node),
          checker=self,
        )
        # Reassigning an Arena or Arena-owning container/optional bumps its
        # generation, invalidating prior local deps.
        if ArenaChecker.type_owns_arena(
          target_sym.symbol_type, self.symbol_table
        ):
          target_sym.arena_generation += 1
          target_sym.is_moved = False
    elif isinstance(target, MemberAccessNode):
      if isinstance(target_type, ArenaType):
        is_self_target = (
          isinstance(target.receiver, IdentifierNode)
          and target.receiver.name == "self"
        )
        recv_struct = self.node_types.get(target.receiver)
        field_obj = (
          recv_struct.fields.get(target.member)
          if isinstance(recv_struct, StructType)
          else None
        )
        has_default = bool(field_obj and field_obj.has_explicit_default)
        if not (self.is_in_init and is_self_target) or has_default:
          self.error(
            f"Cannot reassign Arena field '{target.member}' outside "
            "initial '__init__' assignment.",
            node=node,
          )
        elif target.member in self._init_assigned_arena_fields:
          self.error(
            f"Cannot reassign Arena field 'self.{target.member}' inside "
            "'__init__' after initial assignment.",
            node=node,
          )
        elif target.member in self._init_used_arena_fields:
          self.error(
            f"Cannot assign Arena field 'self.{target.member}' after "
            "allocating into it.",
            node=node,
          )
        else:
          self._init_assigned_arena_fields.add(target.member)
      mut_field = (
        target.member if isinstance(target.receiver, IdentifierNode) else None
      )
      prev_rhs_assign = self._rhs_last_use_assign_node
      if node.op == "=":
        self._rhs_last_use_assign_node = node
      try:
        BorrowChecker.validate_container_mutation(
          self,
          target.receiver,
          [expr_node],
          error_node=node,
          mutated_field=mut_field,
        )
      finally:
        self._rhs_last_use_assign_node = prev_rhs_assign
    elif isinstance(target, IndexExprNode):
      prev_rhs_assign = self._rhs_last_use_assign_node
      if node.op == "=":
        self._rhs_last_use_assign_node = node
      try:
        BorrowChecker.validate_container_mutation(
          self, target.array, [expr_node], error_node=node
        )
      finally:
        self._rhs_last_use_assign_node = prev_rhs_assign
      if ArenaChecker.type_owns_arena(target_type, self.symbol_table):
        idx_root = ArenaChecker.get_root_identifier(target.array)
        if idx_root is not None:
          idx_sym = self.symbol_table.lookup(idx_root.name)
          if isinstance(idx_sym, VariableSymbol):
            owner = ArenaChecker._follow_arena_owner(idx_sym)
            owner.arena_generation += 1

    if (
      self.is_in_init
      and isinstance(target, MemberAccessNode)
      and (
        isinstance(target.receiver, IdentifierNode)
        and target.receiver.name == "self"
      )
    ):
      self.initialized_fields.add(target.member)

    if isinstance(target, IdentifierNode):
      target_sym = self.symbol_table.lookup(target.name)
      if isinstance(target_sym, VariableSymbol):
        # Re-initializing a previously moved or uninitialized `var` makes it
        # live.
        target_sym.is_moved = False
        self.moved_symbols.discard(target_sym)
        self.uninitialized_symbols.discard(target_sym)

  def visit_AssignmentNode(self, node: AssignmentNode) -> None:
    """Type-checks single and multi-target assignments."""
    if node.op != "=" and len(node.targets) > 1:
      self.error(
        f"Compound assignment operator '{node.op}' cannot be used with "
        "multiple targets.",
        node=node,
      )
      return

    target_types = []
    for t in node.targets:
      if (
        self.is_in_init
        and node.op != "="
        and isinstance(t, MemberAccessNode)
        and isinstance(t.receiver, IdentifierNode)
        and t.receiver.name == "self"
        and t.member in self._get_uninitialized_init_fields()
      ):
        self.error(
          f"Cannot read field 'self.{t.member}' before it is initialized "
          "in '__init__'.",
          node=t,
        )
      t_type = self._check_lvalue(
        t, assign_node=node if node.op == "=" else None
      )
      self.context.record_type(t, t_type)
      target_types.append(t_type)

    old_expected = self.expected_type
    pre_rhs_errors = len(self.errors)
    try:
      if len(node.exprs) == 1:
        self.expected_type = target_types[0] if len(target_types) == 1 else None
        single_type = self.visit(node.exprs[0])
        rhs_types = (
          single_type.types
          if isinstance(single_type, MultiReturnType)
          else [single_type]
        )
      else:
        rhs_types = []
        for idx, e in enumerate(node.exprs):
          self.expected_type = (
            target_types[idx] if idx < len(target_types) else None
          )
          rhs_types.append(self.visit(e))
    finally:
      self.expected_type = old_expected

    if len(rhs_types) != len(target_types):
      self.error(
        f"Cannot assign {len(rhs_types)} value(s) to {len(target_types)} "
        "target(s).",
        node=node,
      )
      return

    rhs_had_errors = len(self.errors) > pre_rhs_errors

    for i, (target, target_type, expr_type) in enumerate(
      zip(node.targets, target_types, rhs_types, strict=False)
    ):
      expr_node = node.exprs[0] if len(node.exprs) == 1 else node.exprs[i]
      if self._is_type_expression(expr_node):
        self.error(
          f"Cannot use type '{expr_type}' as a runtime value.",
          node=expr_node,
        )
      elif not rhs_had_errors and (
        is_void_type(expr_type)
        or self._is_void_call_result(expr_node, expr_type)
      ):
        if isinstance(expr_node, CallNode):
          self.error(
            "Cannot assign void result of function call to target.",
            node=node,
          )
        else:
          self.error(
            "Cannot assign 'void' value to target.",
            node=node,
          )
      elif not expr_type.is_compatible(target_type):
        self.error(
          f"Cannot assign type '{expr_type}' to target of type "
          f"'{target_type}'.",
          node=node,
        )
      if node.op == "+=" and isinstance(target_type, StringType):
        self.context.string_concats.add(node)
      elif node.op in ("+=", "-=", "*=", "/=", "%=") and not (
        isinstance(target_type, PrimitiveType)
        and target_type.name in ("int", "float")
      ):
        self.error(
          f"Arithmetic operator '{node.op}' requires numeric types"
          + (" (or 'String' for '+=')" if node.op == "+=" else "")
          + f", got '{target_type}'.",
          node=node,
        )
      self._check_value_ownership_transfer(expr_node, expr_type, node=node)
      self._update_assignment_target(target, target_type, expr_node, node)

  def visit_ExprStmtNode(self, node: ExprStmtNode) -> None:
    from sapphire.semantics.lints import check_discarded_optional

    expr_type = self.visit(node.expr)
    check_discarded_optional(self, node, expr_type)

  def _mark_rvo_return_moved(
    self, expr_node: ASTNode | None, expr_type: Type
  ) -> None:
    """Marks local move-only/SharedRef RVO bindings moved between multi-return
    siblings.
    """
    if expr_node is None:
      return
    if expr_type.is_implicitly_copyable_type(self.symbol_table):
      return
    if isinstance(expr_node, TernaryExprNode):
      self._mark_rvo_return_moved(expr_node.true_expr, expr_type)
      self._mark_rvo_return_moved(expr_node.false_expr, expr_type)
      return
    if isinstance(expr_node, BinaryOpNode) and expr_node.op == "??":
      self._mark_rvo_return_moved(expr_node.left, expr_type)
      self._mark_rvo_return_moved(expr_node.right, expr_type)
      return
    if isinstance(expr_node, IdentifierNode) and not isinstance(
      expr_node, MoveNode
    ):
      sym = self.symbol_table.lookup(expr_node.name)
      if isinstance(sym, VariableSymbol):
        sym.is_moved = True
        self.moved_symbols.add(sym)

  def visit_ReturnNode(self, node: ReturnNode) -> None:
    """Type-checks `return` statements, ownership transfers, and escape rules.
    """
    if self.is_in_clone_init:
      self.error(
        "Cannot use 'return' inside a 'clone' initializer block.", node=node
      )
      return
    if not self.current_function:
      self.error("Return statement outside function context.", node=node)
      return

    if self.is_in_init:
      for f_name in self._get_uninitialized_init_fields():
        self.error(
          "Cannot return early from '__init__' before initializing "
          f"non-optional field '{f_name}'.",
          node=node,
        )

    expected_ret_types = self.current_function.return_types
    if len(expected_ret_types) == 1 and isinstance(
      expected_ret_types[0], CoroutineType
    ):
      if node.expressions:
        self.error(
          "Cannot return a value from a coroutine; use 'yield' or bare "
          "'return;'.",
          node=node,
        )
      return

    actual_ret_types: list[Type] = []
    if node.expressions:
      old_expected = self.expected_type
      try:
        if len(node.expressions) == 1:
          self.expected_type = (
            expected_ret_types[0] if len(expected_ret_types) == 1 else None
          )
          single_type = self.visit(node.expressions[0])
          if isinstance(single_type, MultiReturnType):
            actual_ret_types = single_type.types
          else:
            actual_ret_types = [single_type]
        else:
          for idx, e in enumerate(node.expressions):
            self.expected_type = (
              expected_ret_types[idx] if idx < len(expected_ret_types) else None
            )
            et = self.visit(e)
            actual_ret_types.append(et)
            self._mark_rvo_return_moved(e, et)
      finally:
        self.expected_type = old_expected

    if len(actual_ret_types) != len(expected_ret_types):
      if len(expected_ret_types) == 0:
        self.error(
          "Function with no return type cannot return "
          f"{len(actual_ret_types)} values.",
          node=node,
        )
      else:
        self.error(
          f"Function expected {len(expected_ret_types)} return value(s), but "
          f"return statement provided {len(actual_ret_types)} value(s).",
          node=node,
        )
      return

    for idx, (act, exp) in enumerate(
      zip(actual_ret_types, expected_ret_types, strict=False)
    ):
      ret_expr_node = (
        node.expressions[0]
        if len(node.expressions) == 1
        else node.expressions[idx]
      )
      if self._is_type_expression(ret_expr_node):
        self.error(
          f"Cannot return type '{act}' as a runtime value.",
          node=ret_expr_node,
        )
      elif not act.is_compatible(exp):
        self.error(
          f"Cannot return value of type '{act}' for return value #{idx + 1} "
          f"(expected '{exp}')."
        )
      self._check_return_ownership_transfer(ret_expr_node, act, node=node)

    for ret_expr in node.expressions:
      ArenaChecker.validate_return_escape(
        self.symbol_table,
        self.current_function_scope,
        ret_expr,
        lambda msg, n: self.error(msg, node=n),
        checker=self,
      )
      BorrowChecker.validate_stack_borrow_return_escape(
        self.symbol_table,
        self.current_function_scope,
        ret_expr,
        lambda msg, n: self.error(msg, node=n),
        checker=self,
      )

  def visit_YieldNode(self, node: YieldNode) -> None:
    """Type-checks `yield` inside `match` blocks or `Coroutine<T>` functions."""
    if self.is_in_clone_init and not self._match_stack:
      self.error(
        "Cannot use 'yield' inside a 'clone' initializer block.", node=node
      )
      return
    if self._match_stack:
      expr_nodes = node.expressions or []
      actual_types = [self.visit(e) for e in expr_nodes]
      for e_node, a_type in zip(expr_nodes, actual_types, strict=False):
        if self._is_type_expression(e_node):
          self.error(
            f"Cannot yield type '{a_type}' as a runtime value.",
            node=e_node,
          )
        self._check_value_ownership_transfer(e_node, a_type, node=node)
      ArenaChecker.record_match_yield_arena_deps(self, node)
      BorrowChecker.record_match_yield_borrows(self, node)

      if len(actual_types) == 1:
        self._match_stack[-1].append(actual_types[0])
      elif len(actual_types) > 1:
        self._match_stack[-1].append(MultiReturnType(actual_types))
      else:
        self._match_stack[-1].append(NoneType())
      return

    if not self.current_function:
      self.error(
        "Yield statement outside coroutine or match context.", node=node
      )
      return

    expected_ret_types = self.current_function.return_types
    coro_type = (
      expected_ret_types[0]
      if len(expected_ret_types) == 1
      and isinstance(expected_ret_types[0], CoroutineType)
      else None
    )
    if not coro_type:
      ret_desc = expected_ret_types[0] if expected_ret_types else "void"
      self.error(
        f"Cannot yield in a function with return type '{ret_desc}' (expected "
        "Coroutine).",
        node=node,
      )
      return

    # Coroutines suspend their stack frame across `yield`, so move-only RAII
    # values cannot stay live and yielded values cannot carry local borrows.
    self.context.coroutine_yields.add(node)
    self._check_raii_live_across_yield(node)

    expected_yield = coro_type.yield_type
    expr_nodes = node.expressions or (
      [node.expr] if node.expr is not None else []
    )
    actual_types = [self.visit(e) for e in expr_nodes]
    for e_node, a_type in zip(expr_nodes, actual_types, strict=False):
      if self._is_type_expression(e_node):
        self.error(
          f"Cannot yield type '{a_type}' as a runtime value.",
          node=e_node,
        )
      self._check_value_ownership_transfer(e_node, a_type, node=node)
      BorrowChecker.validate_stack_borrow_return_escape(
        self.symbol_table,
        self.current_function_scope,
        e_node,
        lambda msg, n: self.error(msg, node=n),
        checker=self,
      )

    if isinstance(expected_yield, NoneType):
      if len(actual_types) > 1:
        self.error(
          f"Cannot yield {len(actual_types)} values in Coroutine<void>; use "
          "bare 'yield;'.",
          node=node,
        )
      elif len(actual_types) == 1:
        act = actual_types[0]
        if not is_void_or_none_return(act):
          self.error(
            f"Cannot yield value of type '{act}' in Coroutine<void>; use bare "
            "'yield;'.",
            node=node,
          )
    else:
      if not actual_types:
        self.error(
          f"Must yield a value of type '{expected_yield}' in "
          f"Coroutine<{expected_yield}>.",
          node=node,
        )
      elif len(actual_types) == 1:
        act = actual_types[0]
        if not act.is_compatible(expected_yield):
          self.error(
            f"Cannot yield value of type '{act}' in "
            f"Coroutine<{expected_yield}> (expected '{expected_yield}').",
            node=node,
          )
      else:
        self.error(
          f"Cannot yield multiple values in Coroutine<{expected_yield}>.",
          node=node,
        )

  def _check_raii_live_across_yield(self, node: YieldNode) -> None:
    """Rejects live move-only RAII bindings across a coroutine `yield`."""
    curr_scope = self.symbol_table.current_scope
    while curr_scope is not None:
      for sym in curr_scope.symbols.values():
        if (
          isinstance(sym, VariableSymbol)
          and not sym.is_moved
          and sym not in self.moved_symbols
          and sym not in self.uninitialized_symbols
          and not (sym.is_parameter and sym.name != "self")
          # Inside a trait default method body, `self` is typed as the
          # trait placeholder rather than a concrete struct; move-only
          # implementors are rejected when checking `impl Trait for Struct`.
          and not (
            sym.is_parameter
            and sym.name == "self"
            and isinstance(sym.symbol_type, TraitType)
          )
          and sym.symbol_type
          and sym.symbol_type.is_move_only_type(self.symbol_table)
        ):
          if sym.is_parameter:
            yield_hint = (
              f"Parameter '{sym.name}' is borrowed for the whole coroutine "
              "and cannot be held across 'yield'. Extract the needed data "
              "before starting the coroutine, or pass a non-RAII value or "
              "'SharedRef<T>'."
            )
          else:
            yield_hint = (
              f"Wrap '{sym.name}' in an inner '{{ ... }}' block so its "
              "destructor runs before 'yield', or move it out before "
              "suspending."
            )
          self.error(
            f"Variable '{sym.name}' of move-only RAII type "
            f"'{sym.symbol_type}' cannot remain live across 'yield'.",
            node=node,
            code="E_INVALID_COROUTINE",
            hint=yield_hint,
          )
      if curr_scope is self.current_function_scope:
        break
      curr_scope = curr_scope.parent
