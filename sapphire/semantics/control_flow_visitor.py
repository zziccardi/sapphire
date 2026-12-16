"""Control-flow AST visitor methods for TypeChecker (if, guard, match, loops).
"""

from collections.abc import Sequence
from dataclasses import fields as dataclass_fields
from typing import TYPE_CHECKING, Any

from sapphire.parser.ast import (
  AssignmentNode,
  ASTNode,
  BlockNode,
  BreakNode,
  CallNode,
  ContinueNode,
  EllipsisPatternNode,
  ExprStmtNode,
  ForNode,
  GuardStmtNode,
  HeaderBindingNode,
  IdentifierNode,
  IfNode,
  IndexExprNode,
  LambdaNode,
  LiteralNode,
  MatchExprNode,
  MemberAccessNode,
  MoveNode,
  ReturnNode,
  TypeNode,
  VarDeclNode,
  WhileNode,
  YieldNode,
)
from sapphire.semantics.arena_checker import ArenaChecker
from sapphire.semantics.borrow_checker import BorrowChecker
from sapphire.semantics.collection_checker import CollectionChecker
from sapphire.semantics.lints import (
  check_block_copy_writeback_antipatterns,
  check_block_test_size_before_index,
  check_for_keys_values_allocation,
  check_guard_contains_access,
  check_if_contains_access,
)
from sapphire.semantics.symbol_table import (
  ArrayType,
  CoroutineType,
  EnumSymbol,
  EnumType,
  FrozenLvalue,
  MapType,
  ModuleSymbol,
  MultiReturnType,
  NoneType,
  OptionalType,
  PrimitiveType,
  RangeType,
  RefType,
  SharedRefType,
  StructType,
  Type,
  VariableSymbol,
  WeakRefType,
)

if TYPE_CHECKING:
  from sapphire.semantics.type_checker import TypeChecker as _TypeCheckerBase
else:
  _TypeCheckerBase = object


class ControlFlowVisitorMixin(_TypeCheckerBase):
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

  def _stmt_always_yields(self, stmt: ASTNode) -> bool:
    """Returns True if *stmt* unconditionally yields or diverges from a match
    block.
    """
    if isinstance(stmt, (YieldNode, ReturnNode, BreakNode, ContinueNode)):
      return True
    if isinstance(stmt, IfNode):
      if stmt.then_block and stmt.else_block:
        then_y = self._block_always_yields(stmt.then_block)
        else_y = (
          self._stmt_always_yields(stmt.else_block)
          if isinstance(stmt.else_block, ASTNode)
          else self._block_always_yields(stmt.else_block)
        )
        return then_y and else_y
      return False
    if isinstance(stmt, BlockNode):
      return self._block_always_yields(stmt)
    if isinstance(stmt, ExprStmtNode) and isinstance(stmt.expr, MatchExprNode):
      stmt = stmt.expr
    if isinstance(stmt, MatchExprNode) and self.context.is_exhaustive_match(
      stmt
    ):
      return bool(stmt.cases) and all(
        self._stmt_always_yields(c.body) for c in stmt.cases
      )
    return False

  def _block_always_yields(self, block: BlockNode) -> bool:
    for stmt in block.statements:
      if self._stmt_always_yields(stmt):
        return True
    return False

  def _is_enum_type_ref(self, node: ASTNode) -> EnumType | None:
    """Returns the EnumType if *node* statically refers to an enum type name
    (e.g. `Color`, `mod.Color`, or a type alias) rather than a runtime value.
    """
    if isinstance(node, IdentifierNode):
      sym = self.symbol_table.lookup(node.name)
      if isinstance(sym, EnumSymbol) and isinstance(sym.symbol_type, EnumType):
        return sym.symbol_type
      if (
        isinstance(sym, VariableSymbol)
        and sym.is_type_alias
        and isinstance(sym.symbol_type, EnumType)
      ):
        return sym.symbol_type
      return None
    if isinstance(node, MemberAccessNode) and isinstance(
      node.receiver, IdentifierNode
    ):
      mod_sym = self.symbol_table.lookup(node.receiver.name)
      if isinstance(mod_sym, ModuleSymbol):
        exp = mod_sym.lookup_export(node.member)
        if isinstance(exp, EnumType):
          return exp
        if isinstance(exp, EnumSymbol) and isinstance(
          exp.symbol_type, EnumType
        ):
          return exp.symbol_type
        if (
          isinstance(exp, VariableSymbol)
          and exp.is_type_alias
          and isinstance(exp.symbol_type, EnumType)
        ):
          return exp.symbol_type
    return None

  def _resolve_static_enum_variant_pattern(
    self, pattern: MemberAccessNode, enum_type: EnumType
  ) -> str | None:
    """Returns the variant name if *pattern* is a static `Enum.Variant` or
    `mod.Enum.Variant` reference for *enum_type* (not a runtime field access).
    """
    recv_enum = self._is_enum_type_ref(pattern.receiver)
    if (
      recv_enum is not None
      and recv_enum == enum_type
      and pattern.member in enum_type.variants
    ):
      return pattern.member
    return None

  def _check_match_pattern(
    self,
    pattern: Any,
    subject_type: Type,
    seen_enum_variants: set[str],
    bool_flags: list[bool],
    opt_flags: list[bool],
  ) -> None:
    """Validates a single match pattern against the subject type and updates
    coverage.
    """
    if isinstance(pattern, EllipsisPatternNode):
      opt_flags[2] = True  # has_ellipsis
      return

    if isinstance(subject_type, EnumType):
      if isinstance(pattern, MemberAccessNode):
        if self._is_enum_type_ref(pattern) is not None:
          self.error(
            f"Pattern '{pattern}' is an enum type, not a valid variant of "
            f"enum '{subject_type.name}'.",
            node=pattern,
          )
          return
        pat_type = self.visit(pattern)
        if isinstance(pat_type, EnumType) and pat_type == subject_type:
          static_variant = self._resolve_static_enum_variant_pattern(
            pattern, subject_type
          )
          if static_variant is not None:
            seen_enum_variants.add(static_variant)
        else:
          self.error(
            f"Pattern '{pattern}' is not a valid variant of enum "
            f"'{subject_type.name}'."
          )
      elif isinstance(pattern, IdentifierNode):
        if pattern.name in subject_type.variants:
          seen_enum_variants.add(pattern.name)
        else:
          if self._is_enum_type_ref(pattern) is not None:
            self.error(
              f"Pattern '{pattern.name}' is an enum type, not a valid variant "
              f"of enum '{subject_type.name}'. Use '{subject_type.name}."
              "<Variant>'.",
              node=pattern,
            )
          else:
            self.error(f"Undefined identifier '{pattern.name}'.")
      else:
        pat_type = self.visit(pattern)
        if not (isinstance(pat_type, EnumType) and pat_type == subject_type):
          self.error(
            f"Pattern '{pattern}' is not a valid variant of enum "
            f"'{subject_type.name}'."
          )
      return

    if isinstance(subject_type, PrimitiveType) and subject_type.name == "bool":
      self.visit(pattern)
      if isinstance(pattern, LiteralNode) and pattern.lit_type == "bool":
        if pattern.value is True or pattern.value == "true":
          bool_flags[0] = True
        elif pattern.value is False or pattern.value == "false":
          bool_flags[1] = True
      else:
        self.error("Bool match pattern must be 'true' or 'false'.")
      return

    if isinstance(subject_type, OptionalType):
      if isinstance(pattern, LiteralNode) and pattern.lit_type == "none":
        self.visit(pattern)
        opt_flags[0] = True  # seen_optional_none
        return
      if isinstance(subject_type.base_type, EnumType):
        base_enum = subject_type.base_type
        if (
          isinstance(pattern, IdentifierNode)
          and pattern.name in base_enum.variants
        ):
          seen_enum_variants.add(pattern.name)
          opt_flags[1] = True
          return
        if self._is_enum_type_ref(pattern) is not None:
          self.error(
            f"Pattern '{pattern}' is an enum type, not a valid variant of "
            f"enum '{base_enum.name}'. Use '{base_enum.name}.<Variant>'.",
            node=pattern,
          )
          return
        pat_type = self.visit(pattern)
        if isinstance(pat_type, NoneType) or (
          isinstance(pat_type, PrimitiveType) and pat_type.name == "none"
        ):
          opt_flags[0] = True
        elif isinstance(pat_type, EnumType) and pat_type == base_enum:
          if isinstance(pattern, MemberAccessNode):
            static_variant = self._resolve_static_enum_variant_pattern(
              pattern, base_enum
            )
            if static_variant is not None:
              seen_enum_variants.add(static_variant)
          opt_flags[1] = True
        else:
          self.error(
            f"Pattern type '{pat_type}' is incompatible with optional inner "
            f"type '{base_enum}'."
          )
        return
      pat_type = self.visit(pattern)
      if isinstance(pat_type, NoneType) or (
        isinstance(pat_type, PrimitiveType) and pat_type.name == "none"
      ):
        opt_flags[0] = True  # seen_optional_none
      elif (
        isinstance(subject_type.base_type, PrimitiveType)
        and subject_type.base_type.name == "bool"
      ):
        if isinstance(pattern, LiteralNode) and pattern.lit_type == "bool":
          if pattern.value is True or pattern.value == "true":
            bool_flags[0] = True
          elif pattern.value is False or pattern.value == "false":
            bool_flags[1] = True
          opt_flags[1] = True
        elif pat_type == PrimitiveType("bool"):
          opt_flags[1] = True
        else:
          self.error(
            f"Pattern type '{pat_type}' is incompatible with optional inner "
            f"type '{subject_type.base_type}'."
          )
      elif pat_type.is_compatible(
        subject_type.base_type
      ) or subject_type.base_type.is_compatible(pat_type):
        opt_flags[1] = True  # seen_optional_some (not exhaustive by itself)
      else:
        self.error(
          f"Pattern type '{pat_type}' is incompatible with optional "
          f"inner type '{subject_type.base_type}'."
        )
      return

    pat_type = self.visit(pattern)
    if not pat_type.is_compatible(
      subject_type
    ) and not subject_type.is_compatible(pat_type):
      self.error(
        f"Pattern type '{pat_type}' is incompatible with subject type "
        f"'{subject_type}'."
      )
    opt_flags[1] = True

  def _check_match_arm_body(
    self, case: Any, is_stmt: bool, case_types: list[Type]
  ) -> tuple[bool, bool]:
    """Type-checks a single match case body.

    Returns `(arm_diverges, has_unyielded_block)`.
    """
    if is_stmt:
      self.visit(case.body)
      arm_diverges = (
        self._block_terminates(case.body)
        if isinstance(case.body, BlockNode)
        else self._statement_terminates(case.body)
      )
      case_types.append(NoneType())
      return arm_diverges, False

    if isinstance(case.body, BlockNode) and not case.body.statements:
      exp = self.expected_type
      if isinstance(exp, OptionalType):
        exp = exp.base_type
      if isinstance(exp, MapType):
        from sapphire.parser.ast import MapLiteralNode

        empty_map = MapLiteralNode([])
        empty_map.start_line = case.body.start_line
        empty_map.start_column = case.body.start_column
        empty_map.end_line = case.body.end_line
        empty_map.end_column = case.body.end_column
        empty_map.length = case.body.length
        case.body = empty_map

    self._match_stack.append([])
    if isinstance(case.body, BlockNode):
      self.visit(case.body)
      yields = self._match_stack.pop()
      all_yield_or_diverge = self._block_always_yields(case.body)
      arm_diverges = self._block_terminates(case.body)
      if yields:
        widened_yield = yields[0]
        for y in yields[1:]:
          merged = self._widen_types(widened_yield, y)
          if merged is None:
            self.error(
              f"Incompatible yield types in match case: '{widened_yield}' "
              f"and '{y}'."
            )
          else:
            widened_yield = merged
        case_types.append(widened_yield)
        return arm_diverges, not all_yield_or_diverge
      if arm_diverges:
        return True, False
      case_types.append(NoneType())
      return False, True

    self._match_stack.pop()
    expr_type = self.visit(case.body)
    self._check_value_ownership_transfer(case.body, expr_type, node=case.body)
    case_types.append(expr_type)
    return False, False

  def _verify_match_exhaustiveness(
    self,
    subject_type: Type,
    seen_enum_variants: set[str],
    bool_flags: list[bool],
    opt_flags: list[bool],
  ) -> bool:
    """Checks whether match arms exhaustively cover *subject_type*."""
    if opt_flags[2]:
      return True
    if isinstance(subject_type, EnumType):
      missing = set(subject_type.variants.keys()) - seen_enum_variants
      if missing:
        self.error(
          f"Match expression for enum '{subject_type.name}' is not "
          f"exhaustive. Missing case: '{next(iter(missing))}'."
        )
        return False
      return True
    if isinstance(subject_type, PrimitiveType) and subject_type.name == "bool":
      if not (bool_flags[0] and bool_flags[1]):
        self.error("Match expression for bool is not exhaustive.")
        return False
      return True
    if isinstance(subject_type, OptionalType):
      base = subject_type.base_type
      if isinstance(base, EnumType):
        missing = set(base.variants.keys()) - seen_enum_variants
        if not opt_flags[0] or missing:
          self.error(
            f"Match expression for optional '{subject_type}' is not exhaustive."
          )
          return False
        return True
      if isinstance(base, PrimitiveType) and base.name == "bool":
        if not (opt_flags[0] and bool_flags[0] and bool_flags[1]):
          self.error(
            f"Match expression for optional '{subject_type}' is not exhaustive."
          )
          return False
        return True
      self.error(
        f"Match expression for optional '{subject_type}' is not "
        "exhaustive. Add a wildcard '...' arm."
      )
      return False
    if not isinstance(subject_type, NoneType):
      self.error(
        f"Match expression for type '{subject_type}' is not exhaustive. Add "
        "a wildcard '...' arm."
      )
      return False
    return True

  def _resolve_match_result_type(
    self, case_types: list[Type], has_unyielded_block: bool
  ) -> Type:
    """Widens all value-producing match arm types and wraps optional if needed.
    """
    non_none_types = [
      t
      for t in case_types
      if not (
        isinstance(t, NoneType)
        or (isinstance(t, PrimitiveType) and t.name == "none")
      )
    ]
    if has_unyielded_block:
      self.error(
        "Match case block in value-producing match expression must explicitly "
        "yield a value."
      )
    if not non_none_types:
      return PrimitiveType("none")

    result_type = non_none_types[0]
    for t in non_none_types[1:]:
      widened = self._widen_types(result_type, t)
      if widened is None:
        self.error(
          f"Incompatible return types in match branches: '{result_type}' and "
          f"'{t}'."
        )
      else:
        result_type = widened

    has_none = any(
      isinstance(t, NoneType)
      or (isinstance(t, PrimitiveType) and t.name == "none")
      for t in case_types
    )
    if has_none or len(non_none_types) < len(case_types):
      return (
        result_type
        if isinstance(result_type, OptionalType)
        else OptionalType(result_type)
      )
    return result_type

  def visit_MatchExprNode(self, node: MatchExprNode) -> Type:
    """Type-checks `match` statements and value-producing expressions."""
    old_expected = self.expected_type
    self.expected_type = None
    try:
      subject_type = self.visit(node.subject)
    finally:
      self.expected_type = old_expected
    is_stmt = node.is_statement

    seen_enum_variants: set[str] = set()
    # [seen_true, seen_false] and [seen_none, seen_some, has_ellipsis]
    bool_flags = [False, False]
    opt_flags = [False, False, False]
    has_unyielded_block = False

    case_types: list[Type] = []
    pre_match_moved = set(self.moved_symbols)
    union_moved: set[VariableSymbol] = set(pre_match_moved)
    pre_match_uninit = set(self.uninitialized_symbols)
    pre_match_init_fields = set(self.initialized_fields)
    pre_match_init_assigned_arenas = set(self._init_assigned_arena_fields)
    pre_match_init_used_arenas = set(self._init_used_arena_fields)
    pre_match_arena = self._snapshot_arena_state()
    fallthrough_uninit: list[set[VariableSymbol]] = []
    fallthrough_init_fields: list[set[str]] = []
    fallthrough_assigned_arenas: list[set[str]] = []
    fallthrough_used_arenas: list[set[str]] = []
    fallthrough_arena_snaps: list[dict[VariableSymbol, Any]] = []

    for case in node.cases:
      self._restore_moved_symbols(pre_match_moved)
      self.uninitialized_symbols = set(pre_match_uninit)
      self.initialized_fields = set(pre_match_init_fields)
      self._init_assigned_arena_fields = set(pre_match_init_assigned_arenas)
      self._init_used_arena_fields = set(pre_match_init_used_arenas)
      self._restore_arena_state(pre_match_arena)

      pat_old_expected = self.expected_type
      self.expected_type = None
      try:
        for pattern in case.patterns:
          self._check_match_pattern(
            pattern, subject_type, seen_enum_variants, bool_flags, opt_flags
          )
      finally:
        self.expected_type = pat_old_expected

      arm_diverges, arm_unyielded = self._check_match_arm_body(
        case, is_stmt, case_types
      )
      if arm_unyielded:
        has_unyielded_block = True
      if not arm_diverges:
        union_moved |= self.moved_symbols
        fallthrough_uninit.append(set(self.uninitialized_symbols))
        fallthrough_init_fields.append(set(self.initialized_fields))
        fallthrough_assigned_arenas.append(
          set(self._init_assigned_arena_fields)
        )
        fallthrough_used_arenas.append(set(self._init_used_arena_fields))
        fallthrough_arena_snaps.append(self._snapshot_arena_state())

    if node.cases:
      self._restore_moved_symbols(union_moved)

    is_exhaustive = self._verify_match_exhaustiveness(
      subject_type, seen_enum_variants, bool_flags, opt_flags
    )
    if is_exhaustive:
      self.context.mark_exhaustive_match(node)

    if is_exhaustive:
      if fallthrough_arena_snaps:
        self._merge_arena_states(fallthrough_arena_snaps)
      else:
        self._restore_arena_state(pre_match_arena)
    else:
      self._merge_arena_states([pre_match_arena, *fallthrough_arena_snaps])

    if fallthrough_assigned_arenas:
      merged_assigned: set[str] = (
        set() if is_exhaustive else set(pre_match_init_assigned_arenas)
      )
      for a_set in fallthrough_assigned_arenas:
        merged_assigned |= a_set
      self._init_assigned_arena_fields = merged_assigned
      merged_used: set[str] = (
        set() if is_exhaustive else set(pre_match_init_used_arenas)
      )
      for u_set in fallthrough_used_arenas:
        merged_used |= u_set
      self._init_used_arena_fields = merged_used
    else:
      self._init_assigned_arena_fields = set(pre_match_init_assigned_arenas)
      self._init_used_arena_fields = set(pre_match_init_used_arenas)

    if is_exhaustive and fallthrough_uninit:
      merged_uninit: set[VariableSymbol] = set()
      for u_set in fallthrough_uninit:
        merged_uninit |= u_set
      self.uninitialized_symbols = merged_uninit
      merged_fields = set(fallthrough_init_fields[0])
      for f_set in fallthrough_init_fields[1:]:
        merged_fields &= f_set
      self.initialized_fields = merged_fields
    elif not is_exhaustive:
      self.uninitialized_symbols = set(pre_match_uninit)
      self.initialized_fields = set(pre_match_init_fields)

    if is_stmt:
      return PrimitiveType("none")
    return self._resolve_match_result_type(case_types, has_unyielded_block)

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
      body_terminates = (
        isinstance(node.block, BlockNode)
        and self._block_terminates(node.block)
      )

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
          val_sym.borrow_source_path = list(iter_res[1]) + ["[]"]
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
            val_sym.borrow_source_path = list(iter_res[1]) + ["[]"]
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
            key_sym.borrow_source_path = list(iter_res[1]) + ["[]"]
            val_sym.borrow_source_symbol = iter_src_sym
            val_sym.borrow_source_path = list(iter_res[1]) + ["[]"]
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
      body_terminates = (
        isinstance(node.block, BlockNode)
        and self._block_terminates(node.block)
      )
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

  def _is_diverging_assert(self, stmt: ASTNode) -> bool:
    """Returns True for `assert(false, ...)` calls that always panic."""
    if not isinstance(stmt, ExprStmtNode):
      return False
    expr = stmt.expr
    if not isinstance(expr, CallNode):
      return False
    if not (
      isinstance(expr.callee, IdentifierNode) and expr.callee.name == "assert"
    ):
      return False
    if not expr.arguments:
      return False
    first_arg = expr.arguments[0].expr
    return isinstance(first_arg, LiteralNode) and first_arg.value is False

  def _statement_terminates(self, stmt: ASTNode) -> bool:
    if isinstance(stmt, (ReturnNode, BreakNode, ContinueNode)):
      return True
    if self._is_diverging_assert(stmt):
      return True
    if isinstance(stmt, IfNode):
      if stmt.then_block and stmt.else_block:
        then_term = self._block_terminates(stmt.then_block)
        else_term = (
          self._statement_terminates(stmt.else_block)
          if isinstance(stmt.else_block, ASTNode)
          else self._block_terminates(stmt.else_block)
        )
        return then_term and else_term
    if isinstance(stmt, BlockNode):
      return self._block_terminates(stmt)
    if isinstance(stmt, ExprStmtNode) and isinstance(stmt.expr, MatchExprNode):
      stmt = stmt.expr
    if isinstance(stmt, MatchExprNode) and self.context.is_exhaustive_match(
      stmt
    ):
      return bool(stmt.cases) and all(
        self._statement_terminates(c.body) for c in stmt.cases
      )
    return False

  def _stmt_always_returns(self, stmt: ASTNode) -> bool:
    """Returns True if *stmt* unconditionally exits the enclosing function via
    `return` or a diverging `assert(false, ...)`.
    """
    if isinstance(stmt, ReturnNode) or self._is_diverging_assert(stmt):
      return True
    if isinstance(stmt, IfNode):
      if stmt.then_block and stmt.else_block:
        then_ret = self._block_always_returns(stmt.then_block)
        else_ret = (
          self._stmt_always_returns(stmt.else_block)
          if isinstance(stmt.else_block, ASTNode)
          else self._block_always_returns(stmt.else_block)
        )
        return then_ret and else_ret
    if isinstance(stmt, BlockNode):
      return self._block_always_returns(stmt)
    if isinstance(stmt, ExprStmtNode) and isinstance(stmt.expr, MatchExprNode):
      stmt = stmt.expr
    if isinstance(stmt, MatchExprNode) and self.context.is_exhaustive_match(
      stmt
    ):
      return bool(stmt.cases) and all(
        self._stmt_always_returns(c.body) for c in stmt.cases
      )
    return False

  def _block_always_returns(self, block: BlockNode) -> bool:
    for stmt in block.statements:
      if self._stmt_always_returns(stmt):
        return True
    return False

  def _visit_block_with_terminating_unfreeze(self, block: BlockNode) -> None:
    """Temporarily unfreezes active unwrap/borrow bindings on branches that exit
    the unwrap scope.

    Under control-flow-aware non-lexical lifetime analysis, a terminating branch
    that leaves the enclosing `if var` / `guard var` / `if let` / `guard let`
    scope without referencing the unwrapped binding (or any live alias/coroutine
    borrowing it) cannot fall through to later uses of that binding.
    Inner-loop `break` / `continue` only exit the loop, not an outer unwrap, so
    unfreezing inside an inner loop requires an unconditional `return`.
    """
    active = self._active_unwrap_freezes
    temporarily_unfrozen = []
    if (
      active and isinstance(block, BlockNode) and self._block_terminates(block)
    ):
      always_returns = self._block_always_returns(block)
      for entry in active:
        unwrap_scope, alias_names, freeze_entry, freeze_loop_depth = entry
        exits_unwrap_scope = always_returns or (
          self.loop_depth == freeze_loop_depth
        )
        names_to_check = (
          alias_names if isinstance(alias_names, set) else {alias_names}
        )
        if (
          exits_unwrap_scope
          and freeze_entry in unwrap_scope.frozen_lvalues
          and not any(
            self._ast_references_ident(block, name) for name in names_to_check
          )
        ):
          unwrap_scope.frozen_lvalues.remove(freeze_entry)
          temporarily_unfrozen.append((unwrap_scope, freeze_entry))
    try:
      self.visit(block)
    finally:
      for unwrap_scope, freeze_entry in temporarily_unfrozen:
        if freeze_entry not in unwrap_scope.frozen_lvalues:
          unwrap_scope.frozen_lvalues.append(freeze_entry)

  def _block_terminates(self, block: BlockNode) -> bool:
    for stmt in block.statements:
      if self._statement_terminates(stmt):
        return True
    return False

  def _ast_captures_ident_in_lambda(self, ast_node: Any, name: str) -> bool:
    """Returns True if any LambdaNode within *ast_node* captures *name*."""
    if ast_node is None:
      return False
    if isinstance(ast_node, list):
      return any(
        self._ast_captures_ident_in_lambda(item, name) for item in ast_node
      )
    if isinstance(ast_node, LambdaNode):
      param_names = {p.name for p in ast_node.parameters}
      if name not in param_names and self._ast_references_ident(
        ast_node.body, name
      ):
        return True
      return False
    if isinstance(ast_node, ASTNode):
      for f in dataclass_fields(ast_node):
        val = getattr(ast_node, f.name)
        if isinstance(
          val, (ASTNode, list)
        ) and self._ast_captures_ident_in_lambda(val, name):
          return True
    return False

  def _resolve_container_get_unwrap(
    self, expr: ASTNode
  ) -> tuple[tuple[str, list[str]], ASTNode, ASTNode, bool] | None:
    """Resolves `container.get(key)` on a Map or Array lvalue."""
    if not (
      isinstance(expr, CallNode)
      and isinstance(expr.callee, MemberAccessNode)
      and expr.callee.member == "get"
      and not expr.callee.is_optional
      and len(expr.arguments) == 1
    ):
      return None
    recv = expr.callee.receiver
    recv_t = self.node_types.get(recv)
    while isinstance(recv_t, (RefType, SharedRefType)):
      recv_t = recv_t.inner_type
    if not isinstance(recv_t, (MapType, ArrayType)):
      return None
    recv_res = ArenaChecker.get_lvalue_path(self.symbol_table, recv)
    if not recv_res:
      return None
    arg = expr.arguments[0]
    key_expr = arg.expr
    return (recv_res, recv, key_expr, isinstance(recv_t, ArrayType))

  def _resolve_readonly_container_view_unwrap(
    self, expr: ASTNode
  ) -> tuple[str, list[str]] | None:
    """Resolves `arr.first()` / `arr.last()` on an Array lvalue for read-only
    unwrap freezing (`if let` / `guard let`).
    """
    if not (
      isinstance(expr, CallNode)
      and isinstance(expr.callee, MemberAccessNode)
      and expr.callee.member in ("first", "last")
      and not expr.callee.is_optional
      and not expr.arguments
    ):
      return None
    recv = expr.callee.receiver
    recv_t = self.node_types.get(recv)
    while isinstance(recv_t, (RefType, SharedRefType)):
      recv_t = recv_t.inner_type
    if not isinstance(recv_t, ArrayType):
      return None
    return ArenaChecker.get_lvalue_path(self.symbol_table, recv)

  def _register_unwrap_binding_freeze(
    self,
    binding: HeaderBindingNode,
    freeze_label: str,
    names_and_types: list[tuple[str, Type]] | None = None,
  ) -> list[tuple[str, FrozenLvalue]]:
    """Validates and registers optional-unwrap freezes on source lvalues.

    - For mutable unwraps (`if var` / `guard var`), enforces mutable lvalue,
      `SharedRef`, constant-field/`__proto__`, and aliasing checks, then
      registers a mutable freeze (`is_mutable=True`).
    - For immutable unwraps (`if let` / `guard let`) of non-copyable types
      borrowing an lvalue or container view (SEM-4), registers a read freeze
      (`is_mutable=False`) so mutating/dropping the source while the unwrapped
      reference is live is rejected.
    """
    if not binding.is_unwrap:
      return []

    if not binding.is_mutable:
      bound_pairs = (
        names_and_types
        if names_and_types is not None
        else [
          (
            binding.let_name,
            self.node_types.get(binding, PrimitiveType("none")),
          )
        ]
      )
      non_copy_names = [
        name
        for name, b_type in bound_pairs
        if not b_type.is_implicitly_copyable_type(self.symbol_table)
      ]
      if not non_copy_names:
        return []
      b_res = ArenaChecker.get_lvalue_path(self.symbol_table, binding.expr)
      if not b_res:
        c_info = self._resolve_container_get_unwrap(binding.expr)
        if c_info is not None:
          b_res = c_info[0]
      if not b_res:
        b_res = self._resolve_readonly_container_view_unwrap(binding.expr)
      if not b_res:
        return []
      kind = "guard_let" if "guard" in freeze_label else "if_let"
      canon_root, canon_path = self.canonicalize_lvalue_path(b_res[0], b_res[1])
      result: list[tuple[str, FrozenLvalue]] = []
      for name in non_copy_names:
        holder_sym = self.symbol_table.lookup(name)
        freeze_entry = FrozenLvalue(
          root=canon_root,
          path=canon_path,
          reason=freeze_label,
          kind=kind,
          holder_name=name,
          bind_line=binding.start_line,
          bind_node=binding,
          is_mutable=False,
          holder_symbol=(
            holder_sym if isinstance(holder_sym, VariableSymbol) else None
          ),
        )
        self.symbol_table.current_scope.frozen_lvalues.append(freeze_entry)
        result.append((name, freeze_entry))
      return result

    b_res = ArenaChecker.get_lvalue_path(self.symbol_table, binding.expr)
    container_info = None
    target_lvalue_node = binding.expr
    if not b_res:
      container_info = self._resolve_container_get_unwrap(binding.expr)
      if container_info:
        b_res = container_info[0]
        target_lvalue_node = container_info[1]
    if not b_res:
      immut = BorrowChecker.find_immutable_target_in_chain(
        self, target_lvalue_node
      )
      if immut is not None:
        field_name, owner_label = immut
        if field_name == "__proto__":
          self.error(
            "Mutable optional unwrap ('if var' / 'guard var') cannot borrow "
            "through read-only '__proto__'.",
            node=binding.expr,
          )
        else:
          self.error(
            f"Mutable optional unwrap ('if var' / 'guard var') cannot borrow "
            f"through constant field '{field_name}' of '{owner_label}'.",
            node=binding.expr,
          )
        return []
      self.error(
        "Mutable optional unwrap ('if var' / 'guard var') binds an in-place "
        "reference and requires a mutable lvalue. Use 'if let' / 'guard let' "
        "for non-lvalue temporaries.",
        node=binding.expr,
      )
      return []
    if self.has_shared_ref_base(target_lvalue_node):
      self.error(
        "Mutable optional unwrap ('if var' / 'guard var') cannot borrow "
        "through deeply immutable 'SharedRef'.",
        node=binding.expr,
      )
      return []
    root_sym = BorrowChecker.lookup_lvalue_root_symbol(
      self.symbol_table, b_res[0]
    )
    if isinstance(root_sym, VariableSymbol) and not root_sym.is_mutable:
      self.error(
        f"Mutable optional unwrap ('if var' / 'guard var') requires a mutable "
        f"source lvalue, but '{b_res[0]}' is immutable.",
        node=binding.expr,
      )
      return []
    immut = BorrowChecker.find_immutable_target_in_chain(
      self, target_lvalue_node
    )
    if immut is not None:
      field_name, owner_label = immut
      if field_name == "__proto__":
        self.error(
          "Mutable optional unwrap ('if var' / 'guard var') cannot borrow "
          "through read-only '__proto__'.",
          node=binding.expr,
        )
      else:
        self.error(
          f"Mutable optional unwrap ('if var' / 'guard var') cannot borrow "
          f"through constant field '{field_name}' of '{owner_label}'.",
          node=binding.expr,
        )
      return []
    freeze_reason = self.get_frozen_lvalue_reason(b_res[0], b_res[1])
    if freeze_reason is not None:
      self.error(
        f"Cannot mutably unwrap '{b_res[0]}' while it is frozen by "
        f"{freeze_reason} (mutable aliasing violation).",
        node=binding.expr,
      )
      return []
    if container_info:
      _, recv, key_expr, is_array = container_info
      self.context.writeback_containers[binding] = (recv, key_expr, is_array)
    kind = "guard_var" if "guard" in freeze_label else "if_var"
    canon_root, canon_path = self.canonicalize_lvalue_path(b_res[0], b_res[1])
    holder_sym = self.symbol_table.lookup(binding.let_name)
    freeze_entry = FrozenLvalue(
      root=canon_root,
      path=canon_path,
      reason=freeze_label,
      kind=kind,
      holder_name=binding.let_name,
      bind_line=binding.start_line,
      bind_node=binding,
      is_mutable=True,
      holder_symbol=(
        holder_sym if isinstance(holder_sym, VariableSymbol) else None
      ),
    )
    self.symbol_table.current_scope.frozen_lvalues.append(freeze_entry)
    return [(binding.let_name, freeze_entry)]

  def _type_contains_coroutine(
    self, type_obj: Type | None, _seen: set[int] | None = None
  ) -> bool:
    """Returns True if *type_obj* is or transitively contains a CoroutineType.
    """
    if type_obj is None:
      return False
    if isinstance(type_obj, CoroutineType):
      return True
    if isinstance(type_obj, OptionalType):
      return self._type_contains_coroutine(type_obj.base_type, _seen)
    if isinstance(type_obj, ArrayType):
      return self._type_contains_coroutine(type_obj.element_type, _seen)
    if isinstance(type_obj, MapType):
      return self._type_contains_coroutine(
        type_obj.key_type, _seen
      ) or self._type_contains_coroutine(type_obj.value_type, _seen)
    if isinstance(type_obj, (RefType, SharedRefType, WeakRefType)):
      return self._type_contains_coroutine(type_obj.inner_type, _seen)
    if isinstance(type_obj, StructType):
      seen = set() if _seen is None else _seen
      if id(type_obj) in seen:
        return False
      seen.add(id(type_obj))
      try:
        if any(
          self._type_contains_coroutine(f.field_type, seen)
          for f in type_obj.fields.values()
        ):
          return True
        return any(
          self._type_contains_coroutine(p, seen) for p in type_obj.parent_types
        )
      finally:
        seen.remove(id(type_obj))
    return False

  def _collect_stmt_holder_symbols(self, stmt: ASTNode) -> list[VariableSymbol]:
    """Returns variable symbols defined or mutated by *stmt* (including outer
    holders updated inside nested control-flow blocks) that may carry stack
    borrows (closures or coroutines).
    """
    holders: list[VariableSymbol] = []
    seen_ids: set[int] = set()

    def _add_by_name(name: str, shadowed: frozenset[str]) -> None:
      if name in shadowed:
        return
      sym = BorrowChecker.lookup_lvalue_root_symbol(self.symbol_table, name)
      if isinstance(sym, VariableSymbol) and id(sym) not in seen_ids:
        seen_ids.add(id(sym))
        holders.append(sym)

    def _add_lvalue(expr: ASTNode | None, shadowed: frozenset[str]) -> None:
      if expr is None:
        return
      path = ArenaChecker.get_lvalue_path(self.symbol_table, expr)
      if path is not None:
        _add_by_name(path[0], shadowed)

    def _walk(
      cur: ASTNode | None, shadowed: frozenset[str], is_top: bool
    ) -> frozenset[str]:
      if cur is None:
        return shadowed
      if isinstance(cur, VarDeclNode):
        if is_top:
          for name in cur.names:
            _add_by_name(name, shadowed)
        else:
          return shadowed | frozenset(cur.names)
        return shadowed
      if isinstance(cur, GuardStmtNode):
        _walk(cur.else_block, shadowed, False)
        bound: list[str] = []
        for clause in cur.clauses:
          if clause.binding is not None:
            b_names = clause.binding.let_names or [clause.binding.let_name]
            bound.extend(b_names)
        if is_top:
          for name in bound:
            _add_by_name(name, shadowed)
        else:
          return shadowed | frozenset(bound)
        return shadowed
      if isinstance(cur, AssignmentNode):
        for target in cur.targets:
          _add_lvalue(target, shadowed)
        return shadowed
      if isinstance(cur, ExprStmtNode) and isinstance(cur.expr, CallNode):
        call = cur.expr
        if isinstance(call.callee, MemberAccessNode):
          _add_lvalue(call.callee.receiver, shadowed)
        for arg in call.arguments:
          _add_lvalue(arg.expr, shadowed)
        return shadowed
      if isinstance(cur, BlockNode):
        blk_shadow = shadowed
        for inner in cur.statements:
          blk_shadow = _walk(inner, blk_shadow, False)
        return shadowed
      if isinstance(cur, IfNode):
        then_shadow = shadowed
        for b in cur.bindings:
          then_shadow |= frozenset(b.let_names or [b.let_name])
        _walk(cur.then_block, then_shadow, False)
        _walk(cur.else_block, shadowed, False)
        return shadowed
      if isinstance(cur, WhileNode):
        _walk(cur.block, shadowed, False)
        return shadowed
      if isinstance(cur, ForNode):
        loop_shadow = shadowed
        if cur.key_var:
          loop_shadow |= frozenset([cur.key_var])
        if cur.val_var:
          loop_shadow |= frozenset([cur.val_var])
        _walk(cur.block, loop_shadow, False)
        return shadowed
      if isinstance(cur, MatchExprNode):
        for case in cur.cases:
          if isinstance(case.body, BlockNode):
            _walk(case.body, shadowed, False)
        return shadowed
      return shadowed

    _walk(stmt, frozenset(), True)
    return holders

  def _visit_stmts_with_unwrap_nll(
    self,
    stmts: Sequence[ASTNode],
    initial_freezes: list[tuple[str, FrozenLvalue]] | None = None,
    freeze_scope: Any = None,
  ) -> None:
    """Visits statements with non-lexical lifetime unfreezing for unwraps,
    local borrows, and live closures/coroutines.
    """
    active_scope = freeze_scope or self.symbol_table.current_scope
    pushed_count = 0
    # Each tracked item is [var_name, freeze_entry, last_idx, alias_names].
    tracked: list[list[Any]] = []

    def find_last_use(name: str, start_idx: int) -> tuple[int, bool]:
      last_idx = -1
      for idx in range(start_idx, len(stmts)):
        if self._ast_captures_ident_in_lambda(stmts[idx], name):
          return (len(stmts), True)
        if self._ast_references_ident(stmts[idx], name):
          last_idx = idx
      return (last_idx, False)

    def register_freezes(
      freezes: list[tuple[str, FrozenLvalue]], start_idx: int
    ) -> None:
      nonlocal pushed_count
      for var_name, freeze_entry in freezes:
        last_idx, _captured = find_last_use(var_name, start_idx)
        if last_idx == -1:
          if freeze_entry in active_scope.frozen_lvalues:
            active_scope.frozen_lvalues.remove(freeze_entry)
        else:
          if 0 <= last_idx < len(stmts):
            freeze_entry.last_use_line = stmts[last_idx].start_line
            freeze_entry.last_use_node = stmts[last_idx]
          alias_names: set[str] = {var_name}
          self._active_unwrap_freezes.append(
            (active_scope, alias_names, freeze_entry, self.loop_depth)
          )
          pushed_count += 1
          tracked.append([var_name, freeze_entry, last_idx, alias_names])

    if initial_freezes:
      register_freezes(initial_freezes, 0)

    try:
      for s_idx, stmt in enumerate(stmts):
        prev_pending = self._pending_guard_unwrap_freezes
        self._pending_guard_unwrap_freezes = []
        try:
          self.visit(stmt)
          new_guard_freezes = self._pending_guard_unwrap_freezes
        finally:
          self._pending_guard_unwrap_freezes = prev_pending

        if new_guard_freezes:
          register_freezes(new_guard_freezes, s_idx + 1)

        # Propagate borrows from newly created/updated closures & coroutines:
        # 1. Keep any active unwrap/borrow freeze alive while a live coroutine
        #    or closure borrows that unwrapped binding (SEM-12).
        # 2. Prevent moving variables captured by live closures/coroutines and
        #    mutating variables borrowed by live coroutines (SEM-12).
        for holder_sym in self._collect_stmt_holder_symbols(stmt):
          borrowed_names = set(holder_sym.stack_borrow_symbols)
          closure_caps = set(holder_sym.closure_read_captures) | set(
            holder_sym.closure_mutated_captures
          )
          all_caps = (borrowed_names | closure_caps) - {holder_sym.name}
          if not all_caps:
            continue

          holder_last_idx, _ = find_last_use(holder_sym.name, s_idx + 1)
          body_scope = self.symbol_table.current_scope
          if (
            holder_sym.scope_defined is not None
            and holder_sym.scope_defined is not body_scope
            and holder_sym.scope_defined is not active_scope
          ):
            holder_last_idx = len(stmts)

          for rec in tracked:
            alias_names = rec[3]
            if all_caps & alias_names:
              alias_names.add(holder_sym.name)
              if holder_last_idx > rec[2]:
                rec[2] = holder_last_idx
                if 0 <= holder_last_idx < len(stmts):
                  rec[1].last_use_line = stmts[holder_last_idx].start_line
                  rec[1].last_use_node = stmts[holder_last_idx]
                else:
                  rec[1].last_use_line = None
                  rec[1].last_use_node = None

          if holder_last_idx > s_idx:
            is_coro = self._type_contains_coroutine(holder_sym.symbol_type)
            for b_name in sorted(all_caps):
              b_sym = self.symbol_table.lookup(b_name)
              if not isinstance(b_sym, VariableSymbol):
                continue
              if (
                b_sym.scope_defined is None
                or b_sym.scope_defined.parent is None
              ):
                continue
              b_is_copyable = b_sym.symbol_type.is_implicitly_copyable_type(
                self.symbol_table
              )
              if (
                b_is_copyable
                and not b_sym.is_mutable
                and b_name not in borrowed_names
              ):
                continue
              canon_root, canon_path = self.canonicalize_lvalue_path(b_name, [])
              if is_coro and b_name in borrowed_names:
                kind = "coroutine_borrow"
                reason = f"live coroutine '{holder_sym.name}'"
              else:
                kind = "stack_borrow_move_only"
                reason = f"live closure '{holder_sym.name}'"
              existing = None
              for rec in tracked:
                fe = rec[1]
                if (
                  fe.holder_symbol is holder_sym
                  and fe.root == canon_root
                  and fe.path == canon_path
                  and fe.kind == kind
                ):
                  existing = rec
                  break
              if existing is not None:
                if holder_last_idx > existing[2]:
                  existing[2] = holder_last_idx
                  if 0 <= holder_last_idx < len(stmts):
                    existing[1].last_use_line = stmts[
                      holder_last_idx
                    ].start_line
                    existing[1].last_use_node = stmts[holder_last_idx]
                  else:
                    existing[1].last_use_line = None
                    existing[1].last_use_node = None
              else:
                freeze_entry = FrozenLvalue(
                  root=canon_root,
                  path=canon_path,
                  reason=reason,
                  kind=kind,
                  holder_name=holder_sym.name,
                  bind_line=stmt.start_line,
                  bind_node=stmt,
                  last_use_line=(
                    stmts[holder_last_idx].start_line
                    if 0 <= holder_last_idx < len(stmts)
                    else None
                  ),
                  last_use_node=(
                    stmts[holder_last_idx]
                    if 0 <= holder_last_idx < len(stmts)
                    else None
                  ),
                  is_mutable=False,
                  holder_symbol=holder_sym,
                )
                active_scope.frozen_lvalues.append(freeze_entry)
                alias_set: set[str] = {holder_sym.name}
                self._active_unwrap_freezes.append(
                  (active_scope, alias_set, freeze_entry, self.loop_depth)
                )
                pushed_count += 1
                tracked.append(
                  [holder_sym.name, freeze_entry, holder_last_idx, alias_set]
                )

        for rec in tracked:
          freeze_entry = rec[1]
          last_idx = rec[2]
          if last_idx == s_idx and freeze_entry in active_scope.frozen_lvalues:
            active_scope.frozen_lvalues.remove(freeze_entry)
      for s_idx, stmt in enumerate(stmts):
        if isinstance(stmt, GuardStmtNode):
          check_guard_contains_access(self, stmt, stmts[s_idx + 1 :])
      check_block_copy_writeback_antipatterns(self, stmts)
      check_block_test_size_before_index(self, stmts)
    finally:
      if pushed_count > 0:
        del self._active_unwrap_freezes[
          len(self._active_unwrap_freezes) - pushed_count :
        ]

  def visit_GuardStmtNode(self, node: GuardStmtNode) -> Type:
    """Type-checks `guard` statements and promotes unwrapped bindings to outer
    scope.
    """
    outer_scope = self.symbol_table.current_scope
    pre_clause_symbols = dict(outer_scope.symbols)
    guard_freezes: list[tuple[str, FrozenLvalue]] = []
    for clause in node.clauses:
      if clause.binding:
        freeze_label = (
          "active 'guard var' unwrap"
          if clause.binding.is_mutable
          else "active 'guard let' unwrap"
        )
        unwrap_entries = self._bind_header_binding(
          clause.binding,
          node,
          freeze_label,
          "Cannot unwrap non-optional type '{expr_t}' in guard clause.",
        )
        if unwrap_entries:
          guard_freezes.extend(unwrap_entries)
      elif clause.condition:
        cond_t = self.visit(clause.condition)
        if cond_t != PrimitiveType("bool"):
          self.error(f"Guard condition must be of type 'bool', got '{cond_t}'.")

    post_clause_symbols = dict(outer_scope.symbols)

    # Temporarily release freezes and hide newly bound guard vars while checking
    # `else`.
    if guard_freezes:
      for _, freeze_entry in guard_freezes:
        if freeze_entry in outer_scope.frozen_lvalues:
          outer_scope.frozen_lvalues.remove(freeze_entry)

    pre_else_moved = set(self.moved_symbols)
    pre_else_uninit = set(self.uninitialized_symbols)
    pre_else_init_fields = set(self.initialized_fields)
    pre_else_assigned_arenas = set(self._init_assigned_arena_fields)
    pre_else_used_arenas = set(self._init_used_arena_fields)
    outer_scope.symbols = pre_clause_symbols
    pre_else_arena = self._snapshot_arena_state()
    try:
      self.symbol_table.enter_scope()
      try:
        self.visit(node.else_block)
      finally:
        self.symbol_table.exit_scope()
    finally:
      outer_scope.symbols = post_clause_symbols

    if node.else_block is not None and self._block_terminates(node.else_block):
      self._restore_moved_symbols(pre_else_moved)
      self.uninitialized_symbols = pre_else_uninit
      self.initialized_fields = pre_else_init_fields
      self._init_assigned_arena_fields = pre_else_assigned_arenas
      self._init_used_arena_fields = pre_else_used_arenas
      self._restore_arena_state(pre_else_arena)
    else:
      self.error(
        "Guard else block must terminate control flow (via return, break, or "
        "continue)."
      )

    if guard_freezes:
      for _, freeze_entry in guard_freezes:
        outer_scope.frozen_lvalues.append(freeze_entry)
      if self._pending_guard_unwrap_freezes is not None:
        self._pending_guard_unwrap_freezes.extend(guard_freezes)

    return PrimitiveType("none")
