"""Lvalue mutability, member projection, and index assignment checks.

Extracted from `sapphire/semantics/stmt_visitor.py`.
"""

from __future__ import annotations

from sapphire.common.diagnostics import (
  ImmutableFieldFix,
  ImmutableMethodFix,
  ImmutableVarFix,
  format_did_you_mean_hint,
)
from sapphire.common.error_codes import ErrorCode
from sapphire.parser.ast import (
  ASTNode,
  IdentifierNode,
  IndexExprNode,
  MemberAccessNode,
  MoveNode,
)
from sapphire.semantics.borrow_checker import BorrowChecker
from sapphire.semantics.control_flow_visitor import ControlFlowVisitorMixin
from sapphire.semantics.symbol_table import (
  ArrayType,
  ErrorType,
  MapType,
  PrimitiveType,
  RefType,
  StructType,
  TraitType,
  Type,
  VariableSymbol,
)


class LvalueCheckerMixin(ControlFlowVisitorMixin):
  """Validates assignment lvalue targets (identifiers, fields, indices)."""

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
      self.error(
        f"Cannot assign to member '{node.member}' on value of type "
        f"'{receiver_type}'.",
        node=node,
      )
      return PrimitiveType("none")

    if node.member == "__proto__":
      self.error(
        "Cannot assign to read-only '__proto__' property.",
        node=node,
      )
      return ErrorType()

    if (
      receiver_type.get_static_field(node.member, self.symbol_table) is not None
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
        hint=format_did_you_mean_hint(node.member, receiver_type.fields),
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
    if not field.is_mutable and not (
      (self.is_in_init or self.is_in_clone_init) and is_direct_self
    ):
      rname = receiver_type.name
      self.error(
        f"Cannot assign to constant field '{node.member}' of '{rname}'.",
        node=node, code=ErrorCode.E_IMMUTABLE_ASSIGN,
        data=ImmutableFieldFix(rname, node.member),
      )

    immut = BorrowChecker.find_immutable_target_in_chain(self, node.receiver)
    if immut is not None:
      msg = (
        f"Cannot assign to field '{node.member}' through constant field "
        f"'{immut[0]}' of '{immut[1]}'."
      )
      fix = ImmutableFieldFix(immut[1], immut[0])
      self.error(msg, node=node, code=ErrorCode.E_IMMUTABLE_ASSIGN, data=fix)
    else:
      self._check_member_root_mutability(node)
    return field.field_type

  def _check_member_root_mutability(self, node: MemberAccessNode) -> None:
    """Checks that the root binding of a field assignment is mutable."""
    lval = BorrowChecker.get_lvalue_path(self.symbol_table, node.receiver)
    if lval is None:
      self._error_temp_mutation(f"field '{node.member}'", node)
      return
    root_name = lval[0]
    if root_name == "self":
      self_sym = self.symbol_table.lookup("self")
      if isinstance(self_sym, VariableSymbol) and not self_sym.is_mutable:
        self.error(
          f"Cannot mutate field '{node.member}' within an immutable "
          "method. Declare the method with 'var func' to allow mutation "
          "of 'self'.",
          node=node,
          code=ErrorCode.E_IMMUTABLE_ASSIGN,
          data=ImmutableMethodFix(),
        )
      return
    root_sym = BorrowChecker.lookup_lvalue_root_symbol(
      self.symbol_table, root_name
    )
    if isinstance(root_sym, VariableSymbol) and not root_sym.is_mutable:
      kind = "Ref " if isinstance(root_sym.symbol_type, RefType) else "struct "
      self.error(
        f"Cannot mutate field '{node.member}' of constant {kind}"
        f"variable '{root_name}'.",
        node=node,
        code=ErrorCode.E_IMMUTABLE_ASSIGN,
        hint=self._closure_capture_mutation_hint(root_sym),
        data=ImmutableVarFix(var_name=root_name),
      )

  @staticmethod
  def _closure_capture_mutation_hint(sym: VariableSymbol) -> str | None:
    """Suggests SharedRef<T> when mutating an immutable closure capture."""
    if not getattr(sym, "is_closure_capture", False):
      return None
    return (
      "Captured closure bindings are immutable; wrap shared mutable state "
      "in 'SharedRef<T>' or pass a 'var' parameter."
    )

  def _error_temp_mutation(
    self, target_desc: str, node: ASTNode, *, noun: str = "value"
  ) -> None:
    """Reports an attempted mutation on a temporary expression."""
    prep = "on" if noun == "value" else "of"
    self.error(
      f"Cannot assign to {target_desc} {prep} a temporary value.",
      node=node,
      code=ErrorCode.E_IMMUTABLE_ASSIGN,
      hint=f"Assign the {noun} to a 'var' variable before mutating it.",
    )

  def _check_index_root_mutability(
    self, node: IndexExprNode, is_array: bool
  ) -> None:
    """Checks that the container root of an index assignment is mutable."""
    lval = BorrowChecker.get_lvalue_path(self.symbol_table, node.array)
    if lval is None:
      self._error_temp_mutation(
        "index" if is_array else "key", node, noun="collection"
      )
      return
    root_name = lval[0]
    root_sym = BorrowChecker.lookup_lvalue_root_symbol(
      self.symbol_table, root_name
    )
    if not (isinstance(root_sym, VariableSymbol) and not root_sym.is_mutable):
      return
    if root_name == "self":
      self.error(
        "Cannot mutate collection element within an immutable method. "
        "Declare the method with 'var func' to allow mutation of 'self'.",
        node=node,
        code=ErrorCode.E_IMMUTABLE_ASSIGN,
        data=ImmutableMethodFix(),
      )
      return
    noun = "index" if is_array else "key"
    default_kind = "array " if is_array else "map "
    kind = "Ref " if isinstance(root_sym.symbol_type, RefType) else default_kind
    self.error(
      f"Cannot assign to {noun} of constant {kind}'{root_name}'.",
      node=node,
      code=ErrorCode.E_IMMUTABLE_ASSIGN,
      hint=self._closure_capture_mutation_hint(root_sym),
      data=ImmutableVarFix(var_name=root_name),
    )

  def _check_index_lvalue(self, node: IndexExprNode) -> Type:
    """Validates mutability and index types for an Array or Map subscript
    lvalue.
    """
    if self._has_optional_chaining(node.array):
      self.error(
        "Cannot assign through optional chaining '?.'; unwrap the optional "
        "with 'if var' or 'guard var' first.",
        node=node,
        code=ErrorCode.E_INVALID_OPTIONAL,
      )
      return ErrorType()

    container_type = self.visit(node.array)
    if self.has_shared_ref_base(node.array):
      self.error(
        "Cannot mutate through deeply immutable 'SharedRef'.",
        node=node,
        code=ErrorCode.E_IMMUTABLE_ASSIGN,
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
          code=ErrorCode.E_IMMUTABLE_ASSIGN,
          data=ImmutableFieldFix(immut_struct, immut_field),
        )
      else:
        self._check_index_root_mutability(node, is_array)

      index_type = self.visit(node.index)
      if is_array:
        if index_type != PrimitiveType("int"):
          self.error(
            f"Array index must be of type 'int', got '{index_type}'.",
            node=node,
            code=ErrorCode.E_TYPE_MISMATCH,
          )
        self._check_array_bounds(node, container_type)
        return container_type.element_type
      if not index_type.is_compatible(container_type.key_type):
        self.error(
          f"Map index type '{index_type}' is not compatible with key type "
          f"'{container_type.key_type}'.",
          node=node.index,
          code=ErrorCode.E_TYPE_MISMATCH,
        )
      return container_type.value_type

    self.error(
      f"Cannot index into value of type '{container_type}'; "
      "only arrays and maps support indexing.",
      node=node,
      code=ErrorCode.E_INVALID_COLLECTION,
    )
    return PrimitiveType("none")

  def _check_ident_lvalue(self, node: IdentifierNode) -> Type:
    """Checks direct variable reassignment targets."""
    if node.name == "self":
      self.error(
        "Cannot reassign 'self' directly; mutate fields on 'self' instead.",
        node=node,
        code=ErrorCode.E_IMMUTABLE_ASSIGN,
      )
      sym = self.symbol_table.lookup("self")
      return sym.symbol_type if sym else PrimitiveType("none")
    sym = self.symbol_table.lookup(node.name)
    if not sym:
      self.error(
        f"Undefined identifier '{node.name}'.",
        node=node,
        code=ErrorCode.E_UNDEFINED_SYMBOL,
      )
      return PrimitiveType("none")
    if not isinstance(sym, VariableSymbol):
      self.error(
        f"Identifier '{node.name}' is not a mutable variable.",
        node=node,
        code=ErrorCode.E_IMMUTABLE_ASSIGN,
      )
      return sym.symbol_type
    if sym.is_borrowed_local:
      self.error(
        f"Cannot reassign borrowed local variable '{node.name}'; mutate "
        f"fields on '{node.name}' or assign to the source directly.",
        node=node,
        code=ErrorCode.E_IMMUTABLE_ASSIGN,
      )
      return sym.symbol_type
    if sym.is_parameter and isinstance(sym.symbol_type, TraitType):
      self.error(
        f"Cannot reassign 'var' trait parameter '{node.name}' directly; "
        "invoke mutating trait methods on it instead.",
        node=node,
        code=ErrorCode.E_IMMUTABLE_ASSIGN,
      )
      return sym.symbol_type
    if not sym.is_mutable:
      self.error(
        f"Cannot assign to constant variable '{node.name}'.",
        node=node,
        code=ErrorCode.E_IMMUTABLE_ASSIGN,
        hint=self._closure_capture_mutation_hint(sym),
        data=ImmutableVarFix(var_name=node.name),
      )
    return sym.symbol_type

  def _check_lvalue(
    self, node: ASTNode, assign_node: ASTNode | None = None
  ) -> Type:
    """Checks that an AST node is a mutable lvalue and returns its resolved
    type.
    """
    res = BorrowChecker.get_lvalue_path(self.symbol_table, node)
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
          code=ErrorCode.E_FROZEN_LVALUE,
          hint=self.format_frozen_lvalue_hint(frozen),
          related=self.build_frozen_lvalue_related(frozen),
          data=self.build_frozen_lvalue_data(frozen),
        )

    if isinstance(node, IdentifierNode):
      return self._check_ident_lvalue(node)
    if isinstance(node, MemberAccessNode):
      return self._check_member_lvalue(node)
    if isinstance(node, IndexExprNode):
      return self._check_index_lvalue(node)

    self.error(
      "Invalid assignment target; left-hand side must be a mutable variable, "
      "field, or collection element.",
      node=node,
      code=ErrorCode.E_IMMUTABLE_ASSIGN,
    )
    return PrimitiveType("none")
