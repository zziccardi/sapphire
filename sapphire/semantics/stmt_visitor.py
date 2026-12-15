"""Statement AST visitor methods for TypeChecker."""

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
from sapphire.semantics.control_flow_visitor import ControlFlowVisitorMixin
from sapphire.semantics.declaration_pass import DeclarationPass
from sapphire.semantics.symbol_table import (
  ArenaType,
  ArrayType,
  CoroutineType,
  ErrorType,
  FrozenLvalue,
  MapType,
  MultiReturnType,
  NoneType,
  OptionalType,
  PrimitiveType,
  RefType,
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


class StmtVisitorMixin(ControlFlowVisitorMixin):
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
      sym = VariableSymbol(name, v_type, node.is_mutable)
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

  def visit_VarDeclNode(self, node: VarDeclNode) -> None:
    """Type-checks `let` and `var` declarations (including multi-value
    unpacking).
    """
    if node.annotations:
      DeclarationPass.validate_annotations(self, node.annotations, node=node)
    if any(a.name == "extern" for a in node.annotations):
      return

    for name in node.names:
      if name == "_":
        continue
      existing = self.symbol_table.lookup_current_scope(name)
      if existing and not (
        isinstance(existing, VariableSymbol) and existing.from_declare_globals
      ):
        self.error(f"Identifier '{name}' is already defined in this scope.")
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
          if idx < len(node.val_types) and node.val_types[idx]:
            self.expected_type = self._resolve_type_node(node.val_types[idx])
          else:
            self.expected_type = None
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

    for i, (name, val_type_node, expr_type) in enumerate(
      zip(node.names, node.val_types, rhs_types, strict=False)
    ):
      expr_node = node.exprs[0] if len(node.exprs) == 1 else node.exprs[i]
      is_type_expr = self._is_type_expression(expr_node)
      declared_val_type: Type | None = None
      if val_type_node:
        declared_val_type = self._resolve_type_node(val_type_node)

      if declared_val_type is not None and is_void_type(declared_val_type):
        self.error(
          f"Cannot declare variable '{name}' with type 'void'.",
          node=node,
        )
        var_type: Type = ErrorType()
      elif is_type_expr and (node.is_mutable or val_type_node is not None):
        self.error(
          f"Cannot use type '{expr_type}' as a runtime value.",
          node=expr_node,
        )
        var_type = (
          declared_val_type if declared_val_type is not None else ErrorType()
        )
      elif not rhs_had_errors and (
        is_void_type(expr_type)
        or self._is_void_call_result(expr_node, expr_type)
      ):
        if isinstance(expr_node, CallNode):
          self.error(
            f"Cannot assign void result of function call to variable '{name}'.",
            node=node,
          )
        else:
          self.error(
            f"Cannot assign 'void' value to variable '{name}'.",
            node=node,
          )
        var_type = (
          declared_val_type if declared_val_type is not None else ErrorType()
        )
      elif declared_val_type is not None:
        val_type = declared_val_type
        if not expr_type.is_compatible(val_type):
          self.error(
            f"Cannot assign expression of type '{expr_type}' to variable "
            f"'{name}' of type '{val_type}'.",
            node=node,
          )
        var_type = val_type
        if (
          isinstance(var_type, ArrayType)
          and isinstance(expr_type, ArrayType)
          and expr_type.size is not None
          and var_type.size is None
        ):
          var_type = ArrayType(
            var_type.element_type, size=expr_type.size, is_fixed_size=False
          )
      else:
        if isinstance(expr_type, NoneType) or (
          isinstance(expr_type, PrimitiveType) and expr_type.name == "none"
        ):
          self.error(
            f"Cannot infer type of '{name}' from 'none' alone. Specify an "
            "optional type annotation.",
            node=node,
          )
          var_type = OptionalType(PrimitiveType("none"))
        else:
          var_type = expr_type

      if name == "_":
        if (
          expr_type.is_move_only_type(self.symbol_table)
          or isinstance(expr_node, MoveNode)
          or ArenaChecker.get_lvalue_path(self.symbol_table, expr_node) is None
        ):
          self._check_value_ownership_transfer(expr_node, expr_type, node=node)
        continue

      prev_sym = self.symbol_table.lookup_current_scope(name)
      sym = VariableSymbol(name, var_type, node.is_mutable)
      sym.ast_decl = node
      sym.loop_depth = self.loop_depth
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
      self.symbol_table.define(name, sym)

      self._propagate_binding_metadata(sym, expr_node, replace=False)

      is_local_borrow = False
      if (
        self.current_function is not None
        and not sym.is_type_alias
        and not isinstance(expr_node, (MoveNode, CopyNode))
        and not expr_type.is_implicitly_copyable_type(self.symbol_table)
        and not expr_type.is_move_only_type(self.symbol_table)
        and not expr_type.is_shared_ref_lvalue_type()
      ):
        lval_path = ArenaChecker.get_lvalue_path(self.symbol_table, expr_node)
        borrow_target_node: ASTNode = expr_node
        if lval_path is None:
          container_get_info = self._resolve_container_get_unwrap(expr_node)
          if container_get_info is not None:
            lval_path = container_get_info[0]
            borrow_target_node = container_get_info[1]
        if lval_path is not None:
          is_local_borrow = True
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
              reason = describe_invariance_mismatch(
                expr_type, declared_val_type
              )
              suffix = f" ({reason})" if reason else ""
              self.error(
                f"Cannot mutably borrow expression of type '{expr_type}' as "
                f"'var {name}: {declared_val_type}'{suffix}.",
                node=node,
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

      if not is_local_borrow and not sym.is_type_alias:
        self._check_value_ownership_transfer(expr_node, expr_type, node=node)
      ArenaChecker.validate_arena_escape(
        self.symbol_table,
        sym,
        expr_node,
        lambda msg: self.error(msg, node=node),
        checker=self,
      )
      ArenaChecker.validate_stack_borrow_escape(
        self.symbol_table,
        sym,
        expr_node,
        lambda msg: self.error(msg, node=node),
        checker=self,
      )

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
    lval = ArenaChecker.get_lvalue_path(self.symbol_table, expr_node)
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

    mut_caps = set()
    read_caps = set()
    cap_types: dict[str, Type] | None = None
    if isinstance(expr_node, LambdaNode):
      caps = self.context.get_closure_captures(expr_node)
      if caps is not None:
        mut_caps = set(caps.mutated)
        read_caps = set(caps.read)
        cap_types = dict(caps.captured_types)
    elif isinstance(expr_node, (IdentifierNode, MoveNode)):
      src_sym = self.symbol_table.lookup(expr_node.name)
      if isinstance(src_sym, VariableSymbol):
        mut_caps = set(src_sym.closure_mutated_captures)
        read_caps = set(src_sym.closure_read_captures)
        if src_sym.closure_captured_types is not None:
          cap_types = dict(src_sym.closure_captured_types)
    if replace:
      target_sym.closure_mutated_captures = mut_caps
      target_sym.closure_read_captures = read_caps
      target_sym.closure_captured_types = cap_types
    else:
      target_sym.closure_mutated_captures.update(mut_caps)
      target_sym.closure_read_captures.update(read_caps)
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
        ArenaChecker.validate_stack_borrow_escape(
          self.symbol_table,
          target_sym,
          expr_node,
          lambda msg: self.error(msg, node=node),
          checker=self,
        )
        # Reassigning an Arena or Arena-owning container/optional bumps its
        # generation, invalidating prior local deps (FP-10, FP-17).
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
        ArenaChecker.validate_container_mutation(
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
        ArenaChecker.validate_container_mutation(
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

    if self.is_in_init and isinstance(target, MemberAccessNode):
      if (
        isinstance(target.receiver, IdentifierNode)
        and target.receiver.name == "self"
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
      elif node.op in ("+=", "-=", "*=", "/=", "%="):
        if not (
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

  def _has_optional_chaining(self, expr: ASTNode) -> bool:
    """Returns True if any segment in a member/index chain uses `?.`."""
    curr: ASTNode | None = expr
    while curr is not None:
      if isinstance(curr, MemberAccessNode):
        if curr.is_optional:
          return True
        curr = curr.receiver
      elif isinstance(curr, IndexExprNode):
        curr = curr.array
      else:
        break
    return False

  def _check_member_lvalue(self, node: MemberAccessNode) -> Type:
    """Validates mutability and encapsulation for a struct field lvalue."""
    if isinstance(node.receiver, MoveNode):
      self.error(
        f"Cannot access member '{node.member}' on moved variable "
        f"'{node.receiver.name}'.",
        node=node,
      )
      return PrimitiveType("none")

    if node.is_optional or self._has_optional_chaining(node.receiver):
      self.error(
        "Cannot assign through optional chaining '?.'; unwrap the optional "
        "with 'if var' or 'guard var' first.",
        node=node,
      )
      return ErrorType()

    if (
      self.is_in_init
      and isinstance(node.receiver, IdentifierNode)
      and node.receiver.name == "self"
    ):
      old_allow = self._allow_uninit_self_receiver
      self._allow_uninit_self_receiver = True
      try:
        receiver_type = self.visit(node.receiver)
      finally:
        self._allow_uninit_self_receiver = old_allow
    else:
      receiver_type = self.visit(node.receiver)
    if self.has_shared_ref_base(node.receiver):
      self.error(
        "Cannot mutate through deeply immutable 'SharedRef'.", node=node
      )
      return PrimitiveType("none")
    if isinstance(receiver_type, RefType):
      receiver_type = receiver_type.inner_type

    if not isinstance(receiver_type, StructType):
      self.error("Property access target is not a struct.", node=node)
      return PrimitiveType("none")

    if node.member == "__proto__":
      self.error(
        "Cannot assign to read-only '__proto__' property.",
        node=node,
      )
      return ErrorType()

    if (
      receiver_type.get_static_field(node.member, self.symbol_table)
      is not None
    ):
      self.error(
        f"Cannot assign to immutable static field '{node.member}' on struct "
        f"'{receiver_type.name}'.",
        node=node,
      )
      return PrimitiveType("none")

    field = receiver_type.fields.get(node.member)
    if not field:
      self.error(
        f"Struct '{receiver_type.name}' has no field '{node.member}'.",
        node=node,
      )
      return PrimitiveType("none")

    # Imported structs with `__init__` enforce encapsulation outside their
    # module across both direct and nested field assignments.
    encap = self._find_encapsulated_field_in_chain(node)
    if encap is not None:
      self._emit_encapsulation_error(encap[0], encap[1], node)
      return field.field_type

    # Inside `__init__` or `clone` blocks, `self` fields are assignable even if
    # `let`.
    is_direct_self = (
      isinstance(node.receiver, IdentifierNode) and node.receiver.name == "self"
    )
    if not field.is_mutable:
      if not ((self.is_in_init or self.is_in_clone_init) and is_direct_self):
        self.error(
          f"Cannot assign to constant field '{node.member}' of "
          f"'{receiver_type.name}'.",
          node=node,
        )

    immut = BorrowChecker.find_immutable_target_in_chain(self, node.receiver)
    if immut is not None:
      immut_field, immut_struct = immut
      self.error(
        f"Cannot assign to field '{node.member}' through constant field "
        f"'{immut_field}' of '{immut_struct}'.",
        node=node,
      )
    else:
      lval = ArenaChecker.get_lvalue_path(self.symbol_table, node.receiver)
      if lval is None:
        self.error(
          f"Cannot assign to field '{node.member}' on non-lvalue expression.",
          node=node,
        )
      else:
        root_name = lval[0]
        if root_name == "self":
          self_sym = self.symbol_table.lookup("self")
          if isinstance(self_sym, VariableSymbol) and not self_sym.is_mutable:
            self.error(
              f"Cannot mutate field '{node.member}' within an immutable "
              "method. Declare the method with 'var func' to allow mutation "
              "of 'self'.",
              node=node,
            )
        else:
          root_sym = BorrowChecker.lookup_lvalue_root_symbol(
            self.symbol_table, root_name
          )
          if isinstance(root_sym, VariableSymbol) and not root_sym.is_mutable:
            kind = (
              "Ref " if isinstance(root_sym.symbol_type, RefType) else "struct "
            )
            self.error(
              f"Cannot mutate field '{node.member}' of constant {kind}"
              f"variable '{root_name}'.",
              node=node,
            )

    return field.field_type

  def _check_index_lvalue(self, node: IndexExprNode) -> Type:
    """Validates mutability and index types for an Array or Map subscript
    lvalue.
    """
    if self._has_optional_chaining(node.array):
      self.error(
        "Cannot assign through optional chaining '?.'; unwrap the optional "
        "with 'if var' or 'guard var' first.",
        node=node,
      )
      return ErrorType()

    container_type = self.visit(node.array)
    if self.has_shared_ref_base(node.array):
      self.error(
        "Cannot mutate through deeply immutable 'SharedRef'.", node=node
      )
      return PrimitiveType("none")
    if isinstance(container_type, RefType):
      container_type = container_type.inner_type

    if isinstance(container_type, (ArrayType, MapType)):
      is_array = isinstance(container_type, ArrayType)
      encap = self._find_encapsulated_field_in_chain(node.array)
      if encap is not None:
        self._emit_encapsulation_error(encap[0], encap[1], node)
      immut = BorrowChecker.find_immutable_target_in_chain(self, node.array)
      if immut is not None:
        immut_field, immut_struct = immut
        noun = "index" if is_array else "key"
        self.error(
          f"Cannot assign to {noun} through constant field "
          f"'{immut_field}' of '{immut_struct}'.",
          node=node,
        )
      else:
        lval = ArenaChecker.get_lvalue_path(self.symbol_table, node.array)
        if lval is None:
          noun = "index" if is_array else "key"
          self.error(
            f"Cannot assign to {noun} of non-lvalue expression.",
            node=node,
          )
        else:
          root_name = lval[0]
          root_sym = BorrowChecker.lookup_lvalue_root_symbol(
            self.symbol_table, root_name
          )
          if isinstance(root_sym, VariableSymbol) and not root_sym.is_mutable:
            if root_name == "self":
              self.error(
                "Cannot mutate collection element within an immutable method. "
                "Declare the method with 'var func' to allow mutation of "
                "'self'.",
                node=node,
              )
            else:
              noun = "index" if is_array else "key"
              default_kind = "array " if is_array else "map "
              kind = (
                "Ref "
                if isinstance(root_sym.symbol_type, RefType)
                else default_kind
              )
              self.error(
                f"Cannot assign to {noun} of constant {kind}'{root_name}'.",
                node=node,
              )

      index_type = self.visit(node.index)
      if is_array:
        if index_type != PrimitiveType("int"):
          self.error("Array index must be of type 'int'.", node=node)
        self._check_array_bounds(node, container_type)
        return container_type.element_type
      if not index_type.is_compatible(container_type.key_type):
        self.error(
          f"Map index type '{index_type}' is not compatible with key type "
          f"'{container_type.key_type}'.",
          node=node.index,
        )
      return container_type.value_type

    self.error("Cannot index non-array type.", node=node)
    return PrimitiveType("none")

  def _check_lvalue(
    self, node: ASTNode, assign_node: ASTNode | None = None
  ) -> Type:
    """Checks that an AST node is a mutable lvalue and returns its resolved
    type.
    """
    res = ArenaChecker.get_lvalue_path(self.symbol_table, node)
    if res:
      root_name, field_path = res
      prev_rhs_assign = self._rhs_last_use_assign_node
      if assign_node is not None:
        self._rhs_last_use_assign_node = assign_node
      try:
        frozen = self.get_frozen_lvalue(root_name, field_path)
      finally:
        self._rhs_last_use_assign_node = prev_rhs_assign
      if frozen is not None:
        self.error(
          f"Cannot mutate or reassign '{root_name}' while it is frozen "
          f"({frozen.reason}).",
          node=node,
          code="E_FROZEN_LVALUE",
          hint=self.format_frozen_lvalue_hint(frozen),
          related=self.build_frozen_lvalue_related(frozen),
        )

    if isinstance(node, IdentifierNode):
      if node.name == "self":
        self.error(
          "Cannot reassign 'self' directly; mutate fields on 'self' instead.",
          node=node,
        )
        sym = self.symbol_table.lookup("self")
        return sym.symbol_type if sym else PrimitiveType("none")
      sym = self.symbol_table.lookup(node.name)
      if not sym:
        self.error(f"Undefined identifier '{node.name}'.", node=node)
        return PrimitiveType("none")
      if not isinstance(sym, VariableSymbol):
        self.error(
          f"Identifier '{node.name}' is not a mutable variable.", node=node
        )
        return sym.symbol_type
      if sym.is_borrowed_local:
        self.error(
          f"Cannot reassign borrowed local variable '{node.name}'; mutate "
          f"fields on '{node.name}' or assign to the source directly.",
          node=node,
        )
        return sym.symbol_type
      if sym.is_parameter and isinstance(sym.symbol_type, TraitType):
        self.error(
          f"Cannot reassign 'var' trait parameter '{node.name}' directly; "
          "invoke mutating trait methods on it instead.",
          node=node,
        )
        return sym.symbol_type
      if not sym.is_mutable:
        self.error(
          f"Cannot assign to constant variable '{node.name}'.", node=node
        )
      return sym.symbol_type

    if isinstance(node, MemberAccessNode):
      return self._check_member_lvalue(node)

    if isinstance(node, IndexExprNode):
      return self._check_index_lvalue(node)

    self.error("Invalid assignment target (not an lvalue).", node=node)
    return PrimitiveType("none")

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
      ArenaChecker.validate_stack_borrow_return_escape(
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

    self.context.coroutine_yields.add(node)
    # Move-only RAII bindings cannot remain live across a coroutine suspension.
    curr_scope = self.symbol_table.current_scope
    while curr_scope is not None:
      for sym in curr_scope.symbols.values():
        if (
          isinstance(sym, VariableSymbol)
          and not sym.is_moved
          and sym not in self.moved_symbols
          and sym not in self.uninitialized_symbols
        ):
          if sym.symbol_type and sym.symbol_type.is_move_only_type(
            self.symbol_table
          ):
            self.error(
              f"Variable '{sym.name}' of move-only RAII type "
              f"'{sym.symbol_type}' cannot remain live across 'yield'.",
              node=node,
              hint=(
                f"Wrap '{sym.name}' in an inner '{{ ... }}' block so its "
                "destructor runs before 'yield', or move it out before "
                "suspending."
              ),
            )
      if curr_scope is self.current_function_scope:
        break
      curr_scope = curr_scope.parent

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
      ArenaChecker.validate_stack_borrow_return_escape(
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
