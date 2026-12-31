"""Pattern matching and match-expression semantic visitor.

Extracted from `sapphire/semantics/control_flow_visitor.py`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sapphire.parser.ast import (
  ASTNode,
  BlockNode,
  BreakNode,
  ContinueNode,
  EllipsisPatternNode,
  ExprStmtNode,
  IdentifierNode,
  IfNode,
  LiteralNode,
  MatchExprNode,
  MemberAccessNode,
  ReturnNode,
  YieldNode,
)
from sapphire.semantics.symbol_table import (
  EnumSymbol,
  EnumType,
  MapType,
  ModuleSymbol,
  NoneType,
  OptionalType,
  PrimitiveType,
  Type,
  VariableSymbol,
)

if TYPE_CHECKING:
  from sapphire.semantics.type_checker import TypeChecker as _TypeCheckerBase
else:
  _TypeCheckerBase = object


class MatchVisitorMixin(_TypeCheckerBase):
  """Validates `match` patterns, arm bodies, exhaustiveness, and result types.
  """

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
    return any(self._stmt_always_yields(stmt) for stmt in block.statements)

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

  def _check_enum_match_pattern(
    self,
    pattern: Any,
    subject_type: EnumType,
    seen_enum_variants: set[str],
  ) -> None:
    """Validates an enum match pattern and records statically covered variants.
    """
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
      elif self._is_enum_type_ref(pattern) is not None:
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

  def _check_optional_match_pattern(
    self,
    pattern: Any,
    subject_type: OptionalType,
    seen_enum_variants: set[str],
    bool_flags: list[bool],
    opt_flags: list[bool],
  ) -> None:
    """Validates a pattern against an optional subject type `T?`."""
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
      self._check_enum_match_pattern(pattern, subject_type, seen_enum_variants)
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
      self._check_optional_match_pattern(
        pattern, subject_type, seen_enum_variants, bool_flags, opt_flags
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
    self,
    case: Any,
    is_stmt: bool,
    case_types: list[Type],
    match_node: MatchExprNode | None = None,
  ) -> tuple[bool, bool]:
    """Type-checks a single match case body.

    Returns `(arm_diverges, has_unyielded_block)`.
    """
    if is_stmt:
      self._visit_branch_with_nll_unfreeze(case.body, branch_owner=match_node)
      arm_diverges = (
        self._block_terminates(case.body)
        if isinstance(case.body, BlockNode)
        else self._statement_terminates(case.body)
      )
      case_types.append(NoneType())
      return arm_diverges, False

    # Disambiguate `{}` in value-producing match arms: when the expected type
    # is a `Map` (or `Map?`), treat an empty block as an empty map literal.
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
      self._visit_branch_with_nll_unfreeze(case.body, branch_owner=match_node)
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
    expr_type = self._visit_branch_with_nll_unfreeze(
      case.body, branch_owner=match_node
    )
    self._check_value_ownership_transfer(case.body, expr_type, node=case.body)
    case_types.append(expr_type)
    return False, False

  def _report_missing_match_cases(
    self, subject_desc: str, missing: list[str], hint: str
  ) -> bool:
    """Reports missing match cases deterministically; returns False if any."""
    if not missing:
      return True
    label = "Missing case" if len(missing) == 1 else "Missing cases"
    self.error(
      f"Match expression for {subject_desc} is not exhaustive. "
      f"{label}: {', '.join(missing)}.",
      hint=hint,
    )
    return False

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
      missing = [
        f"'{v}'" for v in subject_type.variants if v not in seen_enum_variants
      ]
      return self._report_missing_match_cases(
        f"enum '{subject_type.name}'",
        missing,
        f"Add arms for the missing '{subject_type.name}' variant(s) or "
        "a wildcard fallback arm ('... -> ...').",
      )
    if isinstance(subject_type, PrimitiveType) and subject_type.name == "bool":
      missing_bool = [
        lbl
        for idx, lbl in enumerate(("'true'", "'false'"))
        if not bool_flags[idx]
      ]
      return self._report_missing_match_cases(
        "bool",
        missing_bool,
        "Cover both 'true' and 'false' or add a wildcard '...' arm.",
      )
    if isinstance(subject_type, OptionalType):
      base = subject_type.base_type
      # Optional enums and bools enumerate exact missing cases; open types
      # require a wildcard arm.
      if isinstance(base, EnumType):
        missing_opt = (["'none'"] if not opt_flags[0] else []) + [
          f"'{base.name}.{v}'"
          for v in base.variants
          if v not in seen_enum_variants
        ]
        return self._report_missing_match_cases(
          f"optional '{subject_type}'",
          missing_opt,
          "Add the missing case(s) or a wildcard '...' arm.",
        )
      if isinstance(base, PrimitiveType) and base.name == "bool":
        missing_opt_bool = (["'none'"] if not opt_flags[0] else []) + [
          lbl
          for idx, lbl in enumerate(("'true'", "'false'"))
          if not bool_flags[idx]
        ]
        return self._report_missing_match_cases(
          f"optional '{subject_type}'",
          missing_opt_bool,
          "Add the missing case(s) or a wildcard '...' arm.",
        )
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
          f"Incompatible types in match branches: '{result_type}' and '{t}'.",
          code="E_TYPE_MISMATCH",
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
        case, is_stmt, case_types, match_node=node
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
