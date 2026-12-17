"""Declaration and block AST visitor methods for TypeChecker."""

from typing import TYPE_CHECKING, Any

from sapphire.parser.ast import (
  ASTNode,
  BasicTypeNode,
  BlockNode,
  EnumDeclNode,
  ExportStmtNode,
  FuncDeclNode,
  IdentifierNode,
  ImplBlockNode,
  ImplMemberNode,
  ImportStmtNode,
  ParameterNode,
  ProgramNode,
  StructDeclNode,
  TraitDeclNode,
  TraitMemberNode,
  VarDeclNode,
)
from sapphire.semantics.arena_checker import ArenaChecker
from sapphire.semantics.declaration_pass import DeclarationPass
from sapphire.semantics.symbol_table import (
  CoroutineType,
  ErrorType,
  FunctionType,
  GenericTypeParameter,
  ModuleSymbol,
  NoneType,
  StructMethod,
  StructType,
  TraitType,
  Type,
  VariableSymbol,
  is_void_type,
)

if TYPE_CHECKING:
  from sapphire.semantics.type_checker import TypeChecker as _TypeCheckerBase
else:
  _TypeCheckerBase = object


class DeclVisitorMixin(_TypeCheckerBase):
  """Provides AST visitor methods for top-level declarations and blocks."""

  def visit_ProgramNode(self, node: ProgramNode) -> None:
    for imp in node.imports:
      self.visit(imp)
    for decl in node.declarations:
      if not isinstance(
        decl,
        (
          StructDeclNode,
          EnumDeclNode,
          TraitDeclNode,
          VarDeclNode,
          FuncDeclNode,
          ImplBlockNode,
        ),
      ):
        self.error(
          "Executable statements are not permitted at module scope. All "
          "executable logic must reside inside 'func main()' or a function.",
          node=decl,
        )
      else:
        if (
          isinstance(decl, VarDeclNode)
          and decl in self.context.prechecked_module_consts
        ):
          for name, sym in self.context.prechecked_symbols.get(
            decl, {}
          ).items():
            if sym is not None:
              self.symbol_table.define(name, sym)
          continue
        if (
          isinstance(decl, FuncDeclNode)
          and decl in self.context.already_type_checked_funcs
        ):
          continue
        self.visit(decl)
    if node.export_block:
      self.visit(node.export_block)

  def visit_ImportStmtNode(self, node: ImportStmtNode) -> None:
    pass

  def visit_ExportStmtNode(self, node: ExportStmtNode) -> None:
    seen_export_names: set[str] = set()
    for spec in node.specifiers:
      export_name = spec.alias or spec.symbol
      if export_name in seen_export_names:
        self.error(
          f"Duplicate export name '{export_name}' in export block.",
          node=spec,
          code="E_DUPLICATE_SYMBOL",
        )
        continue
      seen_export_names.add(export_name)
      if spec.module_prefix:
        mod_sym = self.symbol_table.lookup(spec.module_prefix)
        if not mod_sym or not isinstance(mod_sym, ModuleSymbol):
          self.error(
            f"Module '{spec.module_prefix}' is not imported.", node=spec
          )
        elif spec.symbol not in mod_sym.exports:
          self.error(
            f"Module '{spec.module_prefix}' does not export symbol "
            f"'{spec.symbol}'.",
            node=spec,
          )
      else:
        sym = self.symbol_table.lookup(spec.symbol)
        type_sym = self.symbol_table.lookup_type(spec.symbol)
        if not sym and not type_sym:
          self.error(
            f"Exported symbol '{spec.symbol}' is not defined in module.",
            node=spec,
          )
        elif isinstance(sym, ModuleSymbol):
          self.error(
            f"Cannot export module '{spec.symbol}' directly; re-export "
            f"specific members such as '{spec.symbol}.Foo' instead.",
            node=spec,
            code="E_INVALID_MODULE",
          )
        elif (
          isinstance(sym, VariableSymbol)
          and sym.is_mutable
          and not sym.is_extern
        ):
          self.error(
            f"Cannot export mutable module-level variable '{spec.symbol}'. "
            "Module-level mutable state cannot be exported.",
            node=spec,
          )

  def visit_StructDeclNode(self, node: StructDeclNode) -> None:
    struct_type = self.symbol_table.lookup_type(node.name)
    if isinstance(struct_type, StructType):
      self.node_types[node] = struct_type
    if (
      not isinstance(struct_type, StructType)
      or len(struct_type.parent_types) <= 1
    ):
      return
    checked_trait_methods: set[str] = set()
    trait_list: list[TraitType] = list(struct_type.implemented_trait_instances)
    if not trait_list:
      for trait_name in sorted(struct_type.implemented_traits):
        t_type = struct_type.implemented_trait_types.get(trait_name)
        if not isinstance(t_type, TraitType):
          t_lookup = self.symbol_table.lookup_type(trait_name)
          t_type = t_lookup if isinstance(t_lookup, TraitType) else None
        if isinstance(t_type, TraitType):
          trait_list.append(t_type)
    for trait_type in trait_list:
      for m_name in trait_type.methods:
        checked_trait_methods.add(m_name)
        if m_name in struct_type.methods:
          continue
        providers: list[tuple[StructType, StructMethod]] = []
        for parent in struct_type.parent_types:
          m = parent.get_method(m_name, self.symbol_table)
          if m is not None:
            providers.append((parent, m))
        if len(providers) > 1:
          first_parent, first_method = providers[0]
          for other_parent, other_method in providers[1:]:
            same_default = (
              first_method.is_trait_default
              and other_method.is_trait_default
              and first_method.impl_trait_name == other_method.impl_trait_name
            )
            if other_method is not first_method and not same_default:
              self.error(
                f"Ambiguous inherited trait method '{m_name}' from trait "
                f"'{trait_type.name}' in struct '{node.name}' (inherited from "
                f"'{first_parent.name}' and '{other_parent.name}'). "
                f"Override '{m_name}' in 'impl {trait_type.name} for "
                f"{node.name}' to disambiguate.",
                node=node,
              )
              break

    # Detect conflicting inherited inherent methods across multiple parents.
    def _collect_parent_method_names(
      st: StructType, seen: set[int]
    ) -> set[str]:
      if id(st) in seen:
        return set()
      seen.add(id(st))
      names = {
        m_name
        for m_name in st.methods
        if m_name not in ("__init__", "__del__", "__copy__")
      }
      for p in st.parent_types:
        names.update(_collect_parent_method_names(p, seen))
      if not st.parent_types and st.parent_names:
        for p_name in st.parent_names:
          p_t = self.symbol_table.lookup_type(p_name)
          if isinstance(p_t, StructType):
            names.update(_collect_parent_method_names(p_t, seen))
      return names

    inherent_names: set[str] = set()
    for parent in struct_type.parent_types:
      inherent_names.update(_collect_parent_method_names(parent, set()))

    for m_name in sorted(inherent_names):
      if m_name in struct_type.methods or m_name in checked_trait_methods:
        continue
      providers = []
      for parent in struct_type.parent_types:
        m = parent.get_method(m_name, self.symbol_table)
        if m is not None:
          providers.append((parent, m))
      if len(providers) > 1:
        first_parent, first_method = providers[0]
        for other_parent, other_method in providers[1:]:
          if other_method is not first_method:
            self.error(
              f"Ambiguous inherited method '{m_name}' in struct '{node.name}' "
              f"(inherited from '{first_parent.name}' and "
              f"'{other_parent.name}'). Override '{m_name}' in "
              f"'impl {node.name}' to disambiguate.",
              node=node,
            )
            break

  def visit_EnumDeclNode(self, node: EnumDeclNode) -> None:
    # Members already verified in pre-pass
    pass

  def _check_no_explicit_self(
    self, parameters: list[ParameterNode], node: ASTNode
  ) -> None:
    """Rejects explicit 'self' parameters in functions, methods, and traits."""
    for p in parameters:
      if p.name == "self":
        self.error(
          "Explicit 'self' parameter is not permitted; 'self' is always "
          "implicit in methods and traits.",
          node=node,
        )
        return

  def _check_duplicate_params(
    self, parameters: list[ParameterNode], node: ASTNode
  ) -> None:
    """Rejects duplicate parameter names in function, method, and trait
    signatures.
    """
    seen: set[str] = set()
    for p in parameters:
      if p.name in seen:
        self.error(
          f"Duplicate parameter name '{p.name}'.",
          node=node,
        )
      seen.add(p.name)

  def _check_non_void_params(
    self,
    parameters: list[ParameterNode],
    resolved_types: list[Type],
  ) -> list[Type]:
    """Rejects 'void' (and bare 'none') parameter types on functions, methods,
    and trait methods (SEM-2).
    """
    out: list[Type] = []
    for p, ptype in zip(parameters, resolved_types, strict=False):
      if p.name != "self" and (
        is_void_type(ptype) or isinstance(ptype, NoneType)
      ):
        self.error(
          f"Cannot use '{ptype}' as the type of parameter '{p.name}'.",
          node=p,
        )
        out.append(ErrorType())
      else:
        out.append(ptype)
    return out

  def _export_var_param_is_reassigned(
    self,
    body: Any,
    param_name: str,
    visited: set[tuple[int, str]] | None = None,
  ) -> bool:
    """Returns True if *param_name* is directly reassigned or moved in *body*.

    Host callbacks (`@export`) pass mutable containers directly by reference
    without Sapphire's 1-element reference box, so field/index mutations
    propagate back to the host caller, whereas rebinding the parameter itself
    (`t = ...`) or moving it would be silently lost on the host side.
    """
    from dataclasses import fields as dataclass_fields

    from sapphire.parser.ast import (
      AssignmentNode,
      ASTNode,
      CallNode,
      IdentifierNode,
      MoveNode,
    )
    from sapphire.semantics.symbol_table import FunctionSymbol

    if visited is None:
      visited = set()
    found = False

    def _walk(cur: Any) -> None:
      nonlocal found
      if found or cur is None:
        return
      if isinstance(cur, AssignmentNode):
        for target in cur.targets:
          if isinstance(target, IdentifierNode) and target.name == param_name:
            found = True
            return
          _walk(target)
        for expr in cur.exprs:
          _walk(expr)
        return
      if isinstance(cur, MoveNode) and cur.name == param_name:
        found = True
        return
      if isinstance(cur, CallNode) and isinstance(cur.callee, IdentifierNode):
        callee_sym = self.symbol_table.lookup(cur.callee.name)
        callee_decl = (
          callee_sym.ast_decl
          if isinstance(callee_sym, FunctionSymbol)
          else None
        )
        if (
          isinstance(callee_decl, FuncDeclNode)
          and callee_decl.body is not None
        ):
          p_names = [p.name for p in callee_decl.parameters]
          for idx, arg in enumerate(cur.arguments):
            if (
              isinstance(arg.expr, IdentifierNode)
              and arg.expr.name == param_name
            ):
              p_idx = (
                p_names.index(arg.name)
                if arg.name and arg.name in p_names
                else idx
              )
              if (
                0 <= p_idx < len(callee_decl.parameters)
                and callee_decl.parameters[p_idx].is_mutable
              ):
                callee_param = callee_decl.parameters[p_idx].name
                key = (id(callee_decl), callee_param)
                if key not in visited:
                  visited.add(key)
                  if self._export_var_param_is_reassigned(
                    callee_decl.body, callee_param, visited
                  ):
                    found = True
                    return
      if isinstance(cur, list):
        for item in cur:
          _walk(item)
        return
      if isinstance(cur, ASTNode):
        for f in dataclass_fields(cur):
          v = getattr(cur, f.name)
          if isinstance(v, (ASTNode, list)):
            _walk(v)

    _walk(body)
    return found

  def _check_export_var_params(
    self,
    decl: FuncDeclNode | TraitMemberNode,
    kind_label: str = "function",
  ) -> None:
    """Validates explicit 'var' parameters on '@export' functions and methods
    (LUA-12).

    Host callbacks invoke exported functions directly without Sapphire's boxed
    'var' reference ABI. Mutable 'self' receivers ('var func') and concrete,
    non-optional mutable container parameters (`struct` non-proto, `[T]`,
    `{K: V}`) that are never directly reassigned inside the body are permitted
    so callbacks like Love2D's `love.conf(var t: LoveConfig)` can mutate
    host-provided tables in place.
    """
    from sapphire.parser.ast import OptionalTypeNode
    from sapphire.semantics.types import ArrayType, MapType

    if not any(a.name == "export" for a in decl.annotations):
      return
    is_concrete_func = (
      isinstance(decl, FuncDeclNode)
      and not decl.type_params
      and decl.body is not None
    )
    for p in decl.parameters:
      if p.name != "self" and p.is_mutable:
        if (
          is_concrete_func
          and p.param_type is not None
          and not isinstance(p.param_type, OptionalTypeNode)
        ):
          # Resolve without emitting duplicate unknown-type diagnostics here;
          # only concrete non-proto structs, arrays, and maps qualify.
          saved_errors = len(self.errors)
          saved_diags = len(self.diagnostics)
          ptype = self._resolve_type_node(p.param_type)
          if len(self.errors) > saved_errors:
            del self.errors[saved_errors:]
            del self.diagnostics[saved_diags:]
            ptype = None
          is_mut_container = isinstance(ptype, (ArrayType, MapType)) or (
            isinstance(ptype, StructType) and not ptype.is_prototype
          )
          if is_mut_container:
            if self._export_var_param_is_reassigned(decl.body, p.name):
              self.error(
                f"Cannot reassign 'var' parameter '{p.name}' in '@export' "
                f"{kind_label} '{decl.name}'; external host callbacks only "
                "support in-place mutation of fields or elements.",
                node=p,
                code="E_INVALID_MODULE",
                hint=(
                  f"Mutate fields or elements of '{p.name}' in place instead "
                  f"of reassigning '{p.name}'."
                ),
              )
            continue
        self.error(
          f"Cannot declare parameter '{p.name}' as 'var' in '@export' "
          f"{kind_label} '{decl.name}'; external host callbacks cannot pass "
          "this type by mutable reference.",
          node=p,
          code="E_INVALID_MODULE",
          hint=(
            "Remove 'var' and return the updated value instead, or pass a "
            "mutable struct, array, or map."
          ),
        )

  def visit_ImplBlockNode(self, node: ImplBlockNode) -> None:
    for member in node.members:
      self._check_no_explicit_self(
        member.func_decl.parameters, member.func_decl
      )
      self._check_export_var_params(member.func_decl, kind_label="method")
    impl_tps = self._get_impl_type_params(node)
    struct_type = self.symbol_table.lookup_type(node.struct_name)
    if (
      isinstance(struct_type, StructType)
      and struct_type.type_params
      and node.struct_type_args
    ):
      has_concrete_arg = False
      for arg in node.struct_type_args:
        if not (isinstance(arg, BasicTypeNode) and arg.name in impl_tps):
          has_concrete_arg = True
          self.error(
            "Concrete type arguments in 'impl' header for generic struct "
            f"'{node.struct_name}' are not supported in v0.1.",
            node=arg,
            hint=(
              "Use generic type parameters matching "
              f"'struct {node.struct_name}<"
              f"{', '.join(struct_type.type_params)}>'."
            ),
          )
      if has_concrete_arg:
        return
    if impl_tps:
      self.symbol_table.enter_scope()
      try:
        for tp in impl_tps:
          self.symbol_table.define_type(tp, GenericTypeParameter(tp))
        for member in node.members:
          non_self = [
            p for p in member.func_decl.parameters if p.name != "self"
          ]
          resolved = [self._resolve_type_node(p.param_type) for p in non_self]
          self._check_non_void_params(non_self, resolved)
      finally:
        self.symbol_table.exit_scope()
      return
    if not struct_type or not isinstance(struct_type, StructType):
      return

    self.current_struct = struct_type
    self._current_impl_trait = None

    # If implementing a trait, verify contract is fully satisfied
    if node.trait_name:
      trait_type = self.symbol_table.lookup_type(node.trait_name)
      if isinstance(trait_type, TraitType):
        self._current_impl_trait = trait_type
        is_test_case = (
          trait_type is self.symbol_table.testcase_trait
          or node.trait_name.endswith(".TestCase")
        )
        if is_test_case:
          # Inject TestCase assertion methods onto struct methods if not defined
          # explicitly
          for trait_m_name, trait_sig in trait_type.methods.items():
            if trait_m_name not in struct_type.methods:
              struct_type.methods[trait_m_name] = StructMethod(
                trait_m_name,
                trait_sig,
                None,
                ast_decl=trait_sig.ast_decl,
              )
        else:
          trait_type_map: dict[str, Type] = {}
          if trait_type.type_params and node.trait_type_args:
            resolved_args = [
              self._resolve_type_node(t) for t in node.trait_type_args
            ]
            trait_type_map = dict(
              zip(trait_type.type_params, resolved_args, strict=False)
            )
          for trait_method_name, trait_sig in trait_type.methods.items():
            expected_sig = (
              self._substitute_type_params(trait_sig, trait_type_map)
              if trait_type_map
              else trait_sig
            )
            impl_method = struct_type.get_method(
              trait_method_name, self.symbol_table
            )
            if impl_method is None:
              self.error(
                f"Struct '{node.struct_name}' does not implement trait method "
                f"'{trait_method_name}' of '{node.trait_name}'."
              )
            else:
              impl_sig = impl_method.method_type
              if impl_sig != expected_sig:
                self.error(
                  f"Method '{trait_method_name}' in struct "
                  f"'{node.struct_name}' "
                  f"has signature {impl_sig}, but trait '{node.trait_name}' "
                  f"requires {expected_sig}."
                )
              trait_mod = (
                trait_sig.ast_decl.modifier
                if isinstance(trait_sig.ast_decl, TraitMemberNode)
                else None
              )
              impl_mod = impl_method.modifier
              if trait_mod is None and impl_mod == "var":
                self.error(
                  f"Method '{trait_method_name}' in struct "
                  f"'{node.struct_name}' "
                  f"is declared 'var', but trait '{node.trait_name}' requires "
                  "an immutable method."
                )
              elif trait_mod != "static" and impl_mod == "static":
                self.error(
                  f"Method '{trait_method_name}' in struct "
                  f"'{node.struct_name}' "
                  f"is declared 'static', but trait '{node.trait_name}' "
                  "requires "
                  "an instance method."
                )
              elif trait_mod == "static" and impl_mod != "static":
                self.error(
                  f"Method '{trait_method_name}' in struct "
                  f"'{node.struct_name}' "
                  f"is an instance method, but trait '{node.trait_name}' "
                  "requires a 'static' method."
                )
      else:
        self.error(f"Trait '{node.trait_name}' is not defined.")

    # Check each method implementation
    inst_note = self._mono_instantiation_notes.get(id(node))
    if inst_note is not None:
      self._instantiation_stack.append(inst_note)
    try:
      for member in node.members:
        self.visit(member)
    finally:
      if inst_note is not None:
        self._instantiation_stack.pop()

    self._current_impl_trait = None
    self.current_struct = None

  def _expr_references_self(self, expr: ASTNode) -> bool:
    if not expr:
      return False
    if isinstance(expr, IdentifierNode) and expr.name == "self":
      return True
    for _, attr_val in expr.iter_fields():
      if isinstance(attr_val, ASTNode):
        if self._expr_references_self(attr_val):
          return True
      elif isinstance(attr_val, list):
        for item in attr_val:
          if isinstance(item, ASTNode) and self._expr_references_self(item):
            return True
    return False

  def _check_parameter_defaults(
    self,
    parameters: list[ParameterNode],
    resolved_types: list[Type],
  ) -> None:
    """Type-checks parameter default expressions against declared parameter
    types.
    """
    for p, ptype in zip(parameters, resolved_types, strict=False):
      if p.name == "self" or p.default_expr is None:
        continue
      old_expected = self.expected_type
      self.expected_type = ptype
      try:
        expr_type = self.visit(p.default_expr)
      finally:
        self.expected_type = old_expected
      if not expr_type.is_compatible(ptype):
        self.error(
          f"Default expression of type '{expr_type}' is not compatible "
          f"with parameter '{p.name}' of type '{ptype}'.",
          node=p,
        )

  def _check_missing_return(
    self,
    func_decl: FuncDeclNode | TraitMemberNode,
    func_type: FunctionType,
  ) -> None:
    """Verifies that non-void, non-coroutine, non-extern functions return on all
    paths.
    """
    if func_decl.body is None:
      return
    if any(a.name == "extern" for a in func_decl.annotations):
      return
    ret_types = func_type.return_types
    if not ret_types:
      return
    if len(ret_types) == 1 and isinstance(ret_types[0], CoroutineType):
      return
    if not self._block_always_returns(func_decl.body):
      ret_desc = (
        str(ret_types[0])
        if len(ret_types) == 1
        else f"({', '.join(str(t) for t in ret_types)})"
      )
      self.error(
        f"Function '{func_decl.name}' with return type '{ret_desc}' does not "
        "return a value on all code paths.",
        node=func_decl,
      )

  def _check_coroutine_var_params(
    self,
    parameters: list[ParameterNode],
    ret_types: list[Type],
  ) -> None:
    """Rejects mutable 'var' parameters on Coroutine<T>-returning callables."""
    if not (len(ret_types) == 1 and isinstance(ret_types[0], CoroutineType)):
      return
    for p in parameters:
      if getattr(p, "is_mutable", False) and p.name != "self":
        self.error(
          f"Coroutine parameter '{p.name}' cannot be declared 'var' because "
          "mutations inside a suspended coroutine cannot write back to the "
          "caller's stack variable.",
          node=p,
          code="E_INVALID_COROUTINE",
          hint=(
            "Use a 'var func' method on a struct to mutate 'self' across "
            "yields, or yield updated values back to the caller."
          ),
        )

  def visit_ImplMemberNode(self, node: ImplMemberNode) -> None:
    func_decl = node.func_decl
    struct_type = self.current_struct
    self._check_duplicate_params(func_decl.parameters, func_decl)

    # Enter scope of method
    self.symbol_table.enter_scope()
    old_moved_symbols = set(self.moved_symbols)
    old_uninit_symbols = set(self.uninitialized_symbols)
    self._restore_moved_symbols(set())
    self.uninitialized_symbols = set()
    old_function_scope = self.current_function_scope
    self.current_function_scope = self.symbol_table.current_scope
    old_current_function = self.current_function

    existing_method = (
      struct_type.methods.get(func_decl.name)
      if struct_type is not None
      else None
    )
    existing_params = (
      existing_method.method_type.param_types
      if existing_method is not None
      else []
    )
    resolved_params: list[Type] = []
    for idx, p in enumerate(func_decl.parameters):
      if p.name == "self" and p.param_type is None and struct_type is not None:
        resolved_params.append(struct_type)
      else:
        ptype = self._resolve_type_node(p.param_type)
        if is_void_type(ptype) or isinstance(ptype, NoneType):
          already_reported = idx < len(existing_params) and isinstance(
            existing_params[idx], ErrorType
          )
          if not already_reported:
            self.error(
              f"Cannot use '{ptype}' as the type of parameter '{p.name}'.",
              node=p,
            )
          resolved_params.append(ErrorType())
        else:
          resolved_params.append(ptype)
    self._check_parameter_defaults(func_decl.parameters, resolved_params)

    # Define parameters in scope before evaluating base initializers
    for p, ptype in zip(func_decl.parameters, resolved_params, strict=False):
      if p.name == "self":
        continue
      self.symbol_table.define(
        p.name, VariableSymbol(p.name, ptype, p.is_mutable, is_parameter=True)
      )
    self._on_parameters_defined(func_decl.parameters, resolved_params)

    # Reject base initializers on non-init methods
    if func_decl.base_initializers and func_decl.name != "__init__":
      self.error(
        "Base initializers are only permitted on constructor '__init__'.",
        node=func_decl,
      )

    # Setup constructor / destructor checking
    old_in_init = self.is_in_init
    old_in_del = self.is_in_del
    old_fields = self.initialized_fields
    old_init_assigned_arenas = self._init_assigned_arena_fields
    old_init_used_arenas = self._init_used_arena_fields
    self._init_assigned_arena_fields = set()
    self._init_used_arena_fields = set()
    parents_initialized = set()

    if func_decl.name == "__del__":
      self.is_in_del = True

    if func_decl.name == "__init__":
      self.is_in_init = True
      self.initialized_fields = set()

      if func_decl.base_initializers:
        if not struct_type or not struct_type.parent_names:
          self.error(
            f"Struct '{struct_type.name if struct_type else 'unknown'}' "
            "has no parent structs to initialize.",
            node=func_decl,
          )
        else:
          for base_init in func_decl.base_initializers:
            assert isinstance(base_init.callee, IdentifierNode)
            parent_name = base_init.callee.name
            if parent_name not in struct_type.parent_names:
              self.error(
                f"'{parent_name}' is not a parent of struct "
                f"'{struct_type.name}'.",
                node=base_init,
              )
              continue
            if parent_name in parents_initialized:
              self.error(
                f"Duplicate initialization of parent struct '{parent_name}'.",
                node=base_init,
              )
              continue
            parents_initialized.add(parent_name)

            has_self_ref = False
            for arg in base_init.arguments:
              if self._expr_references_self(arg.expr):
                self.error(
                  "References to 'self' are not allowed in base initializer "
                  "arguments.",
                  node=arg,
                )
                has_self_ref = True

            parent_type = self.symbol_table.lookup_type(parent_name)
            if isinstance(parent_type, StructType):
              init_method = parent_type.methods.get("__init__")
              if init_method:
                if not has_self_ref:
                  self._check_arguments(
                    base_init.arguments,
                    init_method.method_type,
                    is_constructor=True,
                    call_node=base_init,
                  )
                  self._check_aliasing(
                    base_init, init_method.method_type, is_constructor=True
                  )
                  ArenaChecker.check_call_var_sink_escape(
                    self,
                    base_init,
                    init_method.method_type,
                    is_constructor=True,
                  )
                  self._check_module_var_reentrancy(
                    base_init,
                    signature=init_method.method_type,
                    is_constructor=True,
                  )

                # Mark parent fields as initialized
                for f_name in parent_type.fields:
                  self.initialized_fields.add(f_name)
              else:
                self.error(
                  f"Parent struct '{parent_name}' does not define an "
                  "'__init__' constructor.",
                  node=base_init,
                )

      # Enforce all parents with __init__ are initialized
      if struct_type and struct_type.parent_names:
        for p_name in struct_type.parent_names:
          p_type = self.symbol_table.lookup_type(p_name)
          if (
            isinstance(p_type, StructType)
            and "__init__" in p_type.methods
            and p_name not in parents_initialized
          ):
            self.error(
              f"Constructor '__init__' of struct '{struct_type.name}' must "
              f"initialize parent struct '{p_name}'.",
              node=func_decl,
            )

    # Define 'self' unless it is a static method
    if node.modifier != "static" and struct_type is not None:
      is_mutable = (node.modifier == "var") or (
        func_decl.name in ("__init__", "__del__")
      )
      self.symbol_table.define(
        "self", VariableSymbol("self", struct_type, is_mutable)
      )

    # Save function signature context
    param_mutabilities = [p.is_mutable for p in func_decl.parameters]
    ret_types = self._resolve_return_types(func_decl)
    self._check_coroutine_var_params(func_decl.parameters, ret_types)
    num_defaults = sum(
      1 for p in func_decl.parameters if p.default_expr is not None
    )
    param_defaults = [p.default_expr for p in func_decl.parameters]
    self.current_function = FunctionType(
      resolved_params,
      ret_types,
      param_mutabilities,
      param_names=[p.name for p in func_decl.parameters],
      num_defaults=num_defaults,
      param_defaults=param_defaults,
      ast_decl=func_decl,
    )

    # Visit body
    self.visit(func_decl.body)
    self._check_missing_return(func_decl, self.current_function)

    # Verify constructor initializes all non-optional fields on fallthrough
    if (
      func_decl.name == "__init__"
      and struct_type
      and not self._block_terminates(func_decl.body)
    ):
      for f_name in self._get_uninitialized_init_fields():
        self.error(
          "Constructor '__init__' failed to initialize non-optional field "
          f"'{f_name}'."
        )

    # Restore constructor / destructor contexts
    self.is_in_init = old_in_init
    self.is_in_del = old_in_del
    self.initialized_fields = old_fields
    self._init_assigned_arena_fields = old_init_assigned_arenas
    self._init_used_arena_fields = old_init_used_arenas
    self.current_function = old_current_function
    self.current_function_scope = old_function_scope
    self._restore_moved_symbols(old_moved_symbols)
    self.uninitialized_symbols = old_uninit_symbols

    self.symbol_table.exit_scope()

  def visit_TraitDeclNode(self, node: TraitDeclNode) -> None:
    for member in node.members:
      self._check_no_explicit_self(member.parameters, member)
      self._check_duplicate_params(member.parameters, member)
      self._check_export_var_params(member, kind_label="trait method")
    trait_type = self.symbol_table.lookup_type(node.name)
    if not isinstance(trait_type, TraitType):
      return
    if node.type_params:
      self.symbol_table.enter_scope()
      for tp in node.type_params:
        self.symbol_table.define_type(tp, GenericTypeParameter(tp))
    try:
      for member in node.members:
        fn_type = trait_type.methods.get(member.name)
        if fn_type is None:
          continue
        checked_param_types = self._check_non_void_params(
          member.parameters, fn_type.param_types
        )
        self._check_parameter_defaults(member.parameters, checked_param_types)
        self._check_coroutine_var_params(
          member.parameters, fn_type.return_types
        )
        if member.body is None:
          continue
        # Type-check default trait method body once at the trait definition
        # with `self` typed as the trait itself (and generic type params in
        # scope when the trait is parameterized, SEM-15).
        self.symbol_table.enter_scope()
        old_moved_symbols = set(self.moved_symbols)
        old_uninit_symbols = set(self.uninitialized_symbols)
        self._restore_moved_symbols(set())
        self.uninitialized_symbols = set()
        old_function_scope = self.current_function_scope
        self.current_function_scope = self.symbol_table.current_scope
        old_current_function = self.current_function
        old_current_struct = self.current_struct
        self.current_struct = None
        try:
          if member.modifier != "static":
            is_self_mut = member.modifier == "var"
            self.symbol_table.define(
              "self",
              VariableSymbol(
                "self", trait_type, is_mutable=is_self_mut, is_parameter=True
              ),
            )
          for p, ptype in zip(
            member.parameters, checked_param_types, strict=False
          ):
            if p.name != "self":
              self.symbol_table.define(
                p.name,
                VariableSymbol(p.name, ptype, p.is_mutable, is_parameter=True),
              )
          self._on_parameters_defined(member.parameters, checked_param_types)
          self.current_function = fn_type
          self.visit(member.body)
          self._check_missing_return(member, fn_type)
        finally:
          self.current_struct = old_current_struct
          self.current_function = old_current_function
          self.current_function_scope = old_function_scope
          self._restore_moved_symbols(old_moved_symbols)
          self.uninitialized_symbols = old_uninit_symbols
          self.symbol_table.exit_scope()
    finally:
      if node.type_params:
        self.symbol_table.exit_scope()

  def _on_parameters_defined(
    self, parameters: list, resolved_params: list
  ) -> None:
    """Optional hook invoked inside a function/method scope after parameters are
    defined.
    """
    pass

  def visit_FuncDeclNode(self, node: FuncDeclNode) -> None:
    self._check_no_explicit_self(node.parameters, node)
    self._check_duplicate_params(node.parameters, node)
    if node.annotations:
      DeclarationPass.validate_annotations(self, node.annotations, node=node)
    self._check_export_var_params(node, kind_label="function")
    if node.base_initializers:
      self.error(
        "Base initializers are only permitted on constructor '__init__'.",
        node=node,
      )
    if node.type_params:
      self.symbol_table.enter_scope()
      try:
        for tp in node.type_params:
          self.symbol_table.define_type(tp, GenericTypeParameter(tp))
        resolved_generic_params = [
          self._resolve_type_node(p.param_type) for p in node.parameters
        ]
        self._check_non_void_params(node.parameters, resolved_generic_params)
        self._check_coroutine_var_params(
          node.parameters, self._resolve_return_types(node)
        )
      finally:
        self.symbol_table.exit_scope()
      return
    # Register parameters and check body
    self.symbol_table.enter_scope()
    old_moved_symbols = set(self.moved_symbols)
    old_uninit_symbols = set(self.uninitialized_symbols)
    self._restore_moved_symbols(set())
    self.uninitialized_symbols = set()
    old_function_scope = self.current_function_scope
    self.current_function_scope = self.symbol_table.current_scope
    old_current_function = self.current_function

    resolved_params = self._check_non_void_params(
      node.parameters,
      [self._resolve_type_node(p.param_type) for p in node.parameters],
    )
    self._check_parameter_defaults(node.parameters, resolved_params)

    for p, ptype in zip(node.parameters, resolved_params, strict=False):
      self.symbol_table.define(
        p.name, VariableSymbol(p.name, ptype, p.is_mutable, is_parameter=True)
      )
    self._on_parameters_defined(node.parameters, resolved_params)

    param_mutabilities = [p.is_mutable for p in node.parameters]
    ret_types = self._resolve_return_types(node)
    self._check_coroutine_var_params(node.parameters, ret_types)
    num_defaults = sum(1 for p in node.parameters if p.default_expr is not None)
    param_defaults = [p.default_expr for p in node.parameters]
    self.current_function = FunctionType(
      resolved_params,
      ret_types,
      param_mutabilities,
      param_names=[p.name for p in node.parameters],
      num_defaults=num_defaults,
      param_defaults=param_defaults,
      ast_decl=node,
    )

    self.visit(node.body)
    self._check_missing_return(node, self.current_function)

    self.current_function = old_current_function
    self.current_function_scope = old_function_scope
    self._restore_moved_symbols(old_moved_symbols)
    self.uninitialized_symbols = old_uninit_symbols
    self.symbol_table.exit_scope()

  def visit_BlockNode(self, node: BlockNode) -> None:
    self.symbol_table.enter_scope()
    try:
      self._visit_stmts_with_unwrap_nll(node.statements)
    finally:
      cur_scope = self.symbol_table.current_scope
      self.moved_symbols = {
        s for s in self.moved_symbols if s.scope_defined != cur_scope
      }
      self.uninitialized_symbols = {
        s for s in self.uninitialized_symbols if s.scope_defined != cur_scope
      }
      self.symbol_table.exit_scope()
