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
from sapphire.semantics.shadowing_checker import (
  check_for_loop_vars,
  check_header_binding_name,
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

  def _expand_header_binding_targets(
    self,
    binding: HeaderBindingNode,
    let_names: list[str],
    unwrapped_type: Type,
  ) -> tuple[list[tuple[str, Type]], bool, int | None]:
    """Expands single or multi-target header bindings into `(name, type)` pairs.
    """
    if len(let_names) <= 1:
      return [(binding.let_name, unwrapped_type)], False, None
    if isinstance(unwrapped_type, MultiReturnType):
      if len(unwrapped_type.types) != len(let_names):
        self.error(
          f"Cannot unpack {len(unwrapped_type.types)} value(s) into "
          f"{len(let_names)} variable(s).",
          node=binding,
        )
        pairs = [
          (
            name,
            unwrapped_type.types[i]
            if i < len(unwrapped_type.types)
            else PrimitiveType("none"),
          )
          for i, name in enumerate(let_names)
        ]
        return pairs, False, len(unwrapped_type.types)
      return (
        list(zip(let_names, unwrapped_type.types, strict=False)),
        False,
        None,
      )
    if isinstance(unwrapped_type, ArrayType):
      return (
        [(name, unwrapped_type.element_type) for name in let_names],
        False,
        None,
      )
    self.error(
      f"Cannot unpack single value of type '{unwrapped_type}' into "
      f"{len(let_names)} variable(s).",
      node=binding,
    )
    return [(name, unwrapped_type) for name in let_names], True, None

  def _unpack_header_binding_types(
    self,
    binding: HeaderBindingNode,
    let_names: list[str],
    type_nodes: list[TypeNode | None],
    unwrapped_type: Type,
    resolved_first_type: Type | None,
  ) -> list[tuple[str, Type]]:
    """Unpacks multi-target header bindings and validates declared types."""
    names_and_types, unpack_failed, unpacked_count = (
      self._expand_header_binding_targets(binding, let_names, unwrapped_type)
    )

    validated: list[tuple[str, Type]] = []
    for i, (name, b_type) in enumerate(names_and_types):
      t_node = type_nodes[i] if i < len(type_nodes) else None
      if t_node is None:
        validated.append((name, b_type))
        continue
      declared_type = (
        resolved_first_type
        if i == 0 and resolved_first_type is not None
        else self._resolve_type_node(t_node)
      )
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
      # Preserve inferred array literal length on dynamic array annotations.
      if (
        isinstance(resolved_type, ArrayType)
        and isinstance(b_type, ArrayType)
        and b_type.size is not None
        and resolved_type.size is None
      ):
        resolved_type = ArrayType(
          resolved_type.element_type, size=b_type.size, is_fixed_size=False
        )
      validated.append((name, resolved_type))
    return validated

  def _resolve_header_borrow_source(
    self,
    binding: HeaderBindingNode,
    container_get_info: tuple[tuple[str, list[str]], ASTNode, ASTNode, bool]
    | None,
    readonly_view_path: tuple[str, list[str]] | None,
  ) -> tuple[VariableSymbol | None, tuple[str, list[str]] | None]:
    """Resolves the borrowed root symbol and path for an unwrap header."""
    src_path = BorrowChecker.get_lvalue_path(self.symbol_table, binding.expr)
    if src_path is None and container_get_info is not None:
      src_path = container_get_info[0]
    if src_path is None and readonly_view_path is not None:
      src_path = readonly_view_path
    if src_path is None:
      return None, None
    looked_up = BorrowChecker.lookup_lvalue_root_symbol(
      self.symbol_table, src_path[0]
    )
    src_root_sym = looked_up if isinstance(looked_up, VariableSymbol) else None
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
    return src_root_sym, src_path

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
      else:
        unwrapped_type = expr_type.base_type
      container_get_info = self._resolve_container_get_unwrap(binding.expr)
      if container_get_info is None:
        readonly_view_path = self._resolve_readonly_container_view_unwrap(
          binding.expr
        )
      # Borrowing an lvalue or container view via `if let`/`if var` avoids
      # moving the source and prevents stealing move-only elements.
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
    else:
      transfer_type = (
        expr_type.element_type
        if len(let_names) > 1 and isinstance(expr_type, ArrayType)
        else expr_type
      )
      self._check_value_ownership_transfer(
        binding.expr, transfer_type, node=binding.expr
      )

    self.node_types[binding] = unwrapped_type
    names_and_types = self._unpack_header_binding_types(
      binding, let_names, type_nodes, unwrapped_type, resolved_first_type
    )
    if len(names_and_types) == 1:
      self.node_types[binding] = names_and_types[0][1]

    self.context.bound_names[binding] = [name for name, _ in names_and_types]
    src_root_sym, src_path = (
      self._resolve_header_borrow_source(
        binding, container_get_info, readonly_view_path
      )
      if is_borrowed_unwrap
      else (None, None)
    )
    self._define_header_binding_symbols(
      binding, owner_node, names_and_types, is_borrowed_unwrap, src_root_sym,
      src_path,
    )
    return self._register_unwrap_binding_freeze(
      binding, freeze_label, names_and_types
    )

  def _define_header_binding_symbols(
    self,
    binding: HeaderBindingNode,
    owner_node: ASTNode,
    names_and_types: list[tuple[str, Type]],
    is_borrowed_unwrap: bool,
    src_root_sym: VariableSymbol | None,
    src_path: tuple[str, list[str]] | None,
  ) -> None:
    """Checks shadowing and defines `if`/`guard` header binding symbols."""
    seen_in_binding: set[str] = set()
    for name, b_type in names_and_types:
      if not check_header_binding_name(self, name, binding, seen_in_binding):
        continue
      sym = VariableSymbol(
        name, b_type, is_mutable=binding.is_mutable, ast_decl=binding
      )
      sym.is_borrowed_unwrap = is_borrowed_unwrap
      if src_root_sym is not None and src_path is not None:
        sym.borrow_source_symbol = src_root_sym
        sym.borrow_source_path = list(src_path[1])
        sym.arena_owner_symbol = ArenaChecker._follow_arena_owner(src_root_sym)
        if binding.is_unwrap and src_root_sym.is_borrowed_local:
          sym.is_borrowed_local = True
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
      BorrowChecker.validate_stack_borrow_escape(
        self.symbol_table,
        sym,
        binding.expr,
        lambda msg: self.error(msg, node=owner_node),
        checker=self,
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
      self._visit_branch_with_nll_unfreeze(node.else_block, branch_owner=node)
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

  def _check_if_bool_condition(
    self, cond_node: ASTNode | None, cond_type: Type
  ) -> None:
    """Reports a non-boolean `if` condition with its source span."""
    c_node = (
      cond_node
      if cond_node is not None and isinstance(cond_node.start_line, int)
      else None
    )
    self.error(
      f"If condition must resolve to 'bool', got '{cond_type}'.", node=c_node
    )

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
          self._check_if_bool_condition(node.condition, cond_type)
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
            self._visit_branch_with_nll_unfreeze(
              node.then_block,
              branch_owner=node,
              initial_freezes=unwrap_freezes,
              freeze_scope=if_scope,
            )
          elif node.then_block is not None:
            self._visit_branch_with_nll_unfreeze(
              node.then_block, branch_owner=node
            )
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
      self._check_if_bool_condition(node.condition, cond_type)

    pre_branch_moved = set(self.moved_symbols)
    pre_uninit = set(self.uninitialized_symbols)
    pre_init_fields = set(self.initialized_fields)
    pre_init_assigned_arenas = set(self._init_assigned_arena_fields)
    pre_init_used_arenas = set(self._init_used_arena_fields)
    pre_branch_arena = self._snapshot_arena_state()
    self._branch_depth += 1
    try:
      if node.then_block is not None:
        self._visit_branch_with_nll_unfreeze(node.then_block, branch_owner=node)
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
        self.error(
          f"While condition must resolve to 'bool', got '{cond_type}'."
        )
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
            hint=self.format_loop_move_hint(sym),
          )
    finally:
      self._loop_context_stack.pop()
      self._loop_arena_context_stack.pop()
      popped_break_moved = self._loop_break_moved_stack.pop()
      popped_break_arena_snaps = self._loop_break_arena_snaps_stack.pop()
      # If `while` condition moves a variable and evaluates to false, the body
      # never runs to reassign it; union `post_cond_moved` into loop exit state.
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
    `for var ... in src` over arrays and maps.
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
        "Mutable 'for var' loop requires a mutable collection variable or "
        "field, not a temporary value.",
        node=node.iterable,
        hint=(
          "Assign the collection to a 'var' variable first, or use "
          "'for elem in ...' for read-only iteration."
        ),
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

  def _bind_borrowed_for_sym(
    self,
    node: ForNode,
    name: str,
    sym_type: Type,
    is_mutable: bool,
    iter_src_sym: VariableSymbol | None,
    iter_res: tuple[str, list[str]] | None,
    iter_owner_sym: VariableSymbol | None,
    *,
    can_define: bool,
  ) -> VariableSymbol:
    """Creates, defines, and escape-checks a borrowed `for-in` loop variable."""
    sym = VariableSymbol(name, sym_type, is_mutable, ast_decl=node)
    sym.is_borrowed_unwrap = True
    if iter_src_sym is not None and iter_res is not None:
      sym.borrow_source_symbol = iter_src_sym
      sym.borrow_source_path = [*list(iter_res[1]), "[]"]
    if iter_owner_sym is not None:
      sym.arena_owner_symbol = iter_owner_sym
    if can_define and name != "_":
      self.symbol_table.define(name, sym)
    ArenaChecker.validate_arena_escape(
      self.symbol_table,
      sym,
      node.iterable,
      lambda msg: self.error(msg, node=node),
      checker=self,
    )
    BorrowChecker.validate_stack_borrow_escape(
      self.symbol_table,
      sym,
      node.iterable,
      lambda msg: self.error(msg, node=node),
      checker=self,
    )
    return sym

  def _define_for_map_bindings(
    self,
    node: ForNode,
    iter_type: MapType,
    val_var_name: str,
    iter_src_sym: VariableSymbol | None,
    iter_res: tuple[str, list[str]] | None,
    iter_owner_sym: VariableSymbol | None,
    for_freeze: FrozenLvalue | None,
    *,
    key_ok: bool,
    val_ok: bool,
  ) -> None:
    """Defines key and value bindings for `for key, val in map` loops."""
    self.node_types[node] = iter_type.value_type
    if node.key_var is None:
      self.error(
        "Map iteration requires key and value loop variables: 'for key, "
        "val in map'."
      )
    else:
      # Map keys are always immutable during iteration.
      self._bind_borrowed_for_sym(
        node, node.key_var, iter_type.key_type, False, iter_src_sym, iter_res,
        iter_owner_sym, can_define=key_ok,
      )
    val_sym = self._bind_borrowed_for_sym(
      node, val_var_name, iter_type.value_type, node.is_mutable, iter_src_sym,
      iter_res, iter_owner_sym, can_define=val_ok,
    )
    if for_freeze is not None:
      for_freeze.holder_name = val_var_name
      for_freeze.holder_symbol = val_sym

  def _define_for_loop_bindings(
    self,
    node: ForNode,
    iter_type: Type,
    iter_src_sym: VariableSymbol | None,
    iter_res: tuple[str, list[str]] | None,
    iter_owner_sym: VariableSymbol | None,
    for_freeze: FrozenLvalue | None,
  ) -> None:
    """Validates and defines `for-in` loop variables in the loop scope."""
    val_var_name = node.val_var or node.loop_var
    key_ok, val_ok = check_for_loop_vars(self, node, val_var_name)
    if isinstance(iter_type, ArrayType):
      if node.key_var is not None:
        self.error(
          "Cannot iterate over an array with key-value syntax; use a single "
          "loop variable."
        )
      self.node_types[node] = iter_type.element_type
      val_sym = self._bind_borrowed_for_sym(
        node, val_var_name, iter_type.element_type, node.is_mutable,
        iter_src_sym, iter_res, iter_owner_sym, can_define=val_ok,
      )
      if for_freeze is not None:
        for_freeze.holder_name = val_var_name
        for_freeze.holder_symbol = val_sym
    elif isinstance(iter_type, RangeType):
      if node.key_var is not None:
        self.error(
          "Cannot iterate over a range with key-value syntax; use a single "
          "loop variable."
        )
      self.node_types[node] = PrimitiveType("int")
      if val_ok and val_var_name != "_":
        self.symbol_table.define(
          val_var_name,
          VariableSymbol(
            val_var_name, PrimitiveType("int"), node.is_mutable, ast_decl=node
          ),
        )
    elif isinstance(iter_type, MapType):
      self._define_for_map_bindings(
        node, iter_type, val_var_name, iter_src_sym, iter_res, iter_owner_sym,
        for_freeze, key_ok=key_ok, val_ok=val_ok,
      )
    else:
      self.error("For-in loop source must be an array, map, or range type.")
      self.node_types[node] = PrimitiveType("none")
      for name, ok in ((node.key_var, key_ok), (val_var_name, val_ok)):
        if name and ok and name != "_":
          self.symbol_table.define(
            name,
            VariableSymbol(
              name, PrimitiveType("none"), node.is_mutable, ast_decl=node
            ),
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
      iter_res = BorrowChecker.get_lvalue_path(self.symbol_table, node.iterable)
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

      self._define_for_loop_bindings(
        node, iter_type, iter_src_sym, iter_res, iter_owner_sym, for_freeze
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
          hint=self.format_loop_move_hint(sym),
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
            hint=self.format_loop_move_hint(sym, before_continue=True),
          )
