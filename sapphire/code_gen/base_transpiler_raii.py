"""RAII teardown, struct metadata, and copy classification mixin."""

from typing import TYPE_CHECKING, Any

from sapphire.parser.ast import (
  ArgumentNode,
  ArrayLiteralNode,
  ASTNode,
  BasicTypeNode,
  BinaryOpNode,
  BlockNode,
  CallNode,
  CastExprNode,
  CloneNode,
  CopyNode,
  EnumDeclNode,
  ExportStmtNode,
  FuncDeclNode,
  FunctionTypeNode,
  IdentifierNode,
  ImplBlockNode,
  IndexExprNode,
  InterpolatedStringNode,
  LambdaNode,
  LiteralNode,
  MapLiteralNode,
  MatchExprNode,
  MemberAccessNode,
  MoveNode,
  OptionalTypeNode,
  ProgramNode,
  StructDeclNode,
  StructFieldNode,
  StructInitializerNode,
  TernaryExprNode,
  TraitDeclNode,
  TraitMemberNode,
  UnaryOpNode,
  YieldNode,
)

if TYPE_CHECKING:
  from sapphire.code_gen.base_transpiler import (
    BaseTranspiler as _BaseTranspilerHost,
  )
else:
  _BaseTranspilerHost = object


def extract_type_name(t_node: ASTNode | None) -> str | None:
  """Extracts the base type name from a TypeNode."""
  if t_node is None:
    return None
  if isinstance(t_node, OptionalTypeNode):
    return extract_type_name(t_node.base_type)
  if isinstance(t_node, BasicTypeNode):
    return t_node.name
  return None


def get_return_type_names(func_node: ASTNode) -> list[str]:
  """Extracts all return type names from a FuncDeclNode."""
  res: list[str] = []
  if isinstance(func_node, (FuncDeclNode, TraitMemberNode, FunctionTypeNode)):
    for t in func_node.return_types:
      name = extract_type_name(t)
      if name:
        res.append(name)
  elif isinstance(func_node, LambdaNode) and func_node.return_type:
    name = extract_type_name(func_node.return_type)
    if name:
      res.append(name)
  return res


class BaseTranspilerRaiiMixin(
  _BaseTranspilerHost,  # pyright: ignore[reportGeneralTypeIssues]
):
  """Provides RAII tracking, struct metadata collection, and copy analysis."""

  def _is_local_struct_type(self, st: Any) -> bool:
    """Returns True if *st* is a StructType declared in the current module."""
    from sapphire.semantics.types import StructType

    if not isinstance(st, StructType):
      return False
    local_decl = self._struct_decl_map.get(st.name)
    if local_decl is None:
      return False
    if self.semantic_context is not None:
      local_st = self.semantic_context.node_types.get(local_decl)
      if local_st is not None:
        return local_st is st
    return True

  def _type_needs_destructor(
    self, type_obj: Any, _seen: set[int] | None = None
  ) -> str | None:
    """Returns the destructible type name if *type_obj* requires deterministic
    teardown.
    """
    if type_obj is None:
      return None
    from sapphire.semantics.types import (
      ArenaType,
      ArrayType,
      MapType,
      OptionalType,
      RefType,
      SharedRefType,
      StructType,
    )

    if isinstance(type_obj, OptionalType):
      return self._type_needs_destructor(type_obj.base_type, _seen)
    if isinstance(type_obj, ArenaType):
      return "Arena"
    if isinstance(type_obj, RefType):
      return "Ref"
    if isinstance(type_obj, SharedRefType):
      return "SharedRef"
    if isinstance(type_obj, ArrayType):
      # Arrays holding destructible elements require deterministic element
      # teardown on scope exit/overwrite to match native LLVM semantics.
      if self._type_needs_destructor(type_obj.element_type, _seen):
        return "Array"
      return None
    if isinstance(type_obj, MapType):
      if self._type_needs_destructor(type_obj.value_type, _seen):
        return "Map"
      return None
    if isinstance(type_obj, StructType):
      if type_obj.is_prototype:
        return None
      if type_obj.name in self.structs_with_destructor and (
        type_obj.name not in self._struct_decl_map
        or self._is_local_struct_type(type_obj)
      ):
        return type_obj.name
      if type_obj.has_any_destructor():
        return type_obj.name
      seen = set() if _seen is None else set(_seen)
      obj_id = id(type_obj)
      if obj_id in seen:
        return None
      seen.add(obj_id)
      for field in type_obj.fields.values():
        if self._type_needs_destructor(field.field_type, seen):
          return type_obj.name
    return None

  def _expr_destructible_struct(
    self, expr: Any, return_index: int = 0
  ) -> str | None:
    """Determines if *expr* evaluates to a destructible type (RAII struct,
    Arena,
    Ref, SharedRef).
    """
    if expr is None:
      return None
    inferred = self.get_inferred_type(expr)
    if inferred is not None:
      from sapphire.semantics.types import MultiReturnType

      if isinstance(inferred, MultiReturnType):
        if return_index < len(inferred.types):
          inferred = inferred.types[return_index]
        else:
          return None
      return self._type_needs_destructor(inferred)

    if isinstance(expr, StructInitializerNode):
      if expr.struct_name in self.structs_with_destructor:
        return expr.struct_name
    elif isinstance(expr, CallNode):
      if isinstance(expr.callee, IdentifierNode):
        if expr.callee.name in self.structs_with_destructor:
          return expr.callee.name
        if expr.callee.name in self.func_return_types:
          rets = self.func_return_types[expr.callee.name]
          if (
            return_index < len(rets)
            and rets[return_index] in self.structs_with_destructor
          ):
            return rets[return_index]
      elif isinstance(expr.callee, MemberAccessNode):
        m_res = self.get_member_resolution(expr.callee)
        if m_res is not None and (
          m_res.is_shared_ref_share or m_res.is_weak_ref_upgrade
        ):
          return "SharedRef"
        m_name = expr.callee.member
        recv_struct = None
        if isinstance(expr.callee.receiver, IdentifierNode):
          rm = self._mangle_name(expr.callee.receiver.name)
          recv_struct = self.variable_types.get(rm) or self.variable_types.get(
            expr.callee.receiver.name
          )
        rets = (
          self.method_return_types.get((recv_struct, m_name))
          if recv_struct
          else None
        )
        if (
          rets
          and return_index < len(rets)
          and rets[return_index] in self.structs_with_destructor
        ):
          return rets[return_index]
    elif isinstance(expr, CopyNode):
      return self._expr_destructible_struct(
        expr.expr, return_index=return_index
      )
    elif isinstance(expr, (IdentifierNode, MoveNode)):
      m_name = self._mangle_name(expr.name)
      if m_name in self.variable_types:
        st = self.variable_types[m_name]
        if st in self.structs_with_destructor:
          return st
      if expr.name in self.variable_types:
        st = self.variable_types[expr.name]
        if st in self.structs_with_destructor:
          return st
    elif isinstance(expr, TernaryExprNode):
      return self._expr_destructible_struct(
        expr.true_expr, return_index=return_index
      ) or self._expr_destructible_struct(
        expr.false_expr, return_index=return_index
      )
    elif isinstance(expr, MatchExprNode):
      for case in expr.cases:
        if isinstance(case.body, BlockNode):
          for stmt in case.body.statements:
            if isinstance(stmt, YieldNode):
              y_exprs = stmt.expressions
              if return_index < len(y_exprs):
                st = self._expr_destructible_struct(y_exprs[return_index])
                if st:
                  return st
        else:
          st = self._expr_destructible_struct(
            case.body, return_index=return_index
          )
          if st:
            return st
    return None

  def _is_owned_unwrap_expr(self, expr: Any) -> bool:
    """Returns True if an optional unwrap expression owns the unwrapped value.
    """
    if isinstance(expr, MoveNode):
      return True
    if isinstance(expr, (IdentifierNode, MemberAccessNode, IndexExprNode)):
      return False
    # Array.get(...) and Map.get(...) return borrowed views into the container,
    # never owned values to be destroyed at the end of an `if let`/`if var`
    # block.
    if (
      isinstance(expr, CallNode)
      and isinstance(expr.callee, MemberAccessNode)
      and expr.callee.member == "get"
    ):
      m_res = self.get_member_resolution(expr.callee)
      if m_res is not None and (m_res.is_array_method or m_res.is_map_method):
        return False
    return True

  def _register_binding_destructibles(
    self,
    binding_expr: Any,
    let_names: list[str],
    then_block: Any,
    is_unwrap: bool,
  ) -> list[str]:
    """Registers destructible struct bindings on *then_block* if owned."""
    st_name = self._expr_destructible_struct(binding_expr)
    if not st_name:
      return []
    if is_unwrap and not self._is_owned_unwrap_expr(binding_expr):
      return []
    block_list = self._block_destructibles.setdefault(then_block, [])
    for name in let_names:
      self.variable_types[name] = st_name
      block_list.append(name)
    return list(let_names)

  def _is_active_destructible_var(self, m_name: str) -> bool:
    """Returns True if *m_name* is tracked in an active destructor stack frame.
    """
    return any(m_name in frame for frame in self.destructor_stack)

  def _is_destructible_var_param(self, target: IdentifierNode) -> bool:
    """Returns True if *target* is a boxed `var` param holding an RAII type."""
    if target.name not in self._var_param_boxes:
      return False
    return (
      self._type_needs_destructor(self.get_inferred_type(target)) is not None
    )

  def _record_move(self, m_name: str) -> None:
    """Tracks unconditional vs conditional move of *m_name* for RAII drop flags.
    """
    branch_depth = self._branch_depth
    decl_depth = self._var_branch_depth.get(m_name, branch_depth)
    if decl_depth < branch_depth:
      if m_name not in self._pending_null_vars:
        self._pending_null_vars.append(m_name)
    else:
      self.moved_vars.add(m_name)
      # Also emit nulling on unconditional moves of tracked destructible vars
      # so a subsequent conditional reassignment cannot leave an aliased live
      # handle.
      if (
        self._is_active_destructible_var(m_name)
        and m_name not in self._pending_unconditional_null_vars
      ):
        self._pending_unconditional_null_vars.append(m_name)

  def _is_struct_constructor_call(self, node: CallNode) -> bool:
    """Returns True if *node* invokes a struct constructor (which takes
    ownership
    of args).
    """
    c_res = self.get_call_resolution(node)
    if c_res is not None and c_res.is_struct_constructor:
      return True
    if isinstance(node.callee, IdentifierNode):
      name = node.callee.name
      if name in self.known_structs or name in self.struct_parent_names:
        return True
    return False

  def _call_takes_arg_ownership(self, node: CallNode) -> bool:
    """Returns True if *node* stores moved arguments inside its returned object.

    Struct constructors and smart-ref constructors (`Ref`, `SharedRef`) take
    ownership of moved arguments rather than borrowing them, so the caller must
    not run post-call `_sapphire_del` on those moved locals.
    """
    if self._is_struct_constructor_call(node):
      return True
    return isinstance(node.callee, IdentifierNode) and node.callee.name in (
      "Ref",
      "SharedRef",
    )

  def _record_borrowed_call_moves(self, node: CallNode) -> None:
    """Records consumed `move` args when *node* borrows rather than owns."""
    if not self._call_takes_arg_ownership(node):
      self._record_consumed_call_moves(node.arguments)

  def _record_consumed_call_moves(self, args: list[Any]) -> None:
    """Schedules deterministic teardown for destructible vars moved into
    borrowed
    calls.
    """
    pending_del = self._pending_destroy_moved_vars
    for arg in args:
      expr = arg.expr if isinstance(arg, ArgumentNode) else arg
      if isinstance(expr, MoveNode):
        m_name = self._resolve_var_name(expr.name)
        if (
          self._is_active_destructible_var(m_name) and m_name not in pending_del
        ):
          pending_del.append(m_name)

  def _drain_pending_destroy_moved_vars(
    self, exclude: set[str] | None = None
  ) -> None:
    """Emits destructors for destructible vars moved into borrowed calls."""
    if not self._pending_destroy_moved_vars:
      return
    for var_name in list(self._pending_destroy_moved_vars):
      if not exclude or var_name not in exclude:
        self.newline()
        self._emit_destructor_call(var_name)
    self._pending_destroy_moved_vars.clear()

  def _drain_pending_null_vars(
    self,
    null_literal: str,
    exclude: set[str] | None = None,
  ) -> None:
    """Emits post-statement teardown & drop-flag clearing (`v = None` / `v =
    nil`)
    for moved vars.
    """
    self._drain_pending_destroy_moved_vars(exclude=exclude)
    for pending in (
      self._pending_null_vars,
      self._pending_unconditional_null_vars,
    ):
      if not pending:
        continue
      for var_name in list(pending):
        if not exclude or var_name not in exclude:
          self.newline()
          self.emit(f"{var_name} = {null_literal}")
      pending.clear()

  def _visit_in_branch(self, node: ASTNode | None) -> None:
    """Visits *node* inside a conditional branch depth for move drop-flag
    tracking.
    """
    if node is None:
      return
    self._branch_depth += 1
    try:
      self.visit(node)
    finally:
      self._branch_depth -= 1

  def _emit_destructor_call(self, var_name: str) -> None:
    """Emits the teardown statement for a single destructible variable."""
    self.emit(f"_sapphire_del({var_name})")

  def _emit_loop_destructors(self) -> None:
    """Emits destructors for variables in the active loop scopes."""
    if self.loop_destructor_depth:
      loop_depth = self.loop_destructor_depth[-1]
      for frame in reversed(self.destructor_stack[loop_depth:]):
        for var_name in reversed(frame):
          if var_name not in self.moved_vars:
            self.newline()
            self._emit_destructor_call(var_name)

  def _collect_struct_metadata(
    self, program: ProgramNode, track_known_structs: bool = False
  ) -> None:
    """Collects struct methods, traits, return types, and destructors from
    program
    declarations.
    """
    if self.semantic_context is None and program.semantic_context is not None:
      self.semantic_context = program.semantic_context
    self.struct_default_trait_methods: dict[str, list[Any]] = {}
    for decl in program.declarations:
      if (
        isinstance(
          decl, (StructDeclNode, FuncDeclNode, ImplBlockNode, TraitDeclNode)
        )
        and decl.type_params
      ):
        continue
      if track_known_structs and isinstance(decl, StructDeclNode):
        self.known_structs.add(decl.name)
      elif isinstance(decl, ImplBlockNode):
        if decl.struct_name not in self.struct_methods:
          self.struct_methods[decl.struct_name] = []
        self.struct_methods[decl.struct_name].extend(decl.members)
        if decl.trait_name:
          if decl.struct_name not in self.struct_traits:
            self.struct_traits[decl.struct_name] = set()
          self.struct_traits[decl.struct_name].add(decl.trait_name)
        for m in decl.members:
          ret_names = get_return_type_names(m.func_decl)
          if ret_names:
            self.method_return_types[(decl.struct_name, m.func_decl.name)] = (
              ret_names
            )
        default_bindings = self.get_default_trait_members(decl)
        if default_bindings:
          self.struct_default_trait_methods.setdefault(
            decl.struct_name, []
          ).extend(default_bindings)
          for _trait_ref, m_name, _modifier, trait_member in default_bindings:
            ret_names = get_return_type_names(trait_member)
            if ret_names:
              self.method_return_types[(decl.struct_name, m_name)] = ret_names
      elif isinstance(decl, FuncDeclNode):
        ret_names = get_return_type_names(decl)
        if ret_names:
          self.func_return_types[decl.name] = ret_names

    self.proto_structs = set()
    self.struct_destructible_fields = {}
    self.struct_parent_names = {}
    self.structs_with_destructor = {"Arena", "Ref", "SharedRef"}
    self._struct_decl_map: dict[str, StructDeclNode] = {}
    self._local_parent_names: set[str] = set()
    self._multi_parent_bases: set[str] = set()
    self._exported_symbols: set[str] = set()
    self._has_export_stmt: bool = False
    self._known_enums: set[str] = set()
    self._flat_value_structs: set[str] = set()
    self._diamond_destructible_structs: set[str] = set()

    export_block = program.export_block
    if export_block is not None:
      self._has_export_stmt = True
      for spec in export_block.specifiers:
        self._exported_symbols.add(spec.symbol)

    for decl in program.declarations:
      if isinstance(decl, ExportStmtNode):
        self._has_export_stmt = True
        for spec in decl.specifiers:
          self._exported_symbols.add(spec.symbol)
      elif isinstance(decl, EnumDeclNode):
        self._known_enums.add(decl.name)
      elif isinstance(decl, StructDeclNode) and not decl.type_params:
        if decl.is_prototype:
          self.proto_structs.add(decl.name)
        p_names = list(decl.parent_names or [])
        self.struct_parent_names[decl.name] = p_names
        self._struct_decl_map[decl.name] = decl
        for p in p_names:
          self._local_parent_names.add(p)

    def _mark_multi_ancestors(name: str) -> None:
      if name in self._multi_parent_bases:
        return
      self._multi_parent_bases.add(name)
      for gp in self.struct_parent_names.get(name, []):
        _mark_multi_ancestors(gp)

    for decl in program.declarations:
      if isinstance(decl, StructDeclNode) and not decl.type_params:
        p_names = decl.parent_names or []
        if len(p_names) > 1:
          for p in p_names:
            _mark_multi_ancestors(p)

    self.structs_with_custom_copy = set()
    for s_name, members in self.struct_methods.items():
      if s_name in self.proto_structs:
        continue
      for m in members:
        f_decl = m.func_decl
        if f_decl.name == "__del__":
          self.structs_with_destructor.add(s_name)
        elif f_decl.name == "__copy__":
          self.structs_with_custom_copy.add(s_name)

    # Also seed structs_with_destructor with imported destructible structs
    # referenced by local struct fields or parent classes via SemanticContext.
    if self.semantic_context is not None:
      from sapphire.semantics.types import StructType

      for decl in program.declarations:
        if isinstance(decl, StructDeclNode) and not decl.is_prototype:
          st = self.semantic_context.node_types.get(decl)
          if isinstance(st, StructType):
            for p_st in st.parent_types:
              if isinstance(p_st, StructType) and self._type_needs_destructor(
                p_st
              ):
                if p_st.name not in self._struct_decl_map:
                  self.structs_with_destructor.add(p_st.name)
                for p_name in decl.parent_names or []:
                  if (
                    p_name == p_st.name or p_name.endswith(f".{p_st.name}")
                  ) and p_name not in self._struct_decl_map:
                    self.structs_with_destructor.add(p_name)
            for f_node in decl.fields:
              if f_node.is_static:
                continue
              f_obj = st.fields.get(f_node.name)
              if f_obj is not None and self._type_needs_destructor(
                f_obj.field_type
              ):
                t_name = extract_type_name(f_node.field_type)
                if t_name and t_name not in self._struct_decl_map:
                  self.structs_with_destructor.add(t_name)

    changed = True
    while changed:
      changed = False
      for decl in program.declarations:
        if isinstance(decl, StructDeclNode) and not decl.is_prototype:
          st = (
            self.semantic_context.node_types.get(decl)
            if self.semantic_context is not None
            else None
          )
          destructible_fields: list[str] = []
          for f in decl.fields:
            if f.is_static:
              continue
            f_obj = (
              st.fields.get(f.name)
              if st is not None and hasattr(st, "fields")
              else None
            )
            if f_obj is not None:
              is_destr = (
                self._type_needs_destructor(f_obj.field_type) is not None
              )
            else:
              is_destr = (
                extract_type_name(f.field_type) in self.structs_with_destructor
              )
            if is_destr:
              destructible_fields.append(f.name)
          self.struct_destructible_fields[decl.name] = destructible_fields
          has_destr_parent = (
            any(
              self._type_needs_destructor(p_st) is not None
              for p_st in st.parent_types
            )
            if st is not None and hasattr(st, "parent_types")
            else any(
              p in self.structs_with_destructor
              for p in (decl.parent_names or [])
            )
          )
          if decl.name not in self.structs_with_destructor and (
            destructible_fields or has_destr_parent
          ):
            self.structs_with_destructor.add(decl.name)
            changed = True

    def _mark_diamond_ancestors(name: str) -> None:
      if name in self._diamond_destructible_structs:
        return
      if name in self.structs_with_destructor:
        self._diamond_destructible_structs.add(name)
      for gp in self.struct_parent_names.get(name, []):
        _mark_diamond_ancestors(gp)

    for decl in program.declarations:
      if isinstance(decl, StructDeclNode) and not decl.type_params:
        if decl.name not in self.structs_with_destructor:
          continue
        p_names = decl.parent_names or []
        has_ext_parent = any(p not in self._struct_decl_map for p in p_names)
        if (
          len(p_names) > 1
          or decl.name in self._multi_parent_bases
          or has_ext_parent
          or decl.name in self._exported_symbols
        ):
          _mark_diamond_ancestors(decl.name)

    imm_type_names = (
      {"int", "float", "bool", "String", "Arena", "Ref", "SharedRef", "WeakRef"}
      | self._known_enums
      | self.proto_structs
      | self.structs_with_destructor
    )

    def _is_flat_field_type_node(t_node: Any) -> bool:
      if isinstance(t_node, OptionalTypeNode):
        return _is_flat_field_type_node(t_node.base_type)
      if isinstance(t_node, BasicTypeNode):
        return t_node.name in imm_type_names
      return False

    for decl in program.declarations:
      if (
        isinstance(decl, StructDeclNode)
        and not decl.type_params
        and not decl.is_prototype
        and decl.name not in self.structs_with_destructor
        and decl.name not in self.structs_with_custom_copy
      ):
        flat_fields, all_local = self._get_flattened_struct_fields(decl)
        st = (
          self.semantic_context.node_types.get(decl)
          if self.semantic_context is not None
          else None
        )

        def _field_is_flat(f_node: StructFieldNode, _st: Any = st) -> bool:
          if _st is not None and hasattr(_st, "fields"):
            f_obj = _st.fields.get(f_node.name)
            if f_obj is not None:
              return self._is_immutable_value_type(f_obj.field_type)
          return _is_flat_field_type_node(f_node.field_type)

        if all_local and all(_field_is_flat(f) for f in flat_fields):
          self._flat_value_structs.add(decl.name)

  def _is_immutable_value_type(self, typ: Any) -> bool:
    """Returns True if values of semantic type *typ* need no deep copy."""
    from sapphire.semantics.types import (
      ArenaType,
      CoroutineType,
      EnumType,
      FunctionType,
      NoneType,
      OptionalType,
      PrimitiveType,
      RangeType,
      RefType,
      SharedRefType,
      StructType,
      WeakRefType,
    )

    if typ is None:
      return False
    while isinstance(typ, OptionalType):
      typ = typ.base_type
    if isinstance(
      typ,
      (
        PrimitiveType,
        NoneType,
        EnumType,
        FunctionType,
        ArenaType,
        RefType,
        SharedRefType,
        WeakRefType,
        CoroutineType,
        RangeType,
      ),
    ):
      return True
    if isinstance(typ, StructType):
      if typ.is_prototype:
        return True
      if self._type_needs_destructor(typ):
        return True
    return False

  _NON_COPY_EXPR_TYPES = (
    LiteralNode,
    InterpolatedStringNode,
    ArrayLiteralNode,
    MapLiteralNode,
    StructInitializerNode,
    MoveNode,
    CopyNode,
    CloneNode,
    LambdaNode,
    UnaryOpNode,
  )

  def _classify_value_copy(self, expr: Any) -> tuple[str, Any]:
    """Classifies the value-copy strategy for *expr*.

    Returns `(kind, unwrapped_type)` where `kind` is one of:
    `"NONE"`, `"SHALLOW_ARRAY"`, `"SHALLOW_MAP"`, `"FLAT_STRUCT"`, `"DEEP"`.
    """
    from sapphire.semantics.types import (
      ArrayType,
      MapType,
      OptionalType,
      StructType,
    )

    if (
      expr is None
      or self.is_implicit_move(expr)
      or isinstance(expr, self._NON_COPY_EXPR_TYPES)
    ):
      return "NONE", None
    if isinstance(expr, BinaryOpNode) and expr.op != "??":
      return "NONE", None
    if isinstance(expr, CastExprNode):
      cast_t = self.get_inferred_type(expr)
      while isinstance(cast_t, OptionalType):
        cast_t = cast_t.base_type
      if not (isinstance(cast_t, ArrayType) and bool(cast_t.is_fixed_size)):
        return "NONE", None
    if isinstance(expr, CallNode):
      m_res = self.get_member_resolution(expr.callee)
      if not (
        isinstance(expr.callee, MemberAccessNode)
        and expr.callee.member == "get"
        and m_res is not None
        and (m_res.is_array_method or m_res.is_map_method)
      ):
        return "NONE", None
    inferred = self.get_inferred_type(expr)
    if inferred is None:
      return "NONE", None
    is_opt = isinstance(inferred, OptionalType)
    t = inferred
    while isinstance(t, OptionalType):
      t = t.base_type
    if isinstance(t, (ArrayType, MapType, StructType)) and (
      self._type_needs_destructor(t)
    ):
      return "NONE", t
    if isinstance(t, ArrayType):
      if self._is_immutable_value_type(t.element_type):
        return ("DEEP" if is_opt else "SHALLOW_ARRAY"), t
      return "DEEP", t
    if isinstance(t, MapType):
      if self._is_immutable_value_type(t.value_type):
        return ("DEEP" if is_opt else "SHALLOW_MAP"), t
      return "DEEP", t
    if isinstance(t, StructType):
      if isinstance(expr, IdentifierNode) and (
        expr.name in self._struct_decl_map or expr.name in self.known_structs
      ):
        return "NONE", t
      if t.is_prototype:
        return "NONE", t
      if (
        not is_opt
        and t.name in self._flat_value_structs
        and self._is_local_struct_type(t)
      ):
        return "FLAT_STRUCT", t
      return "DEEP", t
    return "NONE", None

  def _get_flattened_struct_fields(
    self, node: StructDeclNode
  ) -> tuple[list[StructFieldNode], bool]:
    """Returns `(fields, all_parents_local)` in StructLayoutPass order.

    Parent fields are collected recursively in declaration order before own
    non-static fields. `all_parents_local` is False if any ancestor struct is
    imported from an external module (absent from `_struct_decl_map`).
    """
    result: list[StructFieldNode] = []
    seen: set[str] = set()
    all_local = True
    visited_structs: set[str] = set()

    def _collect(s_node: StructDeclNode) -> None:
      nonlocal all_local
      if s_node.name in visited_structs:
        return
      visited_structs.add(s_node.name)
      for p_name in s_node.parent_names or []:
        p_decl = self._struct_decl_map.get(p_name)
        if p_decl is None:
          all_local = False
        else:
          _collect(p_decl)
      for f in s_node.fields:
        if f.is_static:
          continue
        if f.name not in seen:
          seen.add(f.name)
          result.append(f)

    _collect(node)
    return result, all_local

