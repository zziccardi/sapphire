"""Control-flow AST visitor methods for TypeChecker (if, guard, match, loops).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sapphire.parser.ast import (
  ASTNode,
  BlockNode,
  BreakNode,
  ContinueNode,
  ForNode,
  HeaderBindingNode,
  IdentifierNode,
  IfNode,
  IndexExprNode,
  MemberAccessNode,
  MoveNode,
  TypeNode,
  WhileNode,
)
from sapphire.semantics.arena_checker import ArenaChecker
from sapphire.semantics.borrow_checker import BorrowChecker
from sapphire.semantics.collection_checker import CollectionChecker
from sapphire.semantics.lints import (
  check_for_keys_values_allocation,
  check_if_contains_access,
)
from sapphire.semantics.symbol_table import (
  ArrayType,
  FrozenLvalue,
  MapType,
  MultiReturnType,
  OptionalType,
  PrimitiveType,
  RangeType,
  Type,
  VariableSymbol,
)

if TYPE_CHECKING:
  from sapphire.semantics.type_checker import TypeChecker as _TypeCheckerBase
else:
  _TypeCheckerBase = object


from sapphire.semantics.match_visitor import MatchVisitorMixin
from sapphire.semantics.nll_unwrap_visitor import NllUnwrapMixin


class ControlFlowVisitorMixin(MatchVisitorMixin, NllUnwrapMixin):
  """Provides AST visitor methods for branches, pattern matching, and loops."""

  def _bind_header_binding(
    self,
    binding: HeaderBindingNode,
    owner_node: ASTNode,
    freeze_label: str,
    non_optional_msg: str,
  ) -> list[tuple[str, FrozenLvalue]]:
    """Resolves and defines a `let`/`var` or `?=` header binding for
    `if`/`guard`.
    """
    let_names = binding.let_names or [binding.let_name]
    raw_type_nodes = getattr(binding, "type_nodes", None)
    if isinstance(raw_type_nodes, list):
      type_nodes: list[TypeNode | None] = raw_type_nodes
    else:
      single_tn = getattr(binding, "type_node", None)
      type_nodes = [single_tn if isinstance(single_tn, TypeNode) else None]

    resolved_first_type: Type | None = None
    old_expected = self.expected_type
    if (
      len(let_names) == 1
      and not binding.is_unwrap
      and type_nodes
      and type_nodes[0] is not None
    ):
      resolved_first_type = self._resolve_type_node(type_nodes[0])
      self.expected_type = resolved_first_type
    try:
      expr_type = self.visit(binding.expr)
    finally:
      self.expected_type = old_expected

    unwrapped_type: Type = expr_type
    is_borrowed_unwrap = False
    container_get_info = None
    readonly_view_path: tuple[str, list[str]] | None = None
    if binding.is_unwrap:
      if not isinstance(expr_type, OptionalType):
        self.error(non_optional_msg.format(expr_t=expr_type), node=binding.expr)
        unwrapped_type = expr_type
      else:
        unwrapped_type = expr_type.base_type
      container_get_info = self._resolve_container_get_unwrap(binding.expr)
      if container_get_info is None:
        readonly_view_path = self._resolve_readonly_container_view_unwrap(
          binding.expr
        )
      # Borrowing an lvalue or container view via `if let`/`if var` avoids
      # moving the source and prevents stealing move-only elements (SEM-4).
      if (
        (
          isinstance(
            binding.expr, (IdentifierNode, MemberAccessNode, IndexExprNode)
          )
          and not isinstance(binding.expr, MoveNode)
        )
        or container_get_info is not None
        or readonly_view_path is not None
        or CollectionChecker.is_borrowed_collection_view(self, binding.expr)
      ):
        is_borrowed_unwrap = True
    if not binding.is_unwrap:
      unwrapped_type = expr_type
      transfer_type = (
        expr_type.element_type
        if len(let_names) > 1 and isinstance(expr_type, ArrayType)
        else expr_type
      )
      self._check_value_ownership_transfer(
        binding.expr, transfer_type, node=binding.expr
      )

    self.node_types[binding] = unwrapped_type
    unpack_failed = False
    unpacked_count: int | None = None
    if len(let_names) > 1:
      if isinstance(unwrapped_type, MultiReturnType):
        if len(unwrapped_type.types) != len(let_names):
          self.error(
            f"Cannot unpack {len(unwrapped_type.types)} value(s) into "
            f"{len(let_names)} variable(s).",
            node=binding,
          )
          unpacked_count = len(unwrapped_type.types)
          names_and_types = [
            (
              name,
              unwrapped_type.types[i]
              if i < len(unwrapped_type.types)
              else PrimitiveType("none"),
            )
            for i, name in enumerate(let_names)
          ]
        else:
          names_and_types = list(
            zip(let_names, unwrapped_type.types, strict=False)
          )
      elif isinstance(unwrapped_type, ArrayType):
        names_and_types = [
          (name, unwrapped_type.element_type) for name in let_names
        ]
      else:
        self.error(
          f"Cannot unpack single value of type '{unwrapped_type}' into "
          f"{len(let_names)} variable(s).",
          node=binding,
        )
        unpack_failed = True
        names_and_types = [(name, unwrapped_type) for name in let_names]
    else:
      names_and_types = [(binding.let_name, unwrapped_type)]

    validated_names_and_types: list[tuple[str, Type]] = []
    for i, (name, b_type) in enumerate(names_and_types):
      t_node = type_nodes[i] if i < len(type_nodes) else None
      if t_node is not None:
        if i == 0 and resolved_first_type is not None:
          declared_type = resolved_first_type
        else:
          declared_type = self._resolve_type_node(t_node)
        has_valid_inferred = not unpack_failed and (
          unpacked_count is None or i < unpacked_count
        )
        if has_valid_inferred and not b_type.is_compatible(declared_type):
          err_node: ASTNode = (
            t_node if isinstance(t_node.start_line, int) else binding
          )
          self.error(
            f"Cannot assign expression of type '{b_type}' to variable "
            f"'{name}' of type '{declared_type}'.",
            node=err_node,
            code="E_TYPE_MISMATCH",
          )
        resolved_type = declared_type
        if (
          isinstance(resolved_type, ArrayType)
          and isinstance(b_type, ArrayType)
          and b_type.size is not None
          and resolved_type.size is None
        ):
          resolved_type = ArrayType(
            resolved_type.element_type,
            size=b_type.size,
            is_fixed_size=False,
          )
        validated_names_and_types.append((name, resolved_type))
      else:
        validated_names_and_types.append((name, b_type))
    names_and_types = validated_names_and_types
    if len(names_and_types) == 1:
      self.node_types[binding] = names_and_types[0][1]

    bound_names = [name for name, _ in names_and_types]
    self.context.bound_names[binding] = bound_names
    src_root_sym: VariableSymbol | None = None
    src_path: tuple[str, list[str]] | None = None
    if is_borrowed_unwrap:
      src_path = ArenaChecker.get_lvalue_path(self.symbol_table, binding.expr)
      if src_path is None and container_get_info is not None:
        src_path = container_get_info[0]
      if src_path is None and readonly_view_path is not None:
        src_path = readonly_view_path
      if src_path is not None:
        looked_up = BorrowChecker.lookup_lvalue_root_symbol(
          self.symbol_table, src_path[0]
        )
        if isinstance(looked_up, VariableSymbol):
          src_root_sym = looked_up
        if not binding.is_mutable:
          freeze_reason = self.get_frozen_lvalue_reason(
            src_path[0], src_path[1], require_write=False
          )
          if freeze_reason is not None:
            self.error(
              f"Cannot borrow '{src_path[0]}' while it is frozen by "
              f"{freeze_reason} (mutable aliasing violation).",
              node=binding.expr,
            )
    for name, b_type in names_and_types:
      sym = VariableSymbol(name, b_type, is_mutable=binding.is_mutable)
      sym.is_borrowed_unwrap = is_borrowed_unwrap
      if src_root_sym is not None and src_path is not None:
        sym.borrow_source_symbol = src_root_sym
        sym.borrow_source_path = list(src_path[1])
        sym.arena_owner_symbol = ArenaChecker._follow_arena_owner(src_root_sym)
        if binding.is_unwrap and src_root_sym.is_borrowed_local:
          sym.is_borrowed_local = True
      sym.ast_decl = binding
      self.symbol_table.define(name, sym)
      if isinstance(binding.binding_types, dict):
        binding.binding_types[name] = b_type
      ArenaChecker.validate_arena_escape(
        self.symbol_table,
        sym,
        binding.expr,
        lambda msg: self.error(msg, node=owner_node),
        checker=self,
      )
      ArenaChecker.validate_stack_borrow_escape(
        self.symbol_table,
        sym,
        binding.expr,
        lambda msg: self.error(msg, node=owner_node),
        checker=self,
      )

    return self._register_unwrap_binding_freeze(
      binding, freeze_label, names_and_types
    )

  def _visit_if_else_branch(
    self,
    node: IfNode,
    pre_branch_moved: set[VariableSymbol],
    pre_uninit: set[VariableSymbol],
    pre_init_fields: set[str],
    then_moved: set[VariableSymbol] | None = None,
    then_uninit: set[VariableSymbol] | None = None,
    then_init_fields: set[str] | None = None,
    pre_arena: dict[VariableSymbol, Any] | None = None,
    then_arena: dict[VariableSymbol, Any] | None = None,
    pre_init_assigned_arenas: set[str] | None = None,
    pre_init_used_arenas: set[str] | None = None,
  ) -> None:
    """Visits an `else` branch with `if var` freezes cleared and merges branch
    states.
    """
    if then_moved is None:
      then_moved = set(self.moved_symbols)
    if then_uninit is None:
      then_uninit = set(self.uninitialized_symbols)
    if then_init_fields is None:
      then_init_fields = set(self.initialized_fields)
    if then_arena is None:
      then_arena = self._snapshot_arena_state()
    then_assigned_arenas = set(self._init_assigned_arena_fields)
    then_used_arenas = set(self._init_used_arena_fields)
    then_term = (
      self._block_terminates(node.then_block)
      if isinstance(node.then_block, BlockNode)
      else (
        self._statement_terminates(node.then_block)
        if node.then_block is not None
        else False
      )
    )
    if node.else_block:
      saved_frozen = list(self.symbol_table.current_scope.frozen_lvalues)
      # `if var` / `if let` unwrap only freezes the source in the `then` branch.
      self.symbol_table.current_scope.frozen_lvalues = [
        f for f in saved_frozen if f.kind not in ("if_var", "if_let")
      ]
      self._restore_moved_symbols(pre_branch_moved)
      self.uninitialized_symbols = set(pre_uninit)
      self.initialized_fields = set(pre_init_fields)
      if pre_init_assigned_arenas is not None:
        self._init_assigned_arena_fields = set(pre_init_assigned_arenas)
      if pre_init_used_arenas is not None:
        self._init_used_arena_fields = set(pre_init_used_arenas)
      if pre_arena is not None:
        self._restore_arena_state(pre_arena)
      self.visit(node.else_block)
      else_moved = set(self.moved_symbols)
      else_uninit = set(self.uninitialized_symbols)
      else_init_fields = set(self.initialized_fields)
      else_assigned_arenas = set(self._init_assigned_arena_fields)
      else_used_arenas = set(self._init_used_arena_fields)
      else_arena = self._snapshot_arena_state()
      else_term = (
        self._statement_terminates(node.else_block)
        if isinstance(node.else_block, ASTNode)
        else self._block_terminates(node.else_block)
      )
      self.symbol_table.current_scope.frozen_lvalues = saved_frozen

      if then_term and not else_term:
        self._restore_moved_symbols(else_moved)
        self.uninitialized_symbols = else_uninit
        self.initialized_fields = else_init_fields
        self._init_assigned_arena_fields = else_assigned_arenas
        self._init_used_arena_fields = else_used_arenas
        self._restore_arena_state(else_arena)
      elif else_term and not then_term:
        self._restore_moved_symbols(then_moved)
        self.uninitialized_symbols = then_uninit
        self.initialized_fields = then_init_fields
        self._init_assigned_arena_fields = then_assigned_arenas
        self._init_used_arena_fields = then_used_arenas
        self._restore_arena_state(then_arena)
      elif then_term and else_term:
        self._restore_moved_symbols(then_moved | else_moved)
        self.uninitialized_symbols = then_uninit | else_uninit
        self.initialized_fields = then_init_fields & else_init_fields
        self._init_assigned_arena_fields = (
          then_assigned_arenas | else_assigned_arenas
        )
        self._init_used_arena_fields = then_used_arenas | else_used_arenas
        if pre_arena is not None:
          self._restore_arena_state(pre_arena)
      else:
        self._restore_moved_symbols(then_moved | else_moved)
        self.uninitialized_symbols = then_uninit | else_uninit
        self.initialized_fields = then_init_fields & else_init_fields
        self._init_assigned_arena_fields = (
          then_assigned_arenas | else_assigned_arenas
        )
        self._init_used_arena_fields = then_used_arenas | else_used_arenas
        self._merge_arena_states([then_arena, else_arena])
    else:
      if then_term:
        self._restore_moved_symbols(pre_branch_moved)
        if pre_init_assigned_arenas is not None:
          self._init_assigned_arena_fields = set(pre_init_assigned_arenas)
        if pre_init_used_arenas is not None:
          self._init_used_arena_fields = set(pre_init_used_arenas)
        if pre_arena is not None:
          self._restore_arena_state(pre_arena)
      else:
        self._restore_moved_symbols(then_moved)
        if pre_init_assigned_arenas is not None:
          self._init_assigned_arena_fields = (
            set(pre_init_assigned_arenas) | then_assigned_arenas
          )
        if pre_init_used_arenas is not None:
          self._init_used_arena_fields = (
            set(pre_init_used_arenas) | then_used_arenas
          )
        if pre_arena is not None:
          self._merge_arena_states([pre_arena, then_arena])
      self.uninitialized_symbols = set(pre_uninit)
      self.initialized_fields = set(pre_init_fields)

  def visit_IfNode(self, node: IfNode) -> None:
    """Type-checks `if` statements, optional-unwrap bindings, and NLL freezes.
    """
    if node.bindings:
      pre_branch_moved = set(self.moved_symbols)
      pre_uninit = set(self.uninitialized_symbols)
      pre_init_fields = set(self.initialized_fields)
      pre_init_assigned_arenas = set(self._init_assigned_arena_fields)
      pre_init_used_arenas = set(self._init_used_arena_fields)
      self.symbol_table.enter_scope()
      if_header_scope = self.symbol_table.current_scope
      has_unwrap = False
      unwrap_freezes: list[tuple[str, FrozenLvalue]] = []
      for binding in node.bindings:
        if binding.is_unwrap:
          has_unwrap = True
        freeze_label = (
          "active 'if var' unwrap"
          if binding.is_mutable
          else "active 'if let' unwrap"
        )
        unwrap_entries = self._bind_header_binding(
          binding,
          node,
          freeze_label,
          "Expression in optional unwrapping must resolve to an optional type.",
        )
        if unwrap_entries:
          unwrap_freezes.extend(unwrap_entries)

      if node.condition:
        cond_type = self.visit(node.condition)
        if cond_type != PrimitiveType("bool"):
          c_node = (
            node.condition
            if isinstance(node.condition.start_line, int)
            else None
          )
          self.error("If condition must resolve to 'bool'.", node=c_node)
      elif not has_unwrap:
        self.error(
          "Init-statement in 'if' must be followed by a condition unless "
          "using optional unwrapping '?='."
        )

      post_header_moved = set(self.moved_symbols)
      post_header_arena = {
        s: v
        for s, v in self._snapshot_arena_state().items()
        if s.scope_defined != if_header_scope
      }
      self._branch_depth += 1
      try:
        try:
          if unwrap_freezes and isinstance(node.then_block, BlockNode):
            if_scope = self.symbol_table.current_scope
            self.symbol_table.enter_scope()
            try:
              self._visit_stmts_with_unwrap_nll(
                node.then_block.statements,
                initial_freezes=unwrap_freezes,
                freeze_scope=if_scope,
              )
            finally:
              cur_scope = self.symbol_table.current_scope
              self._restore_moved_symbols(
                {s for s in self.moved_symbols if s.scope_defined != cur_scope}
              )
              self.symbol_table.exit_scope()
          else:
            self.visit(node.then_block)
          check_if_contains_access(self, node)
          then_moved = {
            s for s in self.moved_symbols if s.scope_defined != if_header_scope
          }
          then_uninit = {
            s
            for s in self.uninitialized_symbols
            if s.scope_defined != if_header_scope
          }
          then_init_fields = set(self.initialized_fields)
        finally:
          # Exit `if_header_scope` BEFORE visiting `else_block` so `if let`/`if
          # var`
          # bindings are strictly scoped to the `then` branch (not `else`).
          self._restore_moved_symbols(
            {
              s
              for s in self.moved_symbols
              if s.scope_defined != if_header_scope
            }
          )
          self.symbol_table.exit_scope()

        then_arena = self._snapshot_arena_state()
        else_pre_moved = {
          s for s in post_header_moved if s.scope_defined != if_header_scope
        }
        self._visit_if_else_branch(
          node,
          else_pre_moved,
          pre_uninit,
          pre_init_fields,
          then_moved=then_moved,
          then_uninit=then_uninit,
          then_init_fields=then_init_fields,
          pre_arena=post_header_arena,
          then_arena=then_arena,
          pre_init_assigned_arenas=pre_init_assigned_arenas,
          pre_init_used_arenas=pre_init_used_arenas,
        )
      finally:
        self._branch_depth -= 1
      return

    cond_type = self.visit(node.condition)
    if cond_type != PrimitiveType("bool"):
      c_node = (
        node.condition
        if node.condition is not None
        and isinstance(node.condition.start_line, int)
        else None
      )
      self.error("If condition must resolve to 'bool'.", node=c_node)

    pre_branch_moved = set(self.moved_symbols)
    pre_uninit = set(self.uninitialized_symbols)
    pre_init_fields = set(self.initialized_fields)
    pre_init_assigned_arenas = set(self._init_assigned_arena_fields)
    pre_init_used_arenas = set(self._init_used_arena_fields)
    pre_branch_arena = self._snapshot_arena_state()
    self._branch_depth += 1
    try:
      if node.then_block is not None:
        self._visit_block_with_terminating_unfreeze(node.then_block)
      check_if_contains_access(self, node)
      self._visit_if_else_branch(
        node,
        pre_branch_moved,
        pre_uninit,
        pre_init_fields,
        pre_arena=pre_branch_arena,
        pre_init_assigned_arenas=pre_init_assigned_arenas,
        pre_init_used_arenas=pre_init_used_arenas,
      )
    finally:
      self._branch_depth -= 1

  def visit_WhileNode(self, node: WhileNode) -> None:
    """Type-checks `while` loops and ensures no move-only vars are consumed
    across
    iterations.
    """
    self.loop_depth += 1
    self._branch_depth += 1
    pre_loop_moved = set(self.moved_symbols)
    pre_loop_uninit = set(self.uninitialized_symbols)
    pre_loop_init_fields = set(self.initialized_fields)
    pre_loop_arena = self._snapshot_arena_state()
    loop_outer_scope = self.symbol_table.current_scope
    loop_nodes: list[ASTNode | None] = [node.condition, node.block]
    self._loop_context_stack.append((pre_loop_moved, loop_outer_scope))
    self._loop_arena_context_stack.append(
      (pre_loop_arena, loop_outer_scope, loop_nodes)
    )
    break_moved: set[VariableSymbol] = set()
    self._loop_break_moved_stack.append(break_moved)
    break_arena_snaps: list[dict[VariableSymbol, Any]] = []
    self._loop_break_arena_snaps_stack.append(break_arena_snaps)
    body_terminates = False
    post_cond_moved: set[VariableSymbol] = set()
    try:
      cond_type = self.visit(node.condition)
      if cond_type != PrimitiveType("bool"):
        self.error("While condition must resolve to 'bool'.")
      post_cond_moved = set(self.moved_symbols)
      self.visit(node.block)
      body_terminates = isinstance(
        node.block, BlockNode
      ) and self._block_terminates(node.block)

      if not body_terminates:
        self._check_loop_arena_back_edge(
          pre_loop_arena, loop_outer_scope, loop_nodes, node
        )
        for sym in self.moved_symbols - pre_loop_moved:
          self.error(
            f"Cannot move variable '{sym.name}' inside a loop without "
            "re-assigning it before the next iteration.",
            node=sym.move_node or node,
            hint=(
              f"Reassign '{sym.name}' before the next iteration, or pass "
              f"'copy {sym.name}' if you need to reuse it across iterations."
            ),
          )
    finally:
      self._loop_context_stack.pop()
      self._loop_arena_context_stack.pop()
      popped_break_moved = self._loop_break_moved_stack.pop()
      popped_break_arena_snaps = self._loop_break_arena_snaps_stack.pop()
      # If `while` condition moves a variable and evaluates to false, the body
      # never runs to reassign it; union `post_cond_moved` into loop exit state
      # (SEM-12).
      exit_moved = set(self.moved_symbols)
      for extra_set in (post_cond_moved, popped_break_moved):
        if extra_set:
          exit_moved |= {
            s
            for s in extra_set
            if s.scope_defined is None
            or ArenaChecker.is_descendant_scope(
              loop_outer_scope, s.scope_defined
            )
          }
      self._restore_moved_symbols(exit_moved)
      post_loop_arena = self._snapshot_arena_state()
      exit_snaps = [pre_loop_arena]
      if not body_terminates:
        exit_snaps.append(post_loop_arena)
      exit_snaps.extend(popped_break_arena_snaps)
      self._merge_arena_states(exit_snaps)
      self._branch_depth -= 1
      self.loop_depth -= 1
      # Loop body may execute 0 times; restore pre-loop initialization
      # guarantees.
      self.uninitialized_symbols = set(pre_loop_uninit)
      self.initialized_fields = set(pre_loop_init_fields)

  def _validate_mutable_for_source(
    self,
    node: ForNode,
    iter_res: tuple[str, list[str]] | None,
  ) -> None:
    """Enforces lvalue/mutability/SharedRef/immutable-chain rules on
    `for var ... in src` over arrays and maps (SEM-6).
    """
    if self.has_shared_ref_base(node.iterable):
      self.error(
        "Mutable 'for var' loop cannot borrow through deeply immutable "
        "'SharedRef'.",
        node=node.iterable,
      )
      return
    if iter_res is None:
      immut = BorrowChecker.find_immutable_target_in_chain(self, node.iterable)
      if immut is not None:
        field_name, owner_label = immut
        if field_name == "__proto__":
          self.error(
            "Mutable 'for var' loop cannot borrow through read-only "
            "'__proto__'.",
            node=node.iterable,
          )
        else:
          self.error(
            f"Mutable 'for var' loop cannot borrow through constant field "
            f"'{field_name}' of '{owner_label}'.",
            node=node.iterable,
          )
        return
      self.error(
        "Mutable 'for var' loop binds in-place references and requires a "
        "mutable lvalue collection.",
        node=node.iterable,
      )
      return
    root_sym = BorrowChecker.lookup_lvalue_root_symbol(
      self.symbol_table, iter_res[0]
    )
    if isinstance(root_sym, VariableSymbol) and not root_sym.is_mutable:
      self.error(
        f"Mutable 'for var' loop requires a mutable source collection, but "
        f"'{iter_res[0]}' is immutable.",
        node=node.iterable,
      )
      return
    immut = BorrowChecker.find_immutable_target_in_chain(self, node.iterable)
    if immut is not None:
      field_name, owner_label = immut
      if field_name == "__proto__":
        self.error(
          "Mutable 'for var' loop cannot borrow through read-only '__proto__'.",
          node=node.iterable,
        )
      else:
        self.error(
          f"Mutable 'for var' loop cannot borrow through constant field "
          f"'{field_name}' of '{owner_label}'.",
          node=node.iterable,
        )

  def visit_ForNode(self, node: ForNode) -> None:
    """Type-checks `for-in` loops and freezes the iterated collection against
    mutation.
    """
    self.loop_depth += 1
    self._branch_depth += 1
    pre_loop_moved = set(self.moved_symbols)
    pre_loop_uninit = set(self.uninitialized_symbols)
    pre_loop_init_fields = set(self.initialized_fields)
    loop_outer_scope = self.symbol_table.current_scope
    self._loop_context_stack.append((pre_loop_moved, loop_outer_scope))
    break_moved: set[VariableSymbol] = set()
    self._loop_break_moved_stack.append(break_moved)
    break_arena_snaps: list[dict[VariableSymbol, Any]] = []
    self._loop_break_arena_snaps_stack.append(break_arena_snaps)
    pre_loop_arena = self._snapshot_arena_state()
    loop_nodes: list[ASTNode | None] = [node.block]
    self._loop_arena_context_stack.append(
      (pre_loop_arena, loop_outer_scope, loop_nodes)
    )
    body_terminates = False
    try:
      iter_type = self.visit(node.iterable)
      pre_loop_moved = set(self.moved_symbols)
      self._loop_context_stack[-1] = (pre_loop_moved, loop_outer_scope)
      pre_loop_arena = self._snapshot_arena_state()
      self._loop_arena_context_stack[-1] = (
        pre_loop_arena,
        loop_outer_scope,
        loop_nodes,
      )
      self.symbol_table.enter_scope()
      for_scope = self.symbol_table.current_scope
      iter_res = ArenaChecker.get_lvalue_path(self.symbol_table, node.iterable)
      if node.is_mutable and isinstance(iter_type, (ArrayType, MapType)):
        self._validate_mutable_for_source(node, iter_res)
      iter_src_sym: VariableSymbol | None = None
      iter_owner_sym: VariableSymbol | None = None
      for_freeze: FrozenLvalue | None = None
      if iter_res:
        iter_freeze_reason = self.get_frozen_lvalue_reason(
          iter_res[0], iter_res[1], require_write=node.is_mutable
        )
        if iter_freeze_reason is not None:
          self.error(
            f"Cannot iterate over '{iter_res[0]}' while it is frozen by "
            f"{iter_freeze_reason} (mutable aliasing violation).",
            node=node.iterable,
          )
        looked_iter = BorrowChecker.lookup_lvalue_root_symbol(
          self.symbol_table, iter_res[0]
        )
        if isinstance(looked_iter, VariableSymbol):
          iter_src_sym = looked_iter
          iter_owner_sym = ArenaChecker._follow_arena_owner(looked_iter)
        canon_iter_root, canon_iter_path = self.canonicalize_lvalue_path(
          iter_res[0], iter_res[1]
        )
        for_freeze = FrozenLvalue(
          root=canon_iter_root,
          path=canon_iter_path,
          reason="for-in loop iteration",
          kind="for_in",
          bind_line=node.start_line,
          bind_node=node,
          is_mutable=node.is_mutable,
        )
        self.symbol_table.current_scope.frozen_lvalues.append(for_freeze)

      val_var_name = node.val_var or node.loop_var
      if isinstance(iter_type, ArrayType):
        if node.key_var is not None:
          self.error(
            "Cannot iterate over an array with key-value syntax; use a single "
            "loop variable."
          )
        elem_type = iter_type.element_type
        self.node_types[node] = elem_type
        val_sym = VariableSymbol(val_var_name, elem_type, node.is_mutable)
        val_sym.is_borrowed_unwrap = True
        if iter_src_sym is not None and iter_res is not None:
          val_sym.borrow_source_symbol = iter_src_sym
          val_sym.borrow_source_path = [*list(iter_res[1]), "[]"]
        if iter_owner_sym is not None:
          val_sym.arena_owner_symbol = iter_owner_sym
        if for_freeze is not None:
          for_freeze.holder_name = val_var_name
          for_freeze.holder_symbol = val_sym
        self.symbol_table.define(val_var_name, val_sym)
        ArenaChecker.validate_arena_escape(
          self.symbol_table,
          val_sym,
          node.iterable,
          lambda msg: self.error(msg, node=node),
          checker=self,
        )
        ArenaChecker.validate_stack_borrow_escape(
          self.symbol_table,
          val_sym,
          node.iterable,
          lambda msg: self.error(msg, node=node),
          checker=self,
        )
      elif isinstance(iter_type, RangeType):
        if node.key_var is not None:
          self.error(
            "Cannot iterate over a range with key-value syntax; use a single "
            "loop variable."
          )
        self.node_types[node] = PrimitiveType("int")
        self.symbol_table.define(
          val_var_name,
          VariableSymbol(val_var_name, PrimitiveType("int"), node.is_mutable),
        )
      elif isinstance(iter_type, MapType):
        self.node_types[node] = iter_type.value_type
        if node.key_var is None:
          self.error(
            "Map iteration requires key and value loop variables: 'for key, "
            "val in map'."
          )
          val_sym = VariableSymbol(
            val_var_name, iter_type.value_type, node.is_mutable
          )
          val_sym.is_borrowed_unwrap = True
          if iter_src_sym is not None and iter_res is not None:
            val_sym.borrow_source_symbol = iter_src_sym
            val_sym.borrow_source_path = [*list(iter_res[1]), "[]"]
          if iter_owner_sym is not None:
            val_sym.arena_owner_symbol = iter_owner_sym
          if for_freeze is not None:
            for_freeze.holder_name = val_var_name
            for_freeze.holder_symbol = val_sym
          self.symbol_table.define(val_var_name, val_sym)
          ArenaChecker.validate_arena_escape(
            self.symbol_table,
            val_sym,
            node.iterable,
            lambda msg: self.error(msg, node=node),
            checker=self,
          )
          ArenaChecker.validate_stack_borrow_escape(
            self.symbol_table,
            val_sym,
            node.iterable,
            lambda msg: self.error(msg, node=node),
            checker=self,
          )
        else:
          # Map keys are always immutable during iteration (SEM-6).
          key_sym = VariableSymbol(node.key_var, iter_type.key_type, False)
          val_sym = VariableSymbol(
            val_var_name, iter_type.value_type, node.is_mutable
          )
          key_sym.is_borrowed_unwrap = True
          val_sym.is_borrowed_unwrap = True
          if iter_src_sym is not None and iter_res is not None:
            key_sym.borrow_source_symbol = iter_src_sym
            key_sym.borrow_source_path = [*list(iter_res[1]), "[]"]
            val_sym.borrow_source_symbol = iter_src_sym
            val_sym.borrow_source_path = [*list(iter_res[1]), "[]"]
          if iter_owner_sym is not None:
            key_sym.arena_owner_symbol = iter_owner_sym
            val_sym.arena_owner_symbol = iter_owner_sym
          if for_freeze is not None:
            for_freeze.holder_name = val_var_name
            for_freeze.holder_symbol = val_sym
          self.symbol_table.define(node.key_var, key_sym)
          self.symbol_table.define(val_var_name, val_sym)
          for sym in (key_sym, val_sym):
            ArenaChecker.validate_arena_escape(
              self.symbol_table,
              sym,
              node.iterable,
              lambda msg: self.error(msg, node=node),
              checker=self,
            )
            ArenaChecker.validate_stack_borrow_escape(
              self.symbol_table,
              sym,
              node.iterable,
              lambda msg: self.error(msg, node=node),
              checker=self,
            )
      else:
        self.error("For-in loop source must be an array, map, or range type.")
        self.node_types[node] = PrimitiveType("none")
        if node.key_var is not None:
          self.symbol_table.define(
            node.key_var,
            VariableSymbol(
              node.key_var, PrimitiveType("none"), node.is_mutable
            ),
          )
        self.symbol_table.define(
          val_var_name,
          VariableSymbol(val_var_name, PrimitiveType("none"), node.is_mutable),
        )

      self.visit(node.block)
      body_terminates = isinstance(
        node.block, BlockNode
      ) and self._block_terminates(node.block)
      self._restore_moved_symbols(
        {s for s in self.moved_symbols if s.scope_defined != for_scope}
      )
      self.symbol_table.exit_scope()

      if not body_terminates:
        self._check_loop_arena_back_edge(
          pre_loop_arena, loop_outer_scope, loop_nodes, node
        )

      for sym in self.moved_symbols - pre_loop_moved:
        self.error(
          f"Cannot move variable '{sym.name}' inside a loop without "
          "re-assigning it before the next iteration.",
          node=sym.move_node or node,
          hint=(
            f"Reassign '{sym.name}' before the next iteration, or pass "
            f"'copy {sym.name}' if you need to reuse it across iterations."
          ),
        )
    finally:
      self._loop_context_stack.pop()
      self._loop_arena_context_stack.pop()
      popped_break_moved = self._loop_break_moved_stack.pop()
      popped_break_arena_snaps = self._loop_break_arena_snaps_stack.pop()
      if popped_break_moved:
        self._restore_moved_symbols(
          self.moved_symbols
          | {
            s
            for s in popped_break_moved
            if s.scope_defined is None
            or ArenaChecker.is_descendant_scope(
              loop_outer_scope, s.scope_defined
            )
          }
        )
      post_loop_arena = self._snapshot_arena_state()
      exit_snaps = [pre_loop_arena]
      if not body_terminates:
        exit_snaps.append(post_loop_arena)
      exit_snaps.extend(popped_break_arena_snaps)
      self._merge_arena_states(exit_snaps)
      self._branch_depth -= 1
      self.loop_depth -= 1
      # Loop body may execute 0 times; restore pre-loop initialization
      # guarantees.
      self.uninitialized_symbols = set(pre_loop_uninit)
      self.initialized_fields = set(pre_loop_init_fields)
    check_for_keys_values_allocation(self, node)

  def visit_BreakNode(self, node: BreakNode) -> None:
    if self.loop_depth <= 0:
      self.error("'break' statement outside of loop.")
      return
    if self._loop_break_moved_stack:
      self._loop_break_moved_stack[-1].update(self.moved_symbols)
    if self._loop_break_arena_snaps_stack:
      self._loop_break_arena_snaps_stack[-1].append(
        self._snapshot_arena_state()
      )

  def visit_ContinueNode(self, node: ContinueNode) -> None:
    if self.loop_depth <= 0:
      self.error("'continue' statement outside of loop.")
      return
    if self._loop_arena_context_stack:
      pre_loop_arena, loop_outer_scope, loop_nodes = (
        self._loop_arena_context_stack[-1]
      )
      self._check_loop_arena_back_edge(
        pre_loop_arena, loop_outer_scope, loop_nodes, node
      )
    if self._loop_context_stack:
      pre_loop_moved, loop_outer_scope = self._loop_context_stack[-1]
      for sym in self.moved_symbols - pre_loop_moved:
        if sym.scope_defined is None or ArenaChecker.is_descendant_scope(
          loop_outer_scope, sym.scope_defined
        ):
          self.error(
            f"Cannot move variable '{sym.name}' before 'continue' without "
            "re-assigning it before the next iteration.",
            node=sym.move_node or node,
            hint=(
              f"Reassign '{sym.name}' before 'continue', or use "
              f"'copy {sym.name}' instead of moving it."
            ),
          )
