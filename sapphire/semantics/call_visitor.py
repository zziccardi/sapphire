"""Call, argument, and aliasing visitors for TypeChecker."""

from typing import Any

from sapphire.parser.ast import (
  ArgumentNode,
  ASTNode,
  CallNode,
  IdentifierNode,
  LiteralNode,
  MemberAccessNode,
  TraitMemberNode,
  TypeNode,
)
from sapphire.semantics.arena_checker import ArenaChecker
from sapphire.semantics.borrow_checker import BorrowChecker
from sapphire.semantics.builtin_calls import (
  check_constructor_call,
  check_heap_box_constructor,
  try_check_builtin_call,
)
from sapphire.semantics.call_arg_checker import CallArgCheckerMixin
from sapphire.semantics.generic_call_inference import (
  try_monomorphize_generic_call,
  type_to_type_node,
  unify_generic_type,
)
from sapphire.semantics.reentrancy_checker import check_module_var_reentrancy
from sapphire.semantics.symbol_table import (
  VOID_TYPE,
  CoroutineType,
  ErrorType,
  FunctionType,
  MultiReturnType,
  OptionalType,
  RangeType,
  RefType,
  SharedRefType,
  StructType,
  TraitType,
  Type,
  VariableSymbol,
  is_void_or_none_return,
  is_void_type,
)


class CallVisitorMixin(CallArgCheckerMixin):
  """Provides AST visitor methods for calls, arguments, and member access."""

  def _get_lvalue_path(self, node: ASTNode) -> tuple[str, list[str]] | None:
    """Resolves an AST node to its root variable name and field path if it is an
    lvalue.
    """
    return BorrowChecker.get_lvalue_path(self.symbol_table, node)

  def _is_reference_type(self, type_obj: Type) -> bool:
    """Returns True if the type is passed by reference (non-primitive)."""
    return BorrowChecker.is_reference_type(type_obj)

  def _check_aliasing(
    self, node: CallNode, signature: FunctionType, is_constructor: bool
  ) -> None:
    """Verifies that non-primitive arguments do not conflict due to mutability
    aliasing.
    """
    BorrowChecker.check_aliasing(self, node, signature, is_constructor)

  def _unify_generic_type(
    self, param_t: Type, arg_t: Type, inferred_map: dict[str, Type]
  ) -> None:
    """Recursively unifies generic type parameters in *param_t* against *arg_t*.
    """
    unify_generic_type(self, param_t, arg_t, inferred_map)

  def _type_to_type_node(self, t: Type) -> TypeNode:
    """Converts a resolved semantic Type into a structured AST TypeNode."""
    return type_to_type_node(self, t)

  def _try_monomorphize_generic_call(self, node: CallNode) -> None:
    """Resolves and monomorphizes calls to generic functions when applicable."""
    try_monomorphize_generic_call(self, node)

  def _is_mutating_collection_call(
    self, node: CallNode, member_res: Any
  ) -> bool:
    """Returns True if an array or map builtin method call mutates its
    receiver.
    """
    if not isinstance(node.callee, MemberAccessNode):
      return False
    member = node.callee.member
    if member_res.is_array_method:
      if member in ("push", "pop", "insert", "remove", "clear", "swap"):
        return True
      in_place_pos = {"reverse": 0, "map": 1, "filter": 1, "sort": 2}.get(
        member
      )
      if in_place_pos is not None:
        in_place_arg = next(
          (a for a in node.arguments if a.name == "in_place"),
          node.arguments[in_place_pos]
          if len(node.arguments) > in_place_pos
          and node.arguments[in_place_pos].name is None
          else None,
        )
        if in_place_arg is not None and not (
          isinstance(in_place_arg.expr, LiteralNode)
          and in_place_arg.expr.value is False
        ):
          return True
    elif member_res.is_map_method:
      return member in ("insert", "get_or_insert", "remove", "clear")
    return False

  def _try_check_builtin_call(self, node: CallNode) -> Type | None:
    """Handles special-cased builtin calls (String.from, Enum.from, Ref, etc.).
    """
    return try_check_builtin_call(self, node)

  def _check_heap_box_constructor(
    self, node: CallNode, is_shared: bool
  ) -> Type:
    """Validates Ref() and SharedRef() heap-box constructors."""
    return check_heap_box_constructor(self, node, is_shared=is_shared)

  def _check_constructor_call(
    self, node: CallNode, callee_type: StructType
  ) -> tuple[StructType, FunctionType | None]:
    """Validates struct/proto constructor calls and `in <arena>` clauses."""
    return check_constructor_call(self, node, callee_type)

  def _check_module_var_reentrancy(
    self,
    node: CallNode,
    signature: FunctionType | None = None,
    is_constructor: bool = False,
  ) -> None:
    """Rejects passing mutable non-primitive globals that the callee mutates
    (or reads when passed mutably).
    """
    check_module_var_reentrancy(
      self, node, signature=signature, is_constructor=is_constructor
    )

  def _collect_coroutine_call_borrows(
    self, node: CallNode, signature: FunctionType | None = None
  ) -> None:
    """Records local stack variables borrowed by a returned Coroutine<T>."""
    coro_borrows: set[str] = set()
    if isinstance(node.callee, MemberAccessNode):
      r_path = BorrowChecker.get_lvalue_path(
        self.symbol_table, node.callee.receiver
      )
      if r_path:
        root, _ = r_path
        r_sym = self.symbol_table.lookup(root)
        if (
          isinstance(r_sym, VariableSymbol)
          and r_sym.scope_defined is not None
          and r_sym.scope_defined.parent is not None
        ):
          coro_borrows.add(r_sym.name)
          coro_borrows.update(r_sym.stack_borrow_symbols)
      coro_borrows.update(
        BorrowChecker.collect_stack_borrow_symbols(
          self.symbol_table, node.callee.receiver, self
        )
      )

    expected_param_types: list[Type] = (
      list(signature.param_types) if signature is not None else []
    )
    expected_param_names: list[str] = (
      list(signature.param_names)
      if signature is not None and signature.param_names
      else []
    )
    expected_param_muts: list[bool] = (
      list(signature.param_mutabilities)
      if signature is not None and signature.param_mutabilities
      else []
    )
    callee_res = (
      self.context.get_member(node.callee)
      if isinstance(node.callee, MemberAccessNode)
      else None
    )
    is_qualified_anc = (
      callee_res is not None and callee_res.is_qualified_ancestor_call
    )
    has_implicit_self = (
      signature is not None
      and signature.has_self
      and not is_qualified_anc
      and isinstance(node.callee, MemberAccessNode)
      and bool(expected_param_names)
      and expected_param_names[0] == "self"
      and len(expected_param_types) == len(expected_param_names)
    )
    if has_implicit_self:
      expected_param_types = expected_param_types[1:]
      expected_param_names = expected_param_names[1:]
      expected_param_muts = (
        expected_param_muts[1:] if expected_param_muts else []
      )

    for idx, arg in enumerate(node.arguments):
      param_idx = idx
      if arg.name and expected_param_names and arg.name in expected_param_names:
        param_idx = expected_param_names.index(arg.name)
      param_type = (
        expected_param_types[param_idx]
        if param_idx < len(expected_param_types)
        else None
      )
      param_is_var = (
        expected_param_muts[param_idx]
        if param_idx < len(expected_param_muts)
        else False
      )
      a_path = BorrowChecker.get_lvalue_path(self.symbol_table, arg.expr)
      if a_path:
        root, _ = a_path
        a_sym = self.symbol_table.lookup(root)
        if (
          isinstance(a_sym, VariableSymbol)
          and a_sym.scope_defined is not None
          and a_sym.scope_defined.parent is not None
        ):
          eff_type = param_type if param_type is not None else a_sym.symbol_type
          is_value_copyable = eff_type is not None and (
            (
              eff_type.is_implicitly_copyable_type(self.symbol_table)
              and not ArenaChecker.type_contains_proto(eff_type)
            )
            or eff_type.is_shared_ref_lvalue_type()
          )
          is_borrowed = (
            param_is_var
            or (
              BorrowChecker.is_reference_type(eff_type)
              and not is_value_copyable
            )
            or (signature is None and a_sym.is_mutable)
          )
          if is_borrowed:
            coro_borrows.add(a_sym.name)
            coro_borrows.update(a_sym.stack_borrow_symbols)
      coro_borrows.update(
        BorrowChecker.collect_stack_borrow_symbols(
          self.symbol_table, arg.expr, self
        )
      )
    self.context.stack_borrow_symbols[node] = coro_borrows

  def _is_mutating_method_call(self, node: CallNode) -> bool:
    """Returns True if *node* invokes a mutating (`var`) method on a struct,
    trait, or coroutine receiver.
    """
    if not isinstance(node.callee, MemberAccessNode):
      return False
    callee_res = self.context.get_member(node.callee)
    if callee_res is not None and callee_res.is_qualified_ancestor_call:
      return False
    recv_t = self.node_types.get(node.callee.receiver)
    if isinstance(recv_t, OptionalType):
      recv_t = recv_t.base_type
    if isinstance(recv_t, (RefType, SharedRefType)):
      recv_t = recv_t.inner_type
    if isinstance(recv_t, StructType):
      method = recv_t.get_method(node.callee.member, self.symbol_table)
      return bool(method and method.modifier == "var")
    if isinstance(recv_t, TraitType):
      trait_fn = recv_t.methods.get(node.callee.member)
      return bool(
        trait_fn
        and isinstance(trait_fn.ast_decl, TraitMemberNode)
        and trait_fn.ast_decl.modifier == "var"
      )
    if isinstance(recv_t, CoroutineType):
      return node.callee.member in ("step", "reset")
    return False

  def _validate_qualified_ancestor_call(
    self, node: CallNode, callee_type: FunctionType
  ) -> Type | None:
    """Validates that a qualified ancestor call passes `self` first.

    Returns the fallback return type when an error is emitted (to short-circuit
    regular argument checking), or `None` when the call is valid or not a
    qualified ancestor call.
    """
    if not isinstance(node.callee, MemberAccessNode):
      return None
    callee_res = self.context.get_member(node.callee)
    if callee_res is None or not callee_res.is_qualified_ancestor_call:
      return None
    if (
      node.arguments
      and node.arguments[0].name is None
      and isinstance(node.arguments[0].expr, IdentifierNode)
      and node.arguments[0].expr.name == "self"
    ):
      return None
    anc_t = callee_res.qualified_ancestor_type
    anc_name = anc_t.name if isinstance(anc_t, StructType) else "Ancestor"
    self.error(
      f"Qualified ancestor call '{anc_name}.{node.callee.member}' "
      "must pass 'self' as the first positional argument.",
      node=node,
    )
    rets = callee_type.return_types
    if len(rets) > 1:
      return MultiReturnType(rets)
    return rets[0] if rets else VOID_TYPE

  def visit_CallNode(self, node: CallNode) -> Type:
    """Type-checks function, method, constructor, and builtin calls."""
    self._try_monomorphize_generic_call(node)

    # Mark MemberAccessNode as a call target so qualified ancestor checks pass.
    if isinstance(node.callee, MemberAccessNode):
      self.context.get_or_create_member(node.callee).is_call = True
    callee_type = self.visit(node.callee)

    builtin_res = self._try_check_builtin_call(node)
    if builtin_res is not None:
      if is_void_or_none_return(builtin_res):
        return VOID_TYPE
      if (
        isinstance(node.callee, MemberAccessNode)
        and node.callee.is_optional
        and not isinstance(builtin_res, OptionalType)
      ):
        builtin_res = OptionalType(builtin_res)
      return builtin_res

    signature: FunctionType | None = None
    is_constructor = False
    testing_ret_type: Type | None = None
    if isinstance(callee_type, StructType):
      if not self._is_struct_type_receiver(node.callee):
        self.error(
          f"Cannot call instance of struct '{callee_type.name}'; target is "
          "not callable.",
          node=node.callee,
        )
        return ErrorType()
      is_constructor = True
      callee_type, signature = self._check_constructor_call(node, callee_type)
      if signature is None:
        return callee_type
    else:
      if isinstance(callee_type, ErrorType):
        return ErrorType()
      if not isinstance(callee_type, FunctionType):
        self.error("Target is not callable.", node=node.callee)
        return ErrorType()
      signature = callee_type
      anc_err_ret = self._validate_qualified_ancestor_call(node, callee_type)
      if anc_err_ret is not None:
        return anc_err_ret
      if signature.is_testing_assertion:
        testing_ret_type = self._check_testing_assertion_call(
          node.arguments, callee_node=node.callee, call_node=node
        )
      else:
        self._check_arguments(
          node.arguments, signature, callee_node=node.callee, call_node=node
        )

    if (
      not is_constructor
      and isinstance(node.callee, MemberAccessNode)
      and self._is_mutating_method_call(node)
    ):
      encap = self._find_encapsulated_field_in_chain(node.callee.receiver)
      if encap is not None:
        self._emit_encapsulation_error(encap[0], encap[1], node)

    if signature:
      self._check_aliasing(node, signature, is_constructor)
      BorrowChecker.check_call_var_sink_escape(
        self, node, signature, is_constructor
      )

    self._check_module_var_reentrancy(
      node, signature=signature, is_constructor=is_constructor
    )
    if is_constructor:
      return callee_type

    ret_type = (
      testing_ret_type
      if testing_ret_type is not None
      else (signature.return_type if signature.return_types else VOID_TYPE)
    )
    if is_void_type(ret_type):
      return VOID_TYPE
    if (
      isinstance(node.callee, MemberAccessNode)
      and node.callee.is_optional
      and not isinstance(ret_type, OptionalType)
    ):
      ret_type = OptionalType(ret_type)
    if isinstance(ret_type, CoroutineType):
      self._collect_coroutine_call_borrows(node, signature)
    return ret_type

  def _check_arguments(
    self,
    arguments: list[ArgumentNode],
    signature: FunctionType,
    is_constructor: bool = False,
    callee_node: ASTNode | None = None,
    call_node: CallNode | None = None,
  ) -> None:
    """Matches argument lists against signatures and canonicalizes call
    metadata.
    """
    if signature.is_testing_assertion:
      seen_named = False
      for arg in arguments:
        if arg.name:
          seen_named = True
        elif seen_named:
          self.error(
            "Positional argument cannot follow a named argument.",
            node=arg,
          )
        self._visit_call_arg_expr(arg.expr, None)
      return

    if (
      isinstance(callee_node, IdentifierNode)
      and callee_node.name == "range"
      and isinstance(signature.return_type, RangeType)
      and signature.ast_decl is None
    ):
      self._check_range_arguments(arguments, call_node=call_node)
      return

    (
      expected_param_types,
      expected_param_names,
      expected_mutabilities,
      expected_moves,
      has_implicit_self,
    ) = self._slice_signature_params(signature, callee_node, is_constructor)

    has_named_params = signature.has_named_params
    num_params = len(expected_param_types)
    min_required = max(0, num_params - signature.num_defaults)
    if len(arguments) < min_required:
      self.error(
        f"Not enough arguments passed to call. "
        f"Expected at least {min_required}, got {len(arguments)}."
      )
      for idx, arg in enumerate(arguments):
        p_idx = None
        if arg.name and has_named_params and arg.name in expected_param_names:
          p_idx = expected_param_names.index(arg.name)
        elif not arg.name and idx < num_params:
          p_idx = idx
        exp_t = expected_param_types[p_idx] if p_idx is not None else None
        self._visit_call_arg_expr(arg.expr, exp_t)
      return

    seen_named = False
    bound_slots: dict[int, ArgumentNode] = {}
    arg_param_indices: list[int | None] = []
    has_binding_error = False

    for idx, arg in enumerate(arguments):
      param_idx, seen_named, arg_err = self._bind_call_argument(
        idx,
        arg,
        seen_named=seen_named,
        has_named_params=has_named_params,
        expected_param_names=expected_param_names,
        num_params=num_params,
        bound_slots=bound_slots,
      )
      has_binding_error = has_binding_error or arg_err
      exp_t = (
        expected_param_types[param_idx]
        if param_idx is not None and param_idx < num_params
        else None
      )
      arg_type = self._visit_call_arg_expr(arg.expr, exp_t)
      if param_idx is not None and param_idx < num_params:
        self._check_single_argument(
          idx,
          arg,
          arg_type,
          param_idx,
          expected_param_types,
          expected_mutabilities,
          expected_moves=expected_moves,
          expected_param_names=expected_param_names,
        )
      arg_param_indices.append(param_idx)

    if not has_binding_error:
      has_binding_error = self._check_missing_required_args(
        min_required, bound_slots, expected_param_names, call_node
      )

    if call_node is not None and not has_binding_error:
      is_extern_callee = self._is_extern_or_stdlib_callee(
        callee_node, signature
      )
      m_res = (
        self.context.get_member(callee_node)
        if isinstance(callee_node, MemberAccessNode)
        else None
      )
      skip_explicit_self = (
        m_res is not None and m_res.is_qualified_ancestor_call
      ) or (
        not has_implicit_self
        and signature.has_self
        and bool(expected_param_names)
        and expected_param_names[0] == "self"
      )
      self._finalize_call_eval_order(
        call_node,
        arguments,
        callee_node,
        bound_slots,
        arg_param_indices,
        expected_mutabilities=expected_mutabilities,
        expected_moves=expected_moves,
        is_extern_callee=is_extern_callee,
        skip_explicit_self_slot=skip_explicit_self,
      )
