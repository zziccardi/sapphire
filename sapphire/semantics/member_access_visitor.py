"""Member-access and module-path resolution visitors for TypeChecker."""

from pathlib import Path
from typing import TYPE_CHECKING, Any

from sapphire.common.diagnostics import (
  ImmutableMethodFix,
  format_builtin_member_hint,
)
from sapphire.common.error_codes import ErrorCode
from sapphire.parser.ast import (
  ASTNode,
  IdentifierNode,
  IndexExprNode,
  MemberAccessNode,
  MoveNode,
  TraitMemberNode,
)
from sapphire.semantics.collection_checker import CollectionChecker
from sapphire.semantics.symbol_table import (
  COROUTINE_METHODS,
  STRING_METHODS,
  VOID_TYPE,
  ArrayType,
  CoroutineType,
  EnumSymbol,
  EnumType,
  ErrorType,
  FunctionType,
  MapType,
  ModuleSymbol,
  ModuleType,
  NoneType,
  OptionalType,
  PrimitiveType,
  RefType,
  SharedRefType,
  StringType,
  StructSymbol,
  StructType,
  Symbol,
  TraitSymbol,
  TraitType,
  Type,
  VariableSymbol,
  WeakRefType,
)
from sapphire.semantics.testing_assertions import (
  TESTING_ASSERTION_SPECS,
  make_testing_assertion_type,
)

_ASSERTION_NAMES = tuple(TESTING_ASSERTION_SPECS.keys())


if TYPE_CHECKING:
  from sapphire.semantics.type_checker import TypeChecker as _TypeCheckerBase
else:
  _TypeCheckerBase = object


class MemberAccessVisitorMixin(_TypeCheckerBase):
  """Provides AST visitor and helper methods for member access resolution."""

  def _get_dotted_path(self, expr: Any) -> list[str] | None:
    """Returns the dotted identifier path components of an expression."""
    if isinstance(expr, IdentifierNode):
      return [expr.name]
    if isinstance(expr, MemberAccessNode) and not expr.is_optional:
      recv = self._get_dotted_path(expr.receiver)
      if recv is not None:
        return [*recv, expr.member]
    return None

  def _find_imported_module_by_path(self, path: str) -> ModuleSymbol | None:
    """Finds an imported ModuleSymbol by its full import path."""
    root_scope = self.symbol_table.current_scope
    while root_scope.parent:
      root_scope = root_scope.parent
    for sym in root_scope.symbols.values():
      if isinstance(sym, ModuleSymbol) and sym.module_path == path:
        return sym
    return None

  def _find_imported_modules_with_prefix(
    self, prefix: str
  ) -> list[ModuleSymbol]:
    """Returns all imported ModuleSymbols starting with prefix."""
    root_scope = self.symbol_table.current_scope
    while root_scope.parent:
      root_scope = root_scope.parent
    prefix_dot = prefix + "."
    return [
      sym
      for sym in root_scope.symbols.values()
      if isinstance(sym, ModuleSymbol)
      and sym.module_path.startswith(prefix_dot)
    ]

  def _diagnose_unaliased_module_access(
    self, node: MemberAccessNode
  ) -> Type | None:
    """Detects unaliased dotted module paths (e.g. `std.os.args`) and suggests
    alias.
    """
    # Check receiver first (e.g. `std.os.args` where `std.os` is the module).
    dotted_recv = self._get_dotted_path(node.receiver)
    if dotted_recv and len(dotted_recv) >= 2:
      root_ident = dotted_recv[0]
      if (
        self.symbol_table.lookup(root_ident) is None
        and self.symbol_table.lookup_type(root_ident) is None
      ):
        for i in range(len(dotted_recv), 1, -1):
          sub_path = ".".join(dotted_recv[:i])
          mod_sym = self._find_imported_module_by_path(sub_path)
          if mod_sym:
            remaining = dotted_recv[i:]
            node_res = self.context.get_member(node)
            call_suffix = (
              "()" if (node_res is not None and node_res.is_call) else ""
            )
            if remaining:
              sug = (
                f"{mod_sym.name}.{'.'.join(remaining)}.{node.member}"
                f"{call_suffix}"
              )
            else:
              sug = f"{mod_sym.name}.{node.member}{call_suffix}"
            self.error(
              f"Undefined identifier '{root_ident}'. Module "
              f"'{mod_sym.module_path}' was imported as '{mod_sym.name}'. "
              f"Did you mean '{sug}'?",
              node=node.receiver,
            )
            if isinstance(node.receiver, MemberAccessNode):
              recv_res = self.context.get_or_create_member(node.receiver)
              recv_res.has_diagnosed_module_import = True
              recv_res.diagnosed_module_type = ModuleType(mod_sym.module_path)
            if not remaining:
              exp_sym = mod_sym.lookup_export(node.member)
              if exp_sym:
                return (
                  exp_sym.symbol_type
                  if isinstance(exp_sym, Symbol)
                  else exp_sym
                )
            return PrimitiveType("none")

    # Check the full node path (e.g. `std.os` used as a module prefix).
    dotted_self = self._get_dotted_path(node)
    if dotted_self and len(dotted_self) >= 2:
      root_ident = dotted_self[0]
      if (
        self.symbol_table.lookup(root_ident) is None
        and self.symbol_table.lookup_type(root_ident) is None
      ):
        for i in range(len(dotted_self), 1, -1):
          sub_path = ".".join(dotted_self[:i])
          mod_sym = self._find_imported_module_by_path(sub_path)
          if mod_sym:
            remaining = dotted_self[i:]
            sug = (
              f"{mod_sym.name}.{'.'.join(remaining)}"
              if remaining
              else mod_sym.name
            )
            self.error(
              f"Undefined identifier '{root_ident}'. Module "
              f"'{mod_sym.module_path}' was imported as '{mod_sym.name}'. "
              f"Did you mean '{sug}'?",
              node=node,
            )
            res = self.context.get_or_create_member(node)
            res.has_diagnosed_module_import = True
            res.diagnosed_module_type = ModuleType(mod_sym.module_path)
            return ModuleType(mod_sym.module_path)

    return None

  def _widen_array_size_on_mutation(
    self, node: MemberAccessNode, receiver_type: ArrayType
  ) -> None:
    """Clears inferred static sizes when a dynamic array is mutated."""
    if node.member in ("push", "pop", "insert", "remove", "clear"):
      self._widen_dynamic_array_sizes_for_lvalue(node.receiver)

  def _error_no_member(
    self,
    owner_desc: str,
    member: str,
    node: ASTNode,
    candidates: Any,
    *,
    noun: str = "member",
  ) -> Type:
    """Reports a missing field/method with an optional typo or synonym hint."""
    self.error(
      f"{owner_desc} has no {noun} '{member}'.",
      node=node,
      hint=format_builtin_member_hint(owner_desc, member, candidates),
    )
    return PrimitiveType("none")

  def _resolve_coroutine_member(
    self, node: MemberAccessNode, receiver_type: CoroutineType
  ) -> Type:
    """Resolves `.step()`, `.is_done()`, and `.reset()` on a coroutine."""
    if self._is_type_expression(node.receiver):
      self.error(
        f"Cannot access instance method '{node.member}' on coroutine type.",
        node=node,
      )
      return ErrorType()
    if node.member in COROUTINE_METHODS:
      res = self.context.get_or_create_member(node)
      res.is_coroutine_method = True
      res.coroutine_method = node.member
      res.coroutine_receiver_type = receiver_type
      y_type = receiver_type.yield_type
      if node.member == "step":
        if isinstance(y_type, OptionalType):
          res.target_name = "step_opt"
        ret_t = (
          VOID_TYPE if isinstance(y_type, NoneType) else OptionalType(y_type)
        )
        return FunctionType(
          [receiver_type],
          ret_t,
          param_mutabilities=[True],
          param_names=["self"],
          has_self=True,
        )
      if node.member == "is_done":
        return FunctionType(
          [receiver_type],
          PrimitiveType("bool"),
          param_mutabilities=[False],
          param_names=["self"],
          has_self=True,
        )
      if node.member == "reset":
        return FunctionType(
          [receiver_type],
          VOID_TYPE,
          param_mutabilities=[True],
          param_names=["self"],
          has_self=True,
        )
    return self._error_no_member(
      "Coroutine", node.member, node, COROUTINE_METHODS, noun="method"
    )

  def _resolve_builtin_receiver_member(
    self, node: MemberAccessNode, receiver_type: Type
  ) -> Type | None:
    """Resolves member access on builtin, module, enum, and trait types."""
    if isinstance(receiver_type, StringType):
      is_type_recv = self._is_type_expression(node.receiver)
      if node.member == "from":
        if not is_type_recv:
          self.error(
            "Cannot call static method 'from' on a 'String' instance; "
            "call 'String.from(...)' instead.",
            node=node,
          )
          return ErrorType()
        self.context.get_or_create_member(node).is_string_from = True
        return FunctionType([StringType()], StringType())
      if is_type_recv:
        self.error(
          f"Cannot access instance method '{node.member}' on type 'String'.",
          node=node,
        )
        return ErrorType()
      method = STRING_METHODS.get(node.member)
      if method:
        self.context.get_or_create_member(node).is_string_method = True
        return method
      return self._error_no_member(
        "String", node.member, node, STRING_METHODS, noun="method"
      )

    if isinstance(receiver_type, ArrayType):
      if self._is_type_expression(node.receiver):
        self.error(
          f"Cannot access instance method '{node.member}' on array type.",
          node=node,
        )
        return ErrorType()
      self._widen_array_size_on_mutation(node, receiver_type)
      return CollectionChecker.resolve_array_member(self, node, receiver_type)

    if isinstance(receiver_type, MapType):
      if self._is_type_expression(node.receiver):
        self.error(
          f"Cannot access instance method '{node.member}' on map type.",
          node=node,
        )
        return ErrorType()
      return CollectionChecker.resolve_map_member(self, node, receiver_type)

    if isinstance(receiver_type, CoroutineType):
      return self._resolve_coroutine_member(node, receiver_type)

    if isinstance(receiver_type, ModuleType):
      if isinstance(node.receiver, IdentifierNode):
        mod_sym = self.symbol_table.lookup(node.receiver.name)
        if isinstance(mod_sym, ModuleSymbol):
          exp_sym = mod_sym.lookup_export(node.member)
          if exp_sym:
            return (
              exp_sym.symbol_type if isinstance(exp_sym, Symbol) else exp_sym
            )
          mod_path = mod_sym.module_path or ""
          if node.member in _ASSERTION_NAMES and (
            mod_path == "std.testing"
            or mod_path == "testing"
            or mod_path.endswith(".testing")
          ):
            return make_testing_assertion_type(node.member)
          if mod_sym.has_parse_error:
            # Suppress cascading missing-export diagnostics when the imported
            # module failed to parse; the root E_SYNTAX error is reported.
            return ErrorType()
          if mod_sym.exports or mod_sym.file_path:
            self.error(
              f"Module '{mod_sym.name}' has no exported member "
              f"'{node.member}'.",
              node=node,
            )
      return PrimitiveType("none")

    if isinstance(receiver_type, EnumType):
      if not self._is_type_expression(node.receiver):
        self.error(
          f"Cannot access enum member '{node.member}' on an instance of "
          f"'{receiver_type.name}'; access "
          f"'{receiver_type.name}.{node.member}' on the enum type instead.",
          node=node,
        )
        return ErrorType()
      if node.member == "from":
        res = self.context.get_or_create_member(node)
        res.is_enum_from = True
        res.enum_type = receiver_type
        return FunctionType([StringType()], OptionalType(receiver_type))
      if node.member in receiver_type.variants:
        return receiver_type
      return self._error_no_member(
        f"Enum '{receiver_type.name}'",
        node.member,
        node,
        receiver_type.variants,
      )

    if isinstance(receiver_type, TraitType):
      is_type_recv = self._is_type_expression(node.receiver)
      method = receiver_type.methods.get(node.member)
      if method:
        is_static = (
          isinstance(method.ast_decl, TraitMemberNode)
          and method.ast_decl.modifier == "static"
        )
        if is_type_recv and not is_static:
          self.error(
            f"Cannot access instance method '{node.member}' on trait type "
            f"'{receiver_type.name}'.",
            node=node,
          )
          return ErrorType()
        is_ext = receiver_type.is_extern_handle or self._is_extern_receiver(
          node.receiver
        )
        if not is_type_recv and is_static and not is_ext:
          self.error(
            f"Cannot call static method '{node.member}' on an instance of "
            f"trait '{receiver_type.name}'; call "
            f"'{receiver_type.name}.{node.member}(...)' instead.",
            node=node,
          )
          return ErrorType()
        res = self.context.get_or_create_member(node)
        if method.extern_name:
          res.target_name = method.extern_name
        res.is_static_method = is_static
        res.is_instance_method = not is_static
        return method
      if (
        not is_type_recv
        and node.member in _ASSERTION_NAMES
        and (
          receiver_type is self.symbol_table.testcase_trait
          or receiver_type.name == "TestCase"
        )
      ):
        self.context.get_or_create_member(node).is_instance_method = True
        return make_testing_assertion_type(node.member)
      return self._error_no_member(
        f"Trait '{receiver_type.name}'",
        node.member,
        node,
        receiver_type.methods,
      )

    if (
      node.member in _ASSERTION_NAMES
      and isinstance(receiver_type, StructType)
      and not self._is_struct_type_receiver(node.receiver)
      and (
        receiver_type.name == "TestContext"
        or receiver_type.implements_trait(
          self.symbol_table.testcase_trait, self.symbol_table
        )
      )
    ):
      self.context.get_or_create_member(node).is_instance_method = True
      return make_testing_assertion_type(node.member)

    return None

  def _resolve_shared_ref_method(
    self, node: MemberAccessNode, receiver_type: SharedRefType
  ) -> FunctionType | None:
    """Resolves `.share()` and `.downgrade()` on a `SharedRef<T>` receiver."""
    if node.member == "share":
      res = self.context.get_or_create_member(node)
      res.is_shared_ref_share = True
      res.is_instance_method = True
      return FunctionType(
        [receiver_type], receiver_type, param_names=["self"], has_self=True
      )
    if node.member == "downgrade":
      res = self.context.get_or_create_member(node)
      res.is_shared_ref_downgrade = True
      res.is_instance_method = True
      return FunctionType(
        [receiver_type],
        WeakRefType(receiver_type.inner_type),
        param_names=["self"],
        has_self=True,
      )
    return None

  def _unwrap_ref_layers(
    self,
    node: MemberAccessNode,
    receiver_type: Type,
    *,
    allow_shared_methods: bool,
  ) -> tuple[Type, FunctionType | None]:
    """Peels nested Ref/SharedRef wrappers, returning early on SharedRef ops."""
    while isinstance(receiver_type, (RefType, SharedRefType)):
      if allow_shared_methods and isinstance(receiver_type, SharedRefType):
        shared_method = self._resolve_shared_ref_method(node, receiver_type)
        if shared_method is not None:
          return receiver_type, shared_method
      receiver_type = receiver_type.inner_type
      self.context.get_or_create_member(node).is_auto_deref = True
    return receiver_type, None

  def _handle_optional_member_access(
    self, node: MemberAccessNode, receiver_type: Type
  ) -> tuple[bool, Type]:
    """Resolves `?.` chaining and `.extract()` on optional receivers.

    Returns `(done, result_type)` where `done=True` means `result_type` is the
    final type of `node`, and `done=False` unwraps `receiver_type` for further
    member lookup.
    """
    if node.is_optional:
      if not isinstance(receiver_type, OptionalType):
        self.error("Optional chaining '?.' requires an optional receiver.")
        return (True, PrimitiveType("none"))
      unwrapped = receiver_type.base_type
      if isinstance(unwrapped, OptionalType) and node.member == "extract":
        self.error(
          "Cannot call '.extract()' through optional chaining '?.'; unwrap "
          "with 'if var' or 'guard var' first.",
          node=node,
          code="E_IMMUTABLE_ASSIGN",
        )
        return (True, unwrapped)
      return (False, unwrapped)
    if isinstance(receiver_type, OptionalType):
      if node.member == "extract":
        res = self.context.get_or_create_member(node)
        res.is_optional_extract = True
        res.is_instance_method = True
        return (
          True,
          FunctionType(
            [receiver_type],
            receiver_type,
            param_names=["self"],
            has_self=True,
          ),
        )
      self.error(
        "Must use optional chaining '?.' to access properties on an optional "
        "receiver."
      )
      return (True, PrimitiveType("none"))
    return (False, receiver_type)

  def visit_MemberAccessNode(self, node: MemberAccessNode) -> Type:
    """Resolves field, method, enum variant, and module member accesses."""
    if isinstance(node.receiver, MoveNode):
      self.error(
        f"Cannot access member '{node.member}' on moved variable "
        f"'{node.receiver.name}'.",
        node=node,
      )
      return PrimitiveType("none")

    existing_res = self.context.get_member(node)
    if existing_res is not None and existing_res.has_diagnosed_module_import:
      return existing_res.diagnosed_module_type or PrimitiveType("none")

    diagnosed_type = self._diagnose_unaliased_module_access(node)
    if diagnosed_type is not None:
      return diagnosed_type

    is_self_recv = (
      self.is_in_init
      and isinstance(node.receiver, IdentifierNode)
      and node.receiver.name == "self"
    )
    if is_self_recv:
      old_allow = self._allow_uninit_self_receiver
      self._allow_uninit_self_receiver = True
      try:
        receiver_type = self.visit(node.receiver)
      finally:
        self._allow_uninit_self_receiver = old_allow
    else:
      receiver_type = self.visit(node.receiver)

    # Peel nested Ref/SharedRef layers before optional chaining so
    # `Ref<Box?>` (`r?.x`) and `Ref<Ref<Box>>` (`r2.x`) work seamlessly.
    receiver_type, shared_method = self._unwrap_ref_layers(
      node, receiver_type, allow_shared_methods=not node.is_optional
    )
    if shared_method is not None:
      return shared_method

    # Validate optional chaining against OptionalType receivers.
    opt_res = self._handle_optional_member_access(node, receiver_type)
    if opt_res[0]:
      return opt_res[1]
    receiver_type = opt_res[1]

    builtin_res = self._resolve_builtin_receiver_member(node, receiver_type)
    if builtin_res is not None:
      return builtin_res

    # Handle smart-pointer methods and auto-deref after optional unwrapping.
    receiver_type, shared_method = self._unwrap_ref_layers(
      node, receiver_type, allow_shared_methods=True
    )
    if shared_method is not None:
      return shared_method

    if isinstance(receiver_type, WeakRefType):
      if node.member == "upgrade":
        res = self.context.get_or_create_member(node)
        res.is_weak_ref_upgrade = True
        res.is_instance_method = True
        return FunctionType(
          [receiver_type],
          OptionalType(SharedRefType(receiver_type.inner_type)),
          param_names=["self"],
          has_self=True,
        )
      self.error(
        f"WeakRef has no member '{node.member}'; call '.upgrade()' to "
        "access the underlying value.",
        node=node,
      )
      return PrimitiveType("none")

    # Re-check builtin receivers (String, Array, Map, Coroutine, Enum, Trait)
    # after auto-deref from Ref<T>/SharedRef<T>.
    deref_res = self.context.get_member(node)
    if deref_res is not None and deref_res.is_auto_deref:
      builtin_res = self._resolve_builtin_receiver_member(node, receiver_type)
      if builtin_res is not None:
        return builtin_res

    if not isinstance(receiver_type, StructType):
      return self._error_no_member(
        f"Type '{receiver_type}'", node.member, node, ()
      )

    special = self._check_special_struct_member(node, receiver_type)
    if special is not None:
      return special

    if self._is_struct_type_receiver(node.receiver):
      return self._resolve_struct_type_member_access(node, receiver_type)

    field = receiver_type.fields.get(node.member)
    if field:
      if (
        is_self_recv
        and node.member not in self.initialized_fields
        and not isinstance(field.field_type, OptionalType)
        and not field.has_explicit_default
      ):
        self.error(
          f"Cannot read field 'self.{node.member}' before it is initialized "
          "in '__init__'.",
          node=node,
        )
      # Flatten T?? -> T? when optional chaining accesses an optional field.
      if node.is_optional:
        if isinstance(field.field_type, OptionalType):
          return field.field_type
        return OptionalType(field.field_type)
      return field.field_type

    static_field = receiver_type.get_static_field(
      node.member, self.symbol_table
    )
    if static_field is not None:
      self.error(
        f"Cannot access static field '{node.member}' on an instance of "
        f"'{receiver_type.name}'; access "
        f"'{receiver_type.name}.{node.member}' instead.",
        node=node,
      )
      return static_field.field_type

    method = receiver_type.get_method(node.member, self.symbol_table)
    if method:
      if method.modifier == "static":
        self.error(
          f"Cannot call static method '{node.member}' on an instance of "
          f"'{receiver_type.name}'; call "
          f"'{receiver_type.name}.{node.member}(...)' instead.",
          node=node,
        )
        return method.method_type
      if is_self_recv:
        missing = self._get_uninitialized_init_fields()
        if missing:
          self.error(
            f"Cannot call method '{node.member}' on 'self' in '__init__' "
            f"before initializing required field(s): {', '.join(missing)}.",
            node=node,
          )
      res = self.context.get_or_create_member(node)
      res.is_static_method = False
      res.is_instance_method = True
      return method.method_type

    return self._error_no_member(
      f"Struct '{receiver_type.name}'",
      node.member,
      node,
      (*receiver_type.fields, *receiver_type.methods),
    )

  def _check_special_struct_member(
    self, node: MemberAccessNode, receiver_type: StructType
  ) -> Type | None:
    """Validates access to `__proto__`, `__del__`, and `__copy__`."""
    if node.member == "__proto__":
      if self._is_struct_type_receiver(node.receiver):
        self.error(
          f"Cannot access '__proto__' on type '{receiver_type.name}'; "
          "'__proto__' is only available on instances.",
          node=node,
        )
        return ErrorType()
      if not receiver_type.is_prototype:
        self.error(
          f"Cannot access '__proto__' on standard struct "
          f"'{receiver_type.name}'; '__proto__' is only available on "
          "'proto' instances.",
          node=node,
        )
        return PrimitiveType("none")
      return OptionalType(receiver_type)
    if node.member == "__del__":
      self.error("Destructor '__del__' cannot be manually invoked.")
      return PrimitiveType("none")
    if node.member == "__copy__":
      self.error(
        "Copy hook '__copy__' cannot be manually invoked; use 'copy <expr>'."
      )
      return PrimitiveType("none")
    return None

  def _is_type_expression(self, expr: ASTNode) -> bool:
    """Returns True if *expr* denotes a compile-time type (struct, enum, trait,
    builtin type, or type alias) rather than a runtime value.
    """
    if isinstance(expr, IdentifierNode):
      sym = self.symbol_table.lookup(expr.name)
      if sym is not None:
        return isinstance(sym, (StructSymbol, EnumSymbol, TraitSymbol)) or (
          isinstance(sym, VariableSymbol) and sym.is_type_alias
        )
      return self.symbol_table.lookup_type(expr.name) is not None
    if (
      isinstance(expr, MemberAccessNode)
      and isinstance(expr.receiver, IdentifierNode)
      and not expr.is_optional
    ):
      mod_sym = self.symbol_table.lookup(expr.receiver.name)
      if isinstance(mod_sym, ModuleSymbol):
        exp_sym = mod_sym.lookup_export(expr.member)
        return isinstance(
          exp_sym, (StructSymbol, EnumSymbol, TraitSymbol, Type)
        ) or (isinstance(exp_sym, VariableSymbol) and exp_sym.is_type_alias)
    return False

  def _is_extern_receiver(self, expr: ASTNode) -> bool:
    """Returns True if *expr* is rooted at an `@extern` host variable
    (e.g. `love.graphics` on `@extern var love: Love`).
    """
    curr: ASTNode | None = expr
    while isinstance(curr, (MemberAccessNode, IndexExprNode)):
      curr = curr.receiver if isinstance(curr, MemberAccessNode) else curr.array
    if isinstance(curr, IdentifierNode):
      sym = self.symbol_table.lookup(curr.name)
      return isinstance(sym, VariableSymbol) and sym.is_extern
    return False

  def _struct_has_init(
    self, st: StructType, _visited: set[int] | None = None
  ) -> bool:
    """Returns True if *st* or any ancestor struct defines `__init__`."""
    seen = _visited if _visited is not None else set()
    if id(st) in seen:
      return False
    seen.add(id(st))
    if "__init__" in st.methods:
      return True
    for p_type in st.parent_types:
      if isinstance(p_type, StructType) and self._struct_has_init(p_type, seen):
        return True
    if not st.parent_types and st.parent_names:
      for p_name in st.parent_names:
        p_type = self.symbol_table.lookup_type(p_name)
        if isinstance(p_type, StructType) and self._struct_has_init(
          p_type, seen
        ):
          return True
    return False

  def _is_externally_encapsulated_struct(self, st: StructType) -> bool:
    """Returns True if *st* is an imported struct with `__init__` accessed
    outside its defining module.
    """
    if not st.is_imported or not self._struct_has_init(st):
      return False
    return not (
      st.defining_module
      and self.source_file_path
      and str(Path(st.defining_module).resolve())
      == str(Path(self.source_file_path).resolve())
    )

  def _find_encapsulated_field_in_chain(
    self, expr: ASTNode
  ) -> tuple[str, str] | None:
    """Walks an lvalue chain and returns `(field_name, struct_name)` if any
    member access traverses a field of an externally encapsulated struct.
    """
    curr: Any = expr
    while curr is not None:
      if isinstance(curr, MemberAccessNode):
        recv_type = self.node_types.get(curr.receiver)
        if isinstance(recv_type, OptionalType):
          recv_type = recv_type.base_type
        if isinstance(recv_type, RefType):
          recv_type = recv_type.inner_type
        if (
          isinstance(recv_type, StructType)
          and self._is_externally_encapsulated_struct(recv_type)
          and curr.member in recv_type.fields
        ):
          return (curr.member, recv_type.name)
        curr = curr.receiver
      elif isinstance(curr, IndexExprNode):
        curr = curr.array
      else:
        break
    return None

  def _emit_encapsulation_error(
    self, field_name: str, struct_name: str, node: ASTNode
  ) -> None:
    """Emits the standardized cross-module `__init__` encapsulation error."""
    self.error(
      f"Cannot mutate field '{field_name}' of encapsulated struct "
      f"'{struct_name}' outside its defining module; mutate via "
      "methods instead.",
      node=node,
      code="E_ENCAPSULATED_FIELD_MUTATION",
      hint=(
        "Structs with '__init__' lock fields from external mutation. "
        "Add a 'var func' mutator method or omit '__init__' and use "
        "a plain data struct with a factory function."
      ),
    )

  def _is_struct_type_receiver(self, expr: ASTNode) -> bool:
    """Returns True if *expr* refers to a struct type rather than a value."""
    if isinstance(expr, IdentifierNode):
      sym = self.symbol_table.lookup(expr.name)
      if sym is not None:
        return isinstance(sym, StructSymbol) or (
          isinstance(sym, VariableSymbol)
          and sym.is_type_alias
          and isinstance(sym.symbol_type, StructType)
        )
      return isinstance(self.symbol_table.lookup_type(expr.name), StructType)
    if (
      isinstance(expr, MemberAccessNode)
      and isinstance(expr.receiver, IdentifierNode)
      and not expr.is_optional
    ):
      mod_sym = self.symbol_table.lookup(expr.receiver.name)
      if isinstance(mod_sym, ModuleSymbol):
        exp_sym = mod_sym.lookup_export(expr.member)
        return isinstance(exp_sym, (StructSymbol, StructType)) or (
          isinstance(exp_sym, VariableSymbol)
          and exp_sym.is_type_alias
          and isinstance(exp_sym.symbol_type, StructType)
        )
    return False

  def _resolve_struct_type_member_access(
    self, node: MemberAccessNode, receiver_type: StructType
  ) -> Type:
    """Resolves `StructType.member` for static fields, static methods, or
    ancestor dispatch.
    """
    if node.member == "__init__":
      self.error(
        f"Cannot call '__init__' directly on '{receiver_type.name}'; "
        f"use ': {receiver_type.name}(...)' in a subclass '__init__' or "
        f"'{receiver_type.name}(...)' to construct.",
        node=node,
      )
      return PrimitiveType("none")

    static_field = receiver_type.get_static_field(
      node.member, self.symbol_table
    )
    if static_field is not None:
      return static_field.field_type

    if node.member in receiver_type.fields:
      self.error(
        f"Cannot access instance field '{node.member}' on type "
        f"'{receiver_type.name}'.",
        node=node,
      )
      return PrimitiveType("none")

    method = receiver_type.get_method(node.member, self.symbol_table)
    if not method:
      cands = (*receiver_type.static_fields, *receiver_type.methods)
      return self._error_no_member(
        f"Struct '{receiver_type.name}'", node.member, node, cands
      )

    if method.modifier == "static":
      res = self.context.get_or_create_member(node)
      res.is_static_method = True
      res.is_instance_method = False
      return method.method_type

    node_res = self.context.get_member(node)
    if not (node_res is not None and node_res.is_call):
      self.error(
        f"Cannot reference unbound instance method "
        f"'{receiver_type.name}.{node.member}' as a value; call it with "
        "'(self, ...)' inside a subclass method.",
        node=node,
      )
      return PrimitiveType("none")

    self_sym = self.symbol_table.lookup("self")
    if not self.current_struct or not isinstance(self_sym, VariableSymbol):
      self.error(
        f"Qualified method call '{receiver_type.name}.{node.member}(self, "
        "...)' "
        "is only allowed inside an instance method of a subclass.",
        node=node,
      )
      return PrimitiveType("none")

    if not self.current_struct.has_ancestor(receiver_type, self.symbol_table):
      if self.current_struct == receiver_type:
        self.error(
          f"Cannot use qualified ancestor dispatch "
          f"'{receiver_type.name}.{node.member}(self, ...)' on own struct "
          f"'{self.current_struct.name}'; use 'self.{node.member}(...)' "
          "instead.",
          node=node,
        )
      else:
        self.error(
          f"Struct '{receiver_type.name}' is not an ancestor of "
          f"'{self.current_struct.name}'.",
          node=node,
        )
      return PrimitiveType("none")

    if method.modifier == "var" and not self_sym.is_mutable:
      self.error(
        f"Cannot call mutating ancestor method "
        f"'{receiver_type.name}.{node.member}' from immutable method; "
        "declare the enclosing method as 'var func'.",
        node=node, code=ErrorCode.E_IMMUTABLE_ASSIGN, data=ImmutableMethodFix(),
      )
      return PrimitiveType("none")

    res = self.context.get_or_create_member(node)
    res.is_qualified_ancestor_call = True
    res.qualified_ancestor_type = receiver_type
    res.qualified_ancestor_method = method
    res.is_static_method = True
    res.is_instance_method = False

    mt = method.method_type
    fn_t = FunctionType(
      param_types=[self.current_struct, *mt.param_types],
      return_type=mt.return_type,
      param_names=["self", *mt.param_names],
      param_mutabilities=[method.modifier == "var", *mt.param_mutabilities],
      param_moves=[False, *mt.param_moves],
      has_self=False, num_defaults=mt.num_defaults,
      param_defaults=[None, *mt.param_defaults], ast_decl=mt.ast_decl,
    )
    # FunctionType.__init__ sets has_self=True when param_names[0] == "self";
    # clear it because qualified ancestor calls pass `self` explicitly.
    fn_t.has_self = False
    return fn_t
