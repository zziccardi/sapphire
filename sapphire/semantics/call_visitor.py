"""Call, argument, and aliasing visitors for TypeChecker."""

from typing import Any

from sapphire.parser.ast import (
  ArgumentNode,
  ArrayLiteralNode,
  ArrayTypeNode,
  ASTNode,
  BasicTypeNode,
  BinaryOpNode,
  CallNode,
  CastExprNode,
  CloneNode,
  CopyNode,
  FunctionTypeNode,
  IdentifierNode,
  IndexExprNode,
  InterpolatedStringNode,
  LiteralNode,
  MapLiteralNode,
  MapTypeNode,
  MemberAccessNode,
  MoveNode,
  OptionalTypeNode,
  StructInitializerNode,
  TernaryExprNode,
  TraitMemberNode,
  TypeNode,
  UnaryOpNode,
)
from sapphire.semantics.arena_checker import ArenaChecker
from sapphire.semantics.collection_checker import CollectionChecker
from sapphire.semantics.member_access_visitor import MemberAccessVisitorMixin
from sapphire.semantics.symbol_table import (
  VOID_TYPE,
  ArrayType,
  CoroutineType,
  EnumType,
  ErrorType,
  FunctionSymbol,
  FunctionType,
  GenericTypeParameter,
  InferredType,
  MapType,
  ModuleSymbol,
  MultiReturnType,
  NoneType,
  OptionalType,
  PrimitiveType,
  RangeType,
  RefType,
  SharedRefType,
  StringType,
  StructSymbol,
  StructType,
  Symbol,
  TraitType,
  Type,
  VariableSymbol,
  WeakRefType,
  describe_invariance_mismatch,
  is_invariant_compatible,
  is_void_or_none_return,
  is_void_type,
)


class CallVisitorMixin(MemberAccessVisitorMixin):
  """Provides AST visitor methods for calls, arguments, and member access."""

  def _get_lvalue_path(self, node: ASTNode) -> tuple[str, list[str]] | None:
    """Resolves an AST node to its root variable name and field path if it is an
    lvalue.
    """
    return ArenaChecker.get_lvalue_path(self.symbol_table, node)

  def _is_reference_type(self, type_obj: Type) -> bool:
    """Returns True if the type is passed by reference (non-primitive)."""
    return ArenaChecker.is_reference_type(type_obj)

  def _check_aliasing(
    self, node: CallNode, signature: FunctionType, is_constructor: bool
  ) -> None:
    """Verifies that non-primitive arguments do not conflict due to mutability
    aliasing.
    """
    ArenaChecker.check_aliasing(self, node, signature, is_constructor)

  def _unify_generic_type(
    self, param_t: Type, arg_t: Type, inferred_map: dict[str, Type]
  ) -> None:
    """Recursively unifies generic type parameters in *param_t* against *arg_t*.
    """
    if isinstance(param_t, GenericTypeParameter):
      if param_t.name not in inferred_map:
        inferred_map[param_t.name] = arg_t
      else:
        widened = self._widen_types(inferred_map[param_t.name], arg_t)
        if widened is not None:
          inferred_map[param_t.name] = widened
      return
    if isinstance(arg_t, (RefType, SharedRefType)) and not isinstance(
      param_t, (RefType, SharedRefType)
    ):
      self._unify_generic_type(param_t, arg_t.inner_type, inferred_map)
      return
    if isinstance(param_t, OptionalType):
      if isinstance(arg_t, OptionalType):
        self._unify_generic_type(
          param_t.base_type, arg_t.base_type, inferred_map
        )
      elif not isinstance(arg_t, NoneType):
        self._unify_generic_type(param_t.base_type, arg_t, inferred_map)
      return
    if isinstance(param_t, ArrayType) and isinstance(arg_t, ArrayType):
      if not isinstance(arg_t.element_type, NoneType):
        self._unify_generic_type(
          param_t.element_type, arg_t.element_type, inferred_map
        )
      return
    if isinstance(param_t, MapType) and isinstance(arg_t, MapType):
      if not isinstance(arg_t.key_type, NoneType):
        self._unify_generic_type(param_t.key_type, arg_t.key_type, inferred_map)
      if not isinstance(arg_t.value_type, NoneType):
        self._unify_generic_type(
          param_t.value_type, arg_t.value_type, inferred_map
        )
      return
    if isinstance(param_t, RefType) and isinstance(arg_t, RefType):
      self._unify_generic_type(
        param_t.inner_type, arg_t.inner_type, inferred_map
      )
      return
    if isinstance(param_t, SharedRefType) and isinstance(arg_t, SharedRefType):
      self._unify_generic_type(
        param_t.inner_type, arg_t.inner_type, inferred_map
      )
      return
    if isinstance(param_t, WeakRefType) and isinstance(arg_t, WeakRefType):
      self._unify_generic_type(
        param_t.inner_type, arg_t.inner_type, inferred_map
      )
      return
    if isinstance(param_t, CoroutineType) and isinstance(arg_t, CoroutineType):
      if not isinstance(arg_t.yield_type, NoneType):
        self._unify_generic_type(
          param_t.yield_type, arg_t.yield_type, inferred_map
        )
      return
    if isinstance(param_t, StructType) and isinstance(arg_t, StructType):
      p_base = param_t.generic_base or param_t
      a_base = arg_t.generic_base or arg_t
      if p_base == a_base and param_t.type_args and arg_t.type_args:
        for p_sub, a_sub in zip(
          param_t.type_args, arg_t.type_args, strict=False
        ):
          self._unify_generic_type(p_sub, a_sub, inferred_map)
      return
    if isinstance(param_t, TraitType) and isinstance(arg_t, TraitType):
      p_base = param_t.generic_base or param_t
      a_base = arg_t.generic_base or arg_t
      if p_base == a_base and param_t.type_args and arg_t.type_args:
        for p_sub, a_sub in zip(
          param_t.type_args, arg_t.type_args, strict=False
        ):
          self._unify_generic_type(p_sub, a_sub, inferred_map)
      return
    if isinstance(param_t, FunctionType) and isinstance(arg_t, FunctionType):
      for p_sub, a_sub in zip(
        param_t.param_types, arg_t.param_types, strict=False
      ):
        self._unify_generic_type(p_sub, a_sub, inferred_map)
      self._unify_generic_type(
        param_t.return_type, arg_t.return_type, inferred_map
      )

  def _type_to_type_node(self, t: Type) -> TypeNode:
    """Converts a resolved semantic Type into a structured AST TypeNode."""
    if isinstance(t, OptionalType):
      return OptionalTypeNode(self._type_to_type_node(t.base_type))
    if isinstance(t, ArrayType):
      elem_node = self._type_to_type_node(t.element_type)
      size = t.size if t.is_fixed_size else None
      return ArrayTypeNode(elem_node, size=size)
    if isinstance(t, MapType):
      return MapTypeNode(
        self._type_to_type_node(t.key_type),
        self._type_to_type_node(t.value_type),
      )
    if isinstance(t, FunctionType):
      return FunctionTypeNode(
        [self._type_to_type_node(p) for p in t.param_types],
        [self._type_to_type_node(r) for r in t.return_types],
      )
    if isinstance(t, RefType):
      return BasicTypeNode(
        "Ref", type_args=[self._type_to_type_node(t.inner_type)]
      )
    if isinstance(t, SharedRefType):
      return BasicTypeNode(
        "SharedRef", type_args=[self._type_to_type_node(t.inner_type)]
      )
    if isinstance(t, WeakRefType):
      return BasicTypeNode(
        "WeakRef", type_args=[self._type_to_type_node(t.inner_type)]
      )
    if isinstance(t, CoroutineType):
      t_args = (
        []
        if isinstance(t.yield_type, NoneType)
        else [self._type_to_type_node(t.yield_type)]
      )
      return BasicTypeNode("Coroutine", type_args=t_args)
    if isinstance(t, NoneType):
      return BasicTypeNode("void")
    if isinstance(t, (TraitType, StructType, EnumType)):
      if self.symbol_table.lookup_type(t.name) is t:
        return BasicTypeNode(t.name)
      # Find an imported module alias exporting this exact type object.
      root_scope = self.symbol_table.current_scope
      while root_scope.parent:
        root_scope = root_scope.parent
      for mod_name, sym in root_scope.symbols.items():
        if isinstance(sym, ModuleSymbol):
          for exp_name, exp_val in sym.exports.items():
            if exp_val is t or (
              isinstance(exp_val, Symbol) and exp_val.symbol_type is t
            ):
              return BasicTypeNode(f"{mod_name}.{exp_name}")
      return BasicTypeNode(t.name)
    return BasicTypeNode(str(t))

  def _try_monomorphize_generic_call(self, node: CallNode) -> None:
    """Resolves and monomorphizes calls to generic functions when applicable."""
    sym = None
    mod_sym = None
    if isinstance(node.callee, IdentifierNode):
      sym = self.symbol_table.lookup(node.callee.name)
    elif isinstance(node.callee, MemberAccessNode) and isinstance(
      node.callee.receiver, IdentifierNode
    ):
      mod_sym = self.symbol_table.lookup(node.callee.receiver.name)
      if isinstance(mod_sym, ModuleSymbol):
        sym = mod_sym.lookup_export(node.callee.member)

    if not (sym and isinstance(sym, FunctionSymbol) and sym.type_params):
      if (
        sym
        and isinstance(sym, FunctionSymbol)
        and node.type_args
        and sym.name not in ("Ref", "SharedRef", "WeakRef")
      ):
        self.error(
          f"Function '{sym.name}' is not generic and does not accept "
          "type arguments.",
          node=node,
        )
      return

    if node.type_args:
      resolved_type_args = [self._resolve_type_node(t) for t in node.type_args]
      type_arg_nodes = node.type_args
    else:
      # Infer generic type parameters from call arguments when omitted.
      # Snapshot move state so speculative inference does not double-move args.
      inferred_map: dict[str, Type] = {}
      fn_type = sym.symbol_type
      assert isinstance(fn_type, FunctionType)
      param_names = fn_type.param_names or []
      saved_moved = set(self.moved_symbols)
      saved_errors_len = len(self.errors)
      saved_diags_len = len(self.diagnostics)
      try:
        for idx, arg in enumerate(node.arguments):
          if arg.name:
            param_idx = (
              param_names.index(arg.name) if arg.name in param_names else None
            )
          else:
            param_idx = idx
          if param_idx is not None and param_idx < len(fn_type.param_types):
            param_t = fn_type.param_types[param_idx]
            arg_t = self.visit(arg.expr)
            self._unify_generic_type(param_t, arg_t, inferred_map)
      finally:
        self._restore_moved_symbols(saved_moved)
        del self.errors[saved_errors_len:]
        del self.diagnostics[saved_diags_len:]

      type_arg_nodes = []
      resolved_type_args = []
      for p_name in sym.type_params:
        if p_name not in inferred_map:
          self.error(
            f"Cannot infer generic type parameter '{p_name}' for '{sym.name}'; "
            "specify explicit type arguments.",
            node=node,
          )
          return
        inf_t = inferred_map[p_name]
        if isinstance(inf_t, NoneType):
          self.error(
            f"Cannot infer generic type parameter '{p_name}' for '{sym.name}' "
            "from 'none'; specify explicit type arguments.",
            node=node,
          )
          return
        if is_void_type(inf_t):
          self.error(
            f"Cannot infer generic type parameter '{p_name}' for '{sym.name}' "
            "as 'void'.",
            node=node,
          )
          return
        resolved_type_args.append(inf_t)
        type_arg_nodes.append(self._type_to_type_node(inf_t))

    mangled_name = self._monomorphize_function(
      sym, type_arg_nodes, resolved_type_args
    )
    if isinstance(node.callee, IdentifierNode):
      node.callee.name = mangled_name
    elif isinstance(node.callee, MemberAccessNode):
      node.callee.member = mangled_name
    if isinstance(mod_sym, ModuleSymbol):
      mono_sym = self.symbol_table.lookup(mangled_name)
      if mono_sym:
        mod_sym.exports[mangled_name] = mono_sym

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
    member_res = (
      self.context.get_member(node.callee)
      if isinstance(node.callee, MemberAccessNode)
      else None
    )
    if member_res is not None and member_res.is_string_from:
      if len(node.arguments) != 1:
        self.error("String.from() requires exactly 1 argument.")
        return StringType()
      arg_node = node.arguments[0]
      if arg_node.name is not None:
        self.error(
          f"Unknown named argument '{arg_node.name}' in String.from().",
          node=node,
        )
      arg_expr = arg_node.expr
      arg_t = self.visit(arg_expr)
      if self._is_type_expression(arg_expr):
        self.error(
          f"Cannot pass type '{arg_t}' as a runtime value to String.from().",
          node=arg_expr,
        )
        return StringType()
      is_valid = (
        isinstance(arg_t, StringType)
        or (
          isinstance(arg_t, PrimitiveType)
          and arg_t.name in ("int", "float", "bool")
        )
        or isinstance(arg_t, EnumType)
      )
      if not is_valid:
        self.error(
          f"Cannot convert type '{arg_t}' to String using String.from()."
        )
      return StringType()

    if member_res is not None and member_res.is_enum_from:
      enum_t = member_res.enum_type or PrimitiveType("none")
      enum_name = enum_t.name if isinstance(enum_t, EnumType) else "Enum"
      if len(node.arguments) != 1:
        self.error(f"{enum_name}.from() requires exactly 1 argument.")
        return OptionalType(enum_t)
      arg_node = node.arguments[0]
      if arg_node.name is not None:
        self.error(
          f"Unknown named argument '{arg_node.name}' in {enum_name}.from().",
          node=node,
        )
      arg_expr = arg_node.expr
      arg_t = self.visit(arg_expr)
      if self._is_type_expression(arg_expr):
        self.error(
          f"Cannot pass type '{arg_t}' as a runtime value to "
          f"{enum_name}.from().",
          node=arg_expr,
        )
        return OptionalType(enum_t)
      is_valid = isinstance(arg_t, StringType) or (
        isinstance(arg_t, PrimitiveType) and arg_t.name == "int"
      )
      if not is_valid:
        self.error(
          f"Cannot convert type '{arg_t}' to Enum '{enum_name}' using .from(). "
          "Requires int or String."
        )
      return OptionalType(enum_t)

    if member_res is not None and member_res.is_array_method:
      if (
        isinstance(node.callee, MemberAccessNode)
        and self._is_mutating_collection_call(node, member_res)
      ):
        encap = self._find_encapsulated_field_in_chain(node.callee.receiver)
        if encap is not None:
          self._emit_encapsulation_error(encap[0], encap[1], node)
      res = CollectionChecker.check_array_method_call(self, node)
      if res is not None:
        return res

    if member_res is not None and member_res.is_map_method:
      if (
        isinstance(node.callee, MemberAccessNode)
        and self._is_mutating_collection_call(node, member_res)
      ):
        encap = self._find_encapsulated_field_in_chain(node.callee.receiver)
        if encap is not None:
          self._emit_encapsulation_error(encap[0], encap[1], node)
      res = CollectionChecker.check_map_method_call(self, node)
      if res is not None:
        return res

    if isinstance(node.callee, IdentifierNode) and node.callee.name == "Ref":
      return self._check_heap_box_constructor(node, is_shared=False)

    if (
      isinstance(node.callee, IdentifierNode)
      and node.callee.name == "SharedRef"
    ):
      return self._check_heap_box_constructor(node, is_shared=True)

    if (
      isinstance(node.callee, IdentifierNode) and node.callee.name == "WeakRef"
    ):
      self.error(
        "WeakRef cannot be constructed directly; use 'shared_ref.downgrade()'.",
        node=node,
      )
      return WeakRefType(PrimitiveType("none"))

    return None

  def _check_heap_box_constructor(
    self, node: CallNode, is_shared: bool
  ) -> Type:
    """Validates Ref() and SharedRef() heap-box constructors."""
    box_name = "SharedRef" if is_shared else "Ref"
    box_cls = SharedRefType if is_shared else RefType

    if len(node.arguments) != 1:
      self.error(
        f"{box_name}() constructor expects 1 argument, got "
        f"{len(node.arguments)}.",
        node=node,
      )
      return box_cls(ErrorType())

    arg_expr = node.arguments[0].expr
    arg_type = self.visit(arg_expr)
    if self._is_type_expression(arg_expr):
      self.error(
        f"Cannot box type '{arg_type}' as a runtime value in '{box_name}()'.",
        node=arg_expr,
      )
      return box_cls(ErrorType())
    if is_void_type(arg_type):
      self.error(
        f"Cannot box 'void' expression in '{box_name}()'.",
        node=node,
      )
      return box_cls(ErrorType())
    if (
      isinstance(arg_type, NoneType)
      or (isinstance(arg_type, PrimitiveType) and arg_type.name == "none")
    ) and not node.type_args:
      self.error(
        f"Cannot infer type for '{box_name}()' from 'none' alone; specify an "
        f"explicit optional type argument (e.g. '{box_name}<T?>(none)').",
        node=node,
      )
      return box_cls(ErrorType())

    self._check_value_ownership_transfer(arg_expr, arg_type, node=node)
    ArenaChecker.validate_heap_box_escape(
      self.symbol_table,
      box_name,
      arg_expr,
      lambda msg: self.error(msg, node=node),
      checker=self,
    )
    call_res = self.context.get_or_create_call(node)
    if is_shared:
      call_res.is_shared_ref_constructor = True
      inner_t = (
        arg_type.inner_type if isinstance(arg_type, RefType) else arg_type
      )
    else:
      call_res.is_ref_constructor = True
      inner_t = arg_type

    if node.type_args:
      if len(node.type_args) != 1:
        self.error(
          f"'{box_name}' expects 1 type argument, got {len(node.type_args)}.",
          node=node,
        )
      expected_inner = self._resolve_type_node(node.type_args[0])
      if is_void_type(expected_inner):
        self.error(
          f"Cannot instantiate '{box_name}' with 'void' type.",
          node=node,
        )
        return box_cls(ErrorType())
      if ArenaChecker.type_can_hold_arena_ref(
        expected_inner,
        is_box_check=True,
        symbol_table=self.symbol_table,
        checker=self,
      ):
        self.error(
          f"Cannot store arena-referencing type '{expected_inner}' inside "
          f"'{box_name}'.",
          node=node,
        )
      if not inner_t.is_compatible(expected_inner):
        self.error(
          f"{box_name}<{expected_inner}> expected argument of type "
          f"'{expected_inner}', got '{inner_t}'.",
          node=node,
        )
      return box_cls(expected_inner)
    return box_cls(inner_t)

  def _check_constructor_call(
    self, node: CallNode, callee_type: StructType
  ) -> tuple[StructType, FunctionType | None]:
    """Validates struct/proto constructor calls and `in <arena>` clauses."""
    if callee_type.type_params:
      if node.type_args:
        resolved_type_args = [
          self._resolve_type_node(t) for t in node.type_args
        ]
        callee_type = self._monomorphize_struct(
          callee_type, node.type_args, resolved_type_args
        )
        if isinstance(node.callee, IdentifierNode):
          node.callee.name = callee_type.name
        elif isinstance(node.callee, MemberAccessNode):
          node.callee.member = callee_type.name
          if isinstance(node.callee.receiver, IdentifierNode):
            mod_sym = self.symbol_table.lookup(node.callee.receiver.name)
            if isinstance(mod_sym, ModuleSymbol):
              mod_sym.exports[callee_type.name] = StructSymbol(
                callee_type.name, callee_type
              )
      else:
        self.error(
          f"Generic struct '{callee_type.name}' requires explicit type "
          "arguments."
        )
        return callee_type, None
    elif node.type_args:
      self.error(
        f"Struct '{callee_type.name}' is not generic and does not accept "
        "type arguments.",
        node=node,
      )

    if callee_type.is_prototype:
      self.error(
        f"Proto '{callee_type.name}' cannot be instantiated with constructor "
        f"call syntax '{callee_type.name}(...)'. Use literal syntax "
        f"'{callee_type.name} {{ ... }} in <arena>' or a 'static func' "
        "factory instead.",
        node=node,
        code="E_INVALID_PROTO",
        hint=(
          f"Instantiate '{callee_type.name}' with "
          f"'{callee_type.name} {{ ... }} in <arena>' or add a "
          "'static func' factory accepting 'var arena: Arena'."
        ),
      )
      return callee_type, None

    self.context.get_or_create_call(node).is_struct_constructor = True
    init_method = callee_type.methods.get("__init__")
    if not init_method:
      self.error(
        f"Struct '{callee_type.name}' has no '__init__' constructor defined."
      )
      return callee_type, None

    signature = init_method.method_type
    self._check_arguments(
      node.arguments, signature, is_constructor=True, call_node=node
    )
    return callee_type, signature

  def _check_module_var_reentrancy(
    self,
    node: CallNode,
    signature: FunctionType | None = None,
    is_constructor: bool = False,
  ) -> None:
    """Rejects passing mutable non-primitive globals that the callee mutates
    (or reads when passed mutably).
    """
    callee_transitive = self.func_transitive_globals
    callee_transitive_writes = self.func_transitive_global_writes
    callee_dynamic = self.func_transitive_dynamic
    matching_keys: list[str] = []
    is_known_func = False
    if is_constructor and isinstance(node.callee, IdentifierNode):
      ctor_t = self.symbol_table.lookup_type(node.callee.name)
      if isinstance(ctor_t, StructType):
        is_known_func = True
        matching_keys = [
          k
          for k in self._resolve_struct_method_callees(ctor_t.name, "__init__")
          if k in callee_transitive
        ]
    elif isinstance(node.callee, IdentifierNode):
      callee_id = node.callee.name
      callee_sym = self.symbol_table.lookup(callee_id)
      if isinstance(callee_sym, FunctionSymbol):
        is_known_func = True
      if callee_id in callee_transitive:
        matching_keys = [callee_id]
    elif isinstance(node.callee, MemberAccessNode):
      recv_t = self.node_types.get(node.callee.receiver)
      recv_sn = self._extract_struct_name_from_type(recv_t)
      is_known_func = True
      if recv_sn is not None:
        matching_keys = [
          k
          for k in self._resolve_struct_method_callees(
            recv_sn, node.callee.member
          )
          if k in callee_transitive
        ]
      elif recv_t is None or isinstance(recv_t, TraitType):
        # Dynamic/trait dispatch can target any implementor's method; match all
        # methods sharing the suffix conservatively to prevent hidden aliasing.
        suffix = f".{node.callee.member}"
        matching_keys = [k for k in callee_transitive if k.endswith(suffix)]
    has_dynamic_callee = not is_known_func or any(
      k in callee_dynamic for k in matching_keys
    )

    expected_mutabilities: list[bool] = []
    expected_param_names: list[str] = []
    if signature is not None:
      expected_mutabilities = list(signature.param_mutabilities or [])
      expected_param_names = list(signature.param_names or [])
      # Strip implicit `self` from bound method signatures so parameter indices
      # align with `node.arguments` (constructors receive no explicit receiver).
      if (
        not is_constructor
        and signature.has_self
        and isinstance(node.callee, MemberAccessNode)
      ):
        expected_mutabilities = expected_mutabilities[1:]
        expected_param_names = (
          expected_param_names[1:] if expected_param_names else []
        )

    def _global_related(root_name: str, writes_only: bool) -> list[Any] | None:
      node_map = (
        self.func_global_write_nodes
        if writes_only
        else self.func_global_access_nodes
      )
      verb = "mutated" if writes_only else "accessed"
      for k in matching_keys:
        site = node_map.get((k, root_name))
        if site is not None:
          sp = self.make_related_span(
            f"global '{root_name}' {verb} here in '{k}'", site
          )
          if sp is not None:
            return [sp]
      return None

    for idx, arg in enumerate(node.arguments):
      arg_path = ArenaChecker.get_lvalue_path(self.symbol_table, arg.expr)
      if not arg_path:
        continue
      root, _ = arg_path
      if root not in self.module_var_globals:
        continue
      root_sym = self.symbol_table.lookup(root)
      if not (
        isinstance(root_sym, VariableSymbol)
        and ArenaChecker.is_reference_type(root_sym.symbol_type)
      ):
        continue
      param_idx = idx
      if arg.name and expected_param_names and arg.name in expected_param_names:
        param_idx = expected_param_names.index(arg.name)
      is_mut_param = (
        bool(expected_mutabilities[param_idx])
        if param_idx < len(expected_mutabilities)
        else False
      )
      if root in self.exported_var_globals:
        self.error(
          f"Cannot pass exported mutable global '{root}' by reference.",
          node=node,
        )
      elif has_dynamic_callee:
        self.error(
          f"Cannot pass mutable global '{root}' by reference to "
          "dynamic or higher-order callee.",
          node=node,
        )
      elif is_mut_param and any(
        root in callee_transitive.get(k, set()) for k in matching_keys
      ):
        self.error(
          f"Cannot pass mutable global '{root}' by reference: callee "
          f"accesses '{root}' in its call graph (reentrant global "
          "aliasing hazard).",
          node=node,
          code="E_BORROW_ALIAS",
          hint=(
            f"Pass 'copy {root}' if a snapshot is sufficient, or avoid "
            f"accessing '{root}' directly inside the callee while borrowing "
            "it via a parameter."
          ),
          related=_global_related(root, writes_only=False),
        )
      elif not is_mut_param and any(
        root in callee_transitive_writes.get(k, set()) for k in matching_keys
      ):
        self.error(
          f"Cannot pass mutable global '{root}' by reference: callee "
          f"mutates '{root}' in its call graph (reentrant global "
          "aliasing hazard).",
          node=node,
          code="E_BORROW_ALIAS",
          hint=(
            f"Pass 'copy {root}' if a snapshot is sufficient, or avoid "
            f"mutating '{root}' directly inside the callee while borrowing "
            "it via a parameter."
          ),
          related=_global_related(root, writes_only=True),
        )

    if isinstance(node.callee, MemberAccessNode):
      recv_path = ArenaChecker.get_lvalue_path(
        self.symbol_table, node.callee.receiver
      )
      if recv_path:
        root, _ = recv_path
        if root in self.module_var_globals:
          root_sym = self.symbol_table.lookup(root)
          if isinstance(
            root_sym, VariableSymbol
          ) and ArenaChecker.is_reference_type(root_sym.symbol_type):
            recv_t = self.node_types.get(node.callee.receiver)
            if isinstance(recv_t, OptionalType):
              recv_t = recv_t.base_type
            if isinstance(recv_t, (RefType, SharedRefType)):
              recv_t = recv_t.inner_type
            is_mut_recv = True
            if isinstance(recv_t, StructType):
              m_obj = recv_t.get_method(node.callee.member, self.symbol_table)
              if m_obj is not None:
                is_mut_recv = m_obj.modifier == "var"
            elif isinstance(recv_t, (ArrayType, MapType, StringType)):
              is_mut_recv = node.callee.member in self._mutating_method_names
            elif isinstance(recv_t, CoroutineType):
              is_mut_recv = node.callee.member in ("step", "reset")
            if has_dynamic_callee:
              self.error(
                f"Cannot invoke method '{node.callee.member}' on mutable "
                f"global '{root}' via dynamic or higher-order callee.",
                node=node,
              )
            elif is_mut_recv and any(
              root in callee_transitive.get(k, set()) for k in matching_keys
            ):
              self.error(
                f"Cannot invoke method '{node.callee.member}' on mutable "
                f"global '{root}': method accesses '{root}' in its call "
                "graph (reentrant global aliasing hazard).",
                node=node,
                code="E_BORROW_ALIAS",
                hint=(
                  f"Avoid referencing '{root}' directly inside "
                  f"'{node.callee.member}' (use 'self' instead)."
                ),
                related=_global_related(root, writes_only=False),
              )
            elif not is_mut_recv and any(
              root in callee_transitive_writes.get(k, set())
              for k in matching_keys
            ):
              self.error(
                f"Cannot invoke method '{node.callee.member}' on mutable "
                f"global '{root}': method mutates '{root}' in its call "
                "graph (reentrant global aliasing hazard).",
                node=node,
                code="E_BORROW_ALIAS",
                hint=(
                  f"Avoid mutating '{root}' directly inside "
                  f"'{node.callee.member}' while borrowing '{root}' as 'self'."
                ),
                related=_global_related(root, writes_only=True),
              )

  def _collect_coroutine_call_borrows(
    self, node: CallNode, signature: FunctionType | None = None
  ) -> None:
    """Records local stack variables borrowed by a returned Coroutine<T>."""
    coro_borrows: set[str] = set()
    if isinstance(node.callee, MemberAccessNode):
      r_path = ArenaChecker.get_lvalue_path(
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
        ArenaChecker.collect_stack_borrow_symbols(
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
      a_path = ArenaChecker.get_lvalue_path(self.symbol_table, arg.expr)
      if a_path:
        root, _ = a_path
        a_sym = self.symbol_table.lookup(root)
        if (
          isinstance(a_sym, VariableSymbol)
          and a_sym.scope_defined is not None
          and a_sym.scope_defined.parent is not None
        ):
          eff_type = (
            param_type if param_type is not None else a_sym.symbol_type
          )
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
              ArenaChecker.is_reference_type(eff_type)
              and not is_value_copyable
            )
            or (signature is None and a_sym.is_mutable)
          )
          if is_borrowed:
            coro_borrows.add(a_sym.name)
            coro_borrows.update(a_sym.stack_borrow_symbols)
      coro_borrows.update(
        ArenaChecker.collect_stack_borrow_symbols(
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
      callee_res = (
        self.context.get_member(node.callee)
        if isinstance(node.callee, MemberAccessNode)
        else None
      )
      if (
        isinstance(node.callee, MemberAccessNode)
        and callee_res is not None
        and callee_res.is_qualified_ancestor_call
      ) and (
        not node.arguments
        or node.arguments[0].name is not None
        or not (
          isinstance(node.arguments[0].expr, IdentifierNode)
          and node.arguments[0].expr.name == "self"
        )
      ):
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
      if signature.is_testing_assertion:
        testing_ret_type = self._check_testing_assertion_call(
          node.arguments,
          callee_node=node.callee,
          call_node=node,
        )
      else:
        self._check_arguments(
          node.arguments,
          signature,
          callee_node=node.callee,
          call_node=node,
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
      ArenaChecker.check_call_var_sink_escape(
        self, node, signature, is_constructor
      )

    self._check_module_var_reentrancy(
      node, signature=signature, is_constructor=is_constructor
    )

    if is_constructor:
      return callee_type

    if testing_ret_type is not None:
      ret_type = testing_ret_type
    elif not signature.return_types:
      ret_type = VOID_TYPE
    else:
      ret_type = signature.return_type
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

  def _is_expr_pure(self, expr: Any) -> bool:
    """Returns True when evaluating expr cannot cause or observe side effects.
    """
    if expr is None or isinstance(expr, (LiteralNode, IdentifierNode)):
      return True
    if isinstance(expr, (UnaryOpNode, CastExprNode)):
      return self._is_expr_pure(expr.expr)
    if isinstance(expr, BinaryOpNode):
      return self._is_expr_pure(expr.left) and self._is_expr_pure(expr.right)
    if isinstance(expr, TernaryExprNode):
      return (
        self._is_expr_pure(expr.condition)
        and self._is_expr_pure(expr.true_expr)
        and self._is_expr_pure(expr.false_expr)
      )
    if isinstance(expr, MemberAccessNode):
      return self._is_expr_pure(expr.receiver)
    if isinstance(expr, IndexExprNode):
      return self._is_expr_pure(expr.array) and self._is_expr_pure(expr.index)
    if isinstance(expr, InterpolatedStringNode):
      return all(self._is_expr_pure(p) for p in expr.parts)
    if isinstance(expr, ArrayLiteralNode):
      return all(self._is_expr_pure(e) for e in expr.elements)
    if isinstance(expr, MapLiteralNode):
      return all(
        self._is_expr_pure(e.key) and self._is_expr_pure(e.value)
        for e in expr.entries
      )
    return False

  def _visit_call_arg_expr(
    self, expr: ASTNode, expected: Type | None
  ) -> Type:
    """Visits an argument expression with optional expected type context."""
    old_expected = self.expected_type
    self.expected_type = expected
    try:
      arg_type = self.visit(expr)
    finally:
      self.expected_type = old_expected
    if (
      self.is_in_del
      and isinstance(expr, IdentifierNode)
      and expr.name == "self"
    ):
      self.error(
        "Cannot pass 'self' as an argument from destructor '__del__'; "
        "'self' cannot escape destruction.",
        node=expr,
      )
    return arg_type

  def _check_single_argument(
    self,
    idx: int,
    arg: ArgumentNode,
    arg_type: Type,
    param_idx: int,
    expected_param_types: list[Type],
    expected_mutabilities: list[bool],
  ) -> None:
    """Validates mode and type compatibility for a single resolved argument."""
    param_type = expected_param_types[param_idx]
    param_is_var = (
      expected_mutabilities[param_idx]
      if param_idx < len(expected_mutabilities)
      else False
    )

    if self._is_type_expression(arg.expr):
      self.error(
        f"Cannot pass type '{arg_type}' as a runtime value at argument "
        f"position {idx + 1}.",
        node=arg,
      )
      return

    if is_void_type(arg_type):
      self.error(
        f"Cannot pass 'void' expression as argument at position {idx + 1}.",
        node=arg,
      )
      return

    effective_arg_type = arg_type
    unwrapped_param = (
      param_type.base_type
      if isinstance(param_type, OptionalType)
      else param_type
    )
    # Auto-borrow Ref<T>/SharedRef<T> when passing to an unboxed parameter.
    is_auto_borrow = False
    if isinstance(arg_type, RefType) and not isinstance(
      unwrapped_param, RefType
    ):
      effective_arg_type = arg_type.inner_type
      is_auto_borrow = True
    elif isinstance(arg_type, SharedRefType) and not isinstance(
      unwrapped_param, SharedRefType
    ):
      if param_is_var:
        self.error(
          f"Cannot pass 'SharedRef<{arg_type.inner_type}>' as mutable "
          "'var' parameter; shared references are read-only borrows."
        )
      else:
        effective_arg_type = arg_type.inner_type
        is_auto_borrow = True
    if is_auto_borrow:
      self.context.auto_borrow_args.add(arg)

    if (
      isinstance(unwrapped_param, RefType)
      and not is_auto_borrow
      and not param_is_var
    ):

      def _check_ref_arg_move(expr: ASTNode) -> None:
        if isinstance(expr, TernaryExprNode):
          _check_ref_arg_move(expr.true_expr)
          _check_ref_arg_move(expr.false_expr)
          return
        if isinstance(expr, BinaryOpNode) and expr.op == "??":
          _check_ref_arg_move(expr.left)
          _check_ref_arg_move(expr.right)
          return
        if isinstance(expr, IdentifierNode) and not isinstance(expr, MoveNode):
          self.error(
            f"Cannot pass move-only type '{arg_type}' by value; use "
            f"explicit 'move {expr.name}' to transfer ownership.",
            node=arg,
          )
        elif isinstance(expr, (MemberAccessNode, IndexExprNode)):
          self.error(
            f"Cannot copy or partially move move-only type '{arg_type}' "
            "out of a field or collection index.",
            node=arg,
          )

      _check_ref_arg_move(arg.expr)

    if not effective_arg_type.is_compatible(param_type):
      self.error(
        f"Argument type mismatch at position {idx + 1}. "
        f"Expected '{param_type}', got '{arg_type}'.",
        node=arg,
      )
    elif param_is_var:
      is_fresh_opt_rvalue = (
        isinstance(param_type, OptionalType)
        and self._get_lvalue_path(arg.expr) is None
        and isinstance(
          arg.expr,
          (
            LiteralNode,
            StructInitializerNode,
            ArrayLiteralNode,
            MapLiteralNode,
            CopyNode,
            CloneNode,
          ),
        )
        and (
          isinstance(effective_arg_type, NoneType)
          or is_invariant_compatible(effective_arg_type, param_type.base_type)
        )
      )
      is_var_trait_borrow = isinstance(param_type, TraitType) and isinstance(
        effective_arg_type, StructType
      )
      if (
        not is_fresh_opt_rvalue
        and not is_var_trait_borrow
        and not is_invariant_compatible(effective_arg_type, param_type)
      ):
        reason = describe_invariance_mismatch(effective_arg_type, param_type)
        suffix = f" ({reason})" if reason else ""
        self.error(
          f"Argument type mismatch at position {idx + 1}. "
          f"Expected '{param_type}', got '{arg_type}'{suffix}.",
          node=arg,
        )

    if param_is_var:
      encap = self._find_encapsulated_field_in_chain(arg.expr)
      if encap is not None:
        self._emit_encapsulation_error(encap[0], encap[1], arg)
      self._widen_dynamic_array_sizes_for_lvalue(arg.expr)

  def _check_range_arguments(
    self,
    arguments: list[ArgumentNode],
    call_node: CallNode | None = None,
  ) -> None:
    """Validates positional and named arguments for built-in range()."""
    if len(arguments) < 1:
      for arg in arguments:
        self._visit_call_arg_expr(arg.expr, PrimitiveType("int"))
      self.error(
        "Not enough arguments passed to call. Expected at least 1, got 0.",
        node=call_node,
      )
      return

    seen_named = False
    pos_count = 0
    named_args: dict[str, ArgumentNode] = {}
    int_t = PrimitiveType("int")

    for idx, arg in enumerate(arguments):
      if arg.name:
        seen_named = True
        if arg.name not in ("start", "stop", "step"):
          self.error(f"Unexpected named argument '{arg.name}'.", node=arg)
        elif arg.name in named_args:
          self.error(
            f"Multiple values provided for parameter '{arg.name}'.",
            node=arg,
          )
        else:
          named_args[arg.name] = arg
      else:
        if seen_named:
          self.error(
            "Positional argument cannot follow a named argument.",
            node=arg,
          )
        pos_count += 1

      arg_type = self._visit_call_arg_expr(arg.expr, int_t)
      if not arg_type.is_compatible(int_t):
        self.error(
          f"Argument type mismatch at position {idx + 1}. "
          f"Expected 'int', got '{arg_type}'.",
          node=arg,
        )

    if len(arguments) > 3:
      self.error("Too many arguments passed to call.", node=call_node)
      return

    conflict_keys = {
      1: ("start",),
      2: ("start", "stop"),
      3: ("start", "stop", "step"),
    }.get(pos_count, ())
    for key in conflict_keys:
      if key in named_args:
        self.error(
          f"Multiple values provided for parameter '{key}'.",
          node=named_args[key],
        )
    if "stop" not in named_args and (
      pos_count == 0
      or (pos_count == 1 and "start" not in named_args and "step" in named_args)
    ):
      self.error(
        "Missing required argument for parameter 'stop'.",
        node=call_node,
      )

  def _is_extern_or_stdlib_callee(
    self, callee_node: ASTNode | None, signature: FunctionType
  ) -> bool:
    """Returns True if *callee_node* targets an `@extern` or `std.*`/`lib.*`
    host function that does not use Sapphire's boxed `var`-parameter ABI.
    """
    ast_decl = getattr(signature, "ast_decl", None)
    if ast_decl is not None and any(
      getattr(a, "name", None) == "extern"
      for a in getattr(ast_decl, "annotations", [])
    ):
      return True
    cur = callee_node
    while isinstance(cur, MemberAccessNode):
      cur = cur.receiver
    if isinstance(cur, IdentifierNode):
      sym = self.symbol_table.lookup(cur.name)
      if isinstance(sym, VariableSymbol) and sym.is_extern:
        return True
      if isinstance(sym, ModuleSymbol) and sym.module_path.startswith(
        ("std.", "lib.")
      ):
        return True
    return False

  def _finalize_call_eval_order(
    self,
    call_node: CallNode,
    arguments: list[ArgumentNode],
    callee_node: ASTNode | None,
    bound_slots: dict[int, ArgumentNode],
    arg_param_indices: list[int | None],
    expected_mutabilities: list[bool] | None = None,
    is_extern_callee: bool = False,
    skip_explicit_self_slot: bool = False,
  ) -> None:
    """Attaches canonicalized argument order and eval-temp flags for codegen."""
    call_res = self.context.get_or_create_call(call_node)
    if not bound_slots:
      call_res.resolved_arguments = []
      call_res.omitted_arg_slots = set()
      call_res.requires_eval_order_temps = False
      call_res.eval_order_slots = []
      call_res.var_param_slots = set()
      return

    max_idx = max(bound_slots.keys())
    call_res.resolved_arguments = [
      bound_slots[i].expr if i in bound_slots else LiteralNode(None, "none")
      for i in range(max_idx + 1)
    ]
    call_res.omitted_arg_slots = {
      i for i in range(max_idx + 1) if i not in bound_slots
    }
    if not is_extern_callee and expected_mutabilities:
      call_res.var_param_slots = {
        i
        for i in bound_slots
        if i < len(expected_mutabilities)
        and expected_mutabilities[i]
        and not (skip_explicit_self_slot and i == 0)
      }
    else:
      call_res.var_param_slots = set()
    valid_slots = [p for p in arg_param_indices if p is not None]
    is_reordered = any(
      valid_slots[k] > valid_slots[k + 1] for k in range(len(valid_slots) - 1)
    )
    eval_exprs: list[Any] = [a.expr for a in arguments]
    if isinstance(callee_node, MemberAccessNode):
      eval_exprs.append(callee_node.receiver)
    elif callee_node is not None and not isinstance(
      callee_node, IdentifierNode
    ):
      eval_exprs.append(callee_node)
    has_side_effects = any(not self._is_expr_pure(e) for e in eval_exprs)
    # Only emit evaluation-order temporaries when named args reorder impure
    # exprs.
    call_res.requires_eval_order_temps = bool(is_reordered and has_side_effects)
    call_res.eval_order_slots = valid_slots

  def _check_testing_assertion_call(
    self,
    arguments: list[ArgumentNode],
    callee_node: ASTNode | None = None,
    call_node: CallNode | None = None,
  ) -> Type:
    """Validates std.testing assertion calls and resolves their return type."""
    seen_named = False
    visited: list[tuple[ArgumentNode, Type]] = []
    for arg in arguments:
      if arg.name:
        seen_named = True
      elif seen_named:
        self.error(
          "Positional argument cannot follow a named argument.",
          node=arg,
        )
      arg_type = self._visit_call_arg_expr(arg.expr, None)
      if self._is_type_expression(arg.expr):
        self.error(
          f"Cannot pass type '{arg_type}' as a runtime value.",
          node=arg,
        )
      elif is_void_type(arg_type):
        self.error(
          "Cannot pass 'void' expression as argument.",
          node=arg,
        )
      visited.append((arg, arg_type))

    if not isinstance(callee_node, MemberAccessNode):
      return VOID_TYPE

    member = callee_node.member

    def _is_str_or_none(t: Type) -> bool:
      if isinstance(t, (StringType, NoneType, ErrorType, InferredType)):
        return True
      if isinstance(t, OptionalType):
        return isinstance(t.base_type, (StringType, ErrorType, InferredType))
      return isinstance(t, PrimitiveType) and t.name in ("String", "none")

    def _check_msg(entry: tuple[ArgumentNode, Type] | None) -> None:
      if entry is not None and not _is_str_or_none(entry[1]):
        self.error(
          f"'{member}' message argument expects 'String?', got '{entry[1]}'.",
          node=entry[0].expr,
        )

    def _is_numeric(t: Type) -> bool:
      return isinstance(t, (ErrorType, InferredType)) or (
        isinstance(t, PrimitiveType) and t.name in ("int", "float")
      )

    if member in (
      "assert_not_none",
      "assert_none",
      "expect_not_none",
      "expect_none",
    ):
      if len(visited) > 2:
        self.error(
          f"'{member}' takes at most 2 arguments, got {len(visited)}.",
          node=call_node,
        )
      opt_entry = next(
        ((a, t) for a, t in visited if a.name == "opt"),
        visited[0] if visited and visited[0][0].name is None else None,
      )
      msg_entry = next(
        ((a, t) for a, t in visited if a.name == "msg"),
        visited[1]
        if len(visited) >= 2 and visited[1][0].name is None
        else None,
      )
      for a, _ in visited:
        if a.name is not None and a.name not in ("opt", "msg"):
          self.error(
            f"Unknown named argument '{a.name}' for '{member}'.", node=a
          )
      _check_msg(msg_entry)
      if opt_entry is None:
        self.error(
          f"'{member}' requires an optional argument.",
          node=call_node,
        )
        return VOID_TYPE
      opt_arg, opt_type = opt_entry
      is_none_type = isinstance(opt_type, NoneType) or (
        isinstance(opt_type, PrimitiveType) and opt_type.name == "none"
      )
      if not isinstance(opt_type, OptionalType) and not is_none_type:
        self.error(
          f"'{member}' expects an optional argument (T?), got '{opt_type}'.",
          node=opt_arg.expr,
        )
        return VOID_TYPE
      # `assert_not_none` aborts on `none`, so it safely narrows `T?` -> `T`;
      # soft `expect_not_none` continues execution and therefore returns `void`.
      if member == "assert_not_none" and isinstance(opt_type, OptionalType):
        return opt_type.base_type
      return VOID_TYPE

    if member in ("assert_true", "assert_false", "expect_true", "expect_false"):
      if len(visited) > 2:
        self.error(
          f"'{member}' takes at most 2 arguments, got {len(visited)}.",
          node=call_node,
        )
      cond_entry = next(
        ((a, t) for a, t in visited if a.name == "cond"),
        visited[0] if visited and visited[0][0].name is None else None,
      )
      msg_entry = next(
        ((a, t) for a, t in visited if a.name == "msg"),
        visited[1]
        if len(visited) >= 2 and visited[1][0].name is None
        else None,
      )
      for a, _ in visited:
        if a.name is not None and a.name not in ("cond", "msg"):
          self.error(
            f"Unknown named argument '{a.name}' for '{member}'.", node=a
          )
      _check_msg(msg_entry)
      if cond_entry is None:
        self.error(
          f"'{member}' requires a boolean condition argument.", node=call_node
        )
        return VOID_TYPE
      if not isinstance(cond_entry[1], (ErrorType, InferredType)) and (
        cond_entry[1] != PrimitiveType("bool")
      ):
        self.error(
          f"'{member}' expects 'bool', got '{cond_entry[1]}'.",
          node=cond_entry[0].expr,
        )
      if (
        isinstance(cond_entry[0].expr, BinaryOpNode)
        and cond_entry[0].expr.op in ("==", "!=")
      ):
        bin_expr = cond_entry[0].expr
        prefix = "assert" if member.startswith("assert_") else "expect"
        is_positive = (member.endswith("_true") and bin_expr.op == "==") or (
          member.endswith("_false") and bin_expr.op == "!="
        )
        is_none_cmp = (
          isinstance(bin_expr.left, LiteralNode) and bin_expr.left.value is None
        ) or (
          isinstance(bin_expr.right, LiteralNode)
          and bin_expr.right.value is None
        )
        if is_none_cmp:
          suggested = f"{prefix}_none" if is_positive else f"{prefix}_not_none"
        else:
          suggested = f"{prefix}_eq" if is_positive else f"{prefix}_ne"
        recv_prefix = (
          f"{callee_node.receiver.name}."
          if isinstance(callee_node.receiver, IdentifierNode)
          else ""
        )
        self.warning(
          f"Unidiomatic assertion '{member}' with '{bin_expr.op}' comparison.",
          node=call_node,
          hint=(
            f"Use '{recv_prefix}{suggested}(...)' for clearer failure "
            "diagnostics."
          ),
        )
      return VOID_TYPE

    if member in ("assert_eq", "assert_ne", "expect_eq", "expect_ne"):
      if len(visited) < 2 or len(visited) > 3:
        self.error(
          f"'{member}' expects 2 to 3 arguments, got {len(visited)}.",
          node=call_node,
        )
      for a, _ in visited:
        if a.name is not None and a.name not in (
          "actual",
          "expected",
          "a",
          "b",
          "msg",
        ):
          self.error(
            f"Unknown named argument '{a.name}' for '{member}'.", node=a
          )
      pos = [entry for entry in visited if entry[0].name is None]
      a_entry = next(
        ((a, t) for a, t in visited if a.name in ("actual", "a")),
        pos[0] if len(pos) >= 1 else None,
      )
      b_entry = next(
        ((a, t) for a, t in visited if a.name in ("expected", "b")),
        pos[1] if len(pos) >= 2 else None,
      )
      msg_entry = next(
        ((a, t) for a, t in visited if a.name == "msg"),
        pos[2] if len(pos) >= 3 else None,
      )
      _check_msg(msg_entry)
      if a_entry is not None and b_entry is not None:
        at, bt = a_entry[1], b_entry[1]
        if (
          not isinstance(at, (ErrorType, InferredType))
          and not isinstance(bt, (ErrorType, InferredType))
          and not at.is_compatible(bt)
          and not bt.is_compatible(at)
        ):
          self.error(
            f"'{member}' cannot compare incompatible types '{at}' and '{bt}'.",
            node=call_node,
          )
      return VOID_TYPE

    if member in ("assert_almost_eq", "expect_almost_eq"):
      if len(visited) < 2 or len(visited) > 4:
        self.error(
          f"'{member}' expects 2 to 4 arguments, got {len(visited)}.",
          node=call_node,
        )
      for a, _ in visited:
        if a.name is not None and a.name not in (
          "actual",
          "expected",
          "a",
          "b",
          "tol",
          "epsilon",
          "msg",
        ):
          self.error(
            f"Unknown named argument '{a.name}' for '{member}'.", node=a
          )
      pos = [entry for entry in visited if entry[0].name is None]
      a_entry = next(
        ((a, t) for a, t in visited if a.name in ("actual", "a")),
        pos[0] if len(pos) >= 1 else None,
      )
      b_entry = next(
        ((a, t) for a, t in visited if a.name in ("expected", "b")),
        pos[1] if len(pos) >= 2 else None,
      )
      tol_entry = next(
        ((a, t) for a, t in visited if a.name in ("tol", "epsilon")),
        pos[2] if len(pos) >= 3 else None,
      )
      msg_entry = next(
        ((a, t) for a, t in visited if a.name == "msg"),
        pos[3] if len(pos) >= 4 else None,
      )
      for label, entry in (("actual", a_entry), ("expected", b_entry)):
        if entry is not None and not _is_numeric(entry[1]):
          self.error(
            f"'{member}' {label} argument expects 'float', got '{entry[1]}'.",
            node=entry[0].expr,
          )
      if tol_entry is not None and not _is_numeric(tol_entry[1]):
        self.error(
          f"'{member}' tolerance argument expects 'float', "
          f"got '{tol_entry[1]}'.",
          node=tol_entry[0].expr,
        )
      _check_msg(msg_entry)
      return VOID_TYPE

    if member == "fail":
      if len(visited) > 1:
        self.error(
          f"'fail' takes at most 1 argument, got {len(visited)}.",
          node=call_node,
        )
      for a, _ in visited:
        if a.name is not None and a.name != "msg":
          self.error(f"Unknown named argument '{a.name}' for 'fail'.", node=a)
      msg_entry = visited[0] if visited else None
      _check_msg(msg_entry)
      return VOID_TYPE

    return VOID_TYPE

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

    expected_param_types = signature.param_types
    expected_param_names = signature.param_names or []
    expected_mutabilities = signature.param_mutabilities or []
    has_implicit_self = (
      signature.has_self
      and bool(expected_param_names)
      and expected_param_names[0] == "self"
      and len(expected_param_types) == len(expected_param_names)
      and (isinstance(callee_node, MemberAccessNode) or is_constructor)
    )
    if has_implicit_self:
      expected_param_types = expected_param_types[1:]
      expected_param_names = expected_param_names[1:]
      expected_mutabilities = expected_mutabilities[1:]

    has_named_params = signature.has_named_params
    num_params = len(expected_param_types)
    num_defaults = signature.num_defaults
    min_required = max(0, num_params - num_defaults)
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
      param_idx: int | None = None
      if arg.name:
        seen_named = True
        if not has_named_params:
          self.error(
            f"Named argument '{arg.name}' is not supported when calling "
            "an unnamed function type.",
            node=arg,
          )
          has_binding_error = True
        elif arg.name not in expected_param_names:
          self.error(
            f"Unexpected named argument '{arg.name}'.",
            node=arg,
          )
          has_binding_error = True
        else:
          cand_idx = expected_param_names.index(arg.name)
          if cand_idx in bound_slots:
            self.error(
              f"Multiple values provided for parameter '{arg.name}'.",
              node=arg,
            )
            has_binding_error = True
          else:
            param_idx = cand_idx
            bound_slots[param_idx] = arg
      else:
        if seen_named:
          self.error(
            "Positional argument cannot follow a named argument.",
            node=arg,
          )
          has_binding_error = True
        elif idx >= num_params:
          self.error("Too many arguments passed to call.", node=arg)
          has_binding_error = True
        else:
          param_idx = idx
          bound_slots[param_idx] = arg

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
        )
      arg_param_indices.append(param_idx)

    if not has_binding_error:
      for m_idx in range(min_required):
        if m_idx not in bound_slots:
          p_name = (
            expected_param_names[m_idx]
            if m_idx < len(expected_param_names)
            else f"p{m_idx}"
          )
          self.error(
            f"Missing required argument for parameter '{p_name}'.",
            node=call_node,
          )
          has_binding_error = True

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
        (m_res is not None and m_res.is_qualified_ancestor_call)
        or (
          not has_implicit_self
          and signature.has_self
          and bool(expected_param_names)
          and expected_param_names[0] == "self"
        )
      )
      self._finalize_call_eval_order(
        call_node,
        arguments,
        callee_node,
        bound_slots,
        arg_param_indices,
        expected_mutabilities=expected_mutabilities,
        is_extern_callee=is_extern_callee,
        skip_explicit_self_slot=skip_explicit_self,
      )
