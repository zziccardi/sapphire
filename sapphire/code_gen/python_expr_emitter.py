"""Expression, literal, and initializer code generation mixin for
PythonTranspiler.
"""

from typing import TYPE_CHECKING, Any

from sapphire.code_gen.intrinsics import IntrinsicRegistry
from sapphire.parser.ast import (
  ArrayLiteralNode,
  AssignmentNode,
  ASTNode,
  BasicTypeNode,
  BinaryOpNode,
  BlockNode,
  CallNode,
  CastExprNode,
  CloneNode,
  CopyNode,
  IdentifierNode,
  IndexExprNode,
  InterpolatedStringNode,
  LambdaNode,
  LiteralNode,
  MapLiteralNode,
  MemberAccessNode,
  MoveNode,
  OptionalTypeNode,
  StructInitializerNode,
  TernaryExprNode,
  UnaryOpNode,
)

if TYPE_CHECKING:
  from sapphire.code_gen.python_transpiler import (
    PythonTranspiler as _PythonTranspilerBase,
  )
else:
  _PythonTranspilerBase = object


class PythonExprMixin(_PythonTranspilerBase):
  """Provides expression, call, and literal AST emission for Python."""

  def visit_LiteralNode(self, node: LiteralNode) -> None:
    if node.lit_type == "bool":
      self.emit("True" if node.value else "False")
    elif node.lit_type == "none":
      self.emit("None")
    elif node.lit_type == "string":
      from sapphire.common.string_escapes import (
        decode_sapphire_string,
        encode_python_string,
      )

      self.emit(encode_python_string(decode_sapphire_string(str(node.value))))
    else:
      self.emit(str(node.value))

  def _needs_string_from(self, expr: object) -> bool:
    """Returns True if *expr* needs `_sapphire_string_from` inside f-strings."""
    from sapphire.semantics.types import PrimitiveType

    if isinstance(expr, LiteralNode) and expr.lit_type in (
      "string",
      "int",
      "float",
    ):
      return False
    if isinstance(expr, InterpolatedStringNode):
      return False
    t = self.get_inferred_type(expr)
    return not (
      isinstance(t, PrimitiveType) and t.name in ("String", "int", "float")
    )

  def _is_non_opt_string_expr(self, expr: object) -> bool:
    """Returns True if *expr* is statically a non-optional String."""
    from sapphire.semantics.types import PrimitiveType

    if isinstance(expr, InterpolatedStringNode):
      return True
    if isinstance(expr, LiteralNode) and expr.lit_type == "string":
      return True
    t = self.get_inferred_type(expr)
    return isinstance(t, PrimitiveType) and t.name == "String"

  def visit_InterpolatedStringNode(self, node: InterpolatedStringNode) -> None:
    if not node.parts:
      self.emit('""')
      return

    if len(node.parts) == 1:
      part = node.parts[0]
      if isinstance(part, LiteralNode) and part.lit_type == "string":
        escaped_val = (
          part.value.replace("\\", "\\\\")
          .replace('"', '\\"')
          .replace("\r", "\\r")
          .replace("\n", "\\n")
        )
        self.emit(f'"{escaped_val}"')
      elif self._is_non_opt_string_expr(part):
        self.visit(part)
      elif not self._needs_string_from(part):
        self.emit("_sp_builtins.str(")
        self.visit(part)
        self.emit(")")
      else:
        self.emit("_sapphire_string_from(")
        self.visit(part)
        self.emit(")")
      return

    # Emit native Python 3.12+ f-string (PEP 701 supports nested quotes).
    f_chunks: list[str] = []
    can_use_fstring = True
    for part in node.parts:
      if isinstance(part, LiteralNode) and part.lit_type == "string":
        escaped_val = (
          part.value.replace("\\", "\\\\")
          .replace('"', '\\"')
          .replace("{", "{{")
          .replace("}", "}}")
          .replace("\r", "\\r")
          .replace("\n", "\\n")
        )
        f_chunks.append(escaped_val)
      else:
        expr_code = self.capture_expr(part)
        if "\n" in expr_code or "\r" in expr_code:
          can_use_fstring = False
          break
        if self._needs_string_from(part):
          f_chunks.append(f"{{_sapphire_string_from({expr_code})}}")
        else:
          f_chunks.append(f"{{{expr_code}}}")

    if can_use_fstring:
      self.emit(f'f"{"".join(f_chunks)}"')
      return

    self.emit('"".join([')
    for idx, part in enumerate(node.parts):
      if idx > 0:
        self.emit(", ")
      if isinstance(part, LiteralNode) and part.lit_type == "string":
        escaped_val = (
          part.value.replace("\\", "\\\\")
          .replace('"', '\\"')
          .replace("\r", "\\r")
          .replace("\n", "\\n")
        )
        self.emit(f'"{escaped_val}"')
      elif self._is_non_opt_string_expr(part):
        self.visit(part)
      elif not self._needs_string_from(part):
        self.emit("_sp_builtins.str(")
        self.visit(part)
        self.emit(")")
      else:
        self.emit("_sapphire_string_from(")
        self.visit(part)
        self.emit(")")
    self.emit("])")

  def visit_IdentifierNode(self, node: IdentifierNode) -> None:
    py_name = self._resolve_var_name(node.name)
    if self.is_implicit_move(node) and self._is_active_destructible_var(
      py_name
    ):
      self._record_move(py_name)
    self.emit(py_name)

  def visit_BinaryOpNode(self, node: BinaryOpNode) -> None:
    if id(node) in self._lifted_short_circuits:
      self.emit(self._lifted_short_circuits[id(node)])
      return

    if node.op in ("/", "%"):
      from sapphire.semantics.types import PrimitiveType

      lt = self.get_inferred_type(node.left)
      rt = self.get_inferred_type(node.right)
      it = self.get_inferred_type(node)
      is_int_op = (
        isinstance(lt, PrimitiveType)
        and lt.name == "int"
        and isinstance(rt, PrimitiveType)
        and rt.name == "int"
      ) or (isinstance(it, PrimitiveType) and it.name == "int")
      is_float_op = (
        (isinstance(lt, PrimitiveType) and lt.name == "float")
        or (isinstance(rt, PrimitiveType) and rt.name == "float")
        or (isinstance(it, PrimitiveType) and it.name == "float")
      )
      helper = None
      if node.op == "/":
        if is_int_op:
          helper = "_sapphire_div"
        elif is_float_op:
          helper = "_sapphire_fdiv"
      elif is_int_op:
        helper = "_sapphire_mod"
      elif is_float_op:
        helper = "_sapphire_fmod"
      if helper is not None:
        self.emit(f"{helper}(")
        self.visit(node.left)
        self.emit(", ")
        self.visit(node.right)
        self.emit(")")
        return

    if node.op == "??":
      from sapphire.code_gen.base_transpiler import optional_depth

      unbox = (
        ".v" if optional_depth(self.get_inferred_type(node.left)) >= 2 else ""
      )
      res_t = self.get_inferred_type(node)
      if isinstance(node.left, IdentifierNode):
        lhs_name = self._resolve_var_name(node.left.name)
        self.emit(f"({lhs_name}{unbox} if {lhs_name} is not None else ")
        self._emit_nested_opt_wrapped_py(node.right, res_t)
        self.emit(")")
      else:
        v_tmp = self._next_temp_name("_v")
        self.emit(f"({v_tmp}{unbox} if ({v_tmp} := ")
        self.visit(node.left)
        self.emit(") is not None else ")
        self._emit_nested_opt_wrapped_py(node.right, res_t)
        self.emit(")")
      return

    if node.op in ("==", "!=") and self._try_emit_equality_op(node):
      return

    op_map = {"&&": "and", "||": "or"}
    op = op_map.get(node.op, node.op)
    self.emit("(")
    self.visit(node.left)
    self.emit(f" {op} ")
    self.visit(node.right)
    self.emit(")")

  def _try_emit_equality_op(self, node: BinaryOpNode) -> bool:
    """Emits `_sapphire_eq` for containers, structs, traits, and optionals."""
    from sapphire.semantics.types import (
      ArrayType,
      GenericTypeParameter,
      MapType,
      OptionalType,
      StructType,
      TraitType,
    )

    lt = self.get_inferred_type(node.left)
    rt = self.get_inferred_type(node.right)
    l_wraps = self._nested_opt_wraps(node.left, rt)
    r_wraps = self._nested_opt_wraps(node.right, lt)
    is_none_lit = (
      isinstance(node.left, LiteralNode) and node.left.lit_type == "none"
    ) or (isinstance(node.right, LiteralNode) and node.right.lit_type == "none")
    u_lt = lt
    while isinstance(u_lt, OptionalType):
      u_lt = u_lt.base_type
    u_rt = rt
    while isinstance(u_rt, OptionalType):
      u_rt = u_rt.base_type
    eq_types = (
      ArrayType,
      MapType,
      StructType,
      TraitType,
      GenericTypeParameter,
    )
    if not (
      l_wraps > 0
      or r_wraps > 0
      or (
        not is_none_lit
        and (isinstance(u_lt, eq_types) or isinstance(u_rt, eq_types))
      )
    ):
      return False
    self.emit("(not _sapphire_eq(" if node.op == "!=" else "_sapphire_eq(")
    if l_wraps > 0:
      self.emit("_SapphireSome(" * l_wraps)
    self.visit(node.left)
    if l_wraps > 0:
      self.emit(")" * l_wraps)
    self.emit(", ")
    if r_wraps > 0:
      self.emit("_SapphireSome(" * r_wraps)
    self.visit(node.right)
    if r_wraps > 0:
      self.emit(")" * r_wraps)
    self.emit("))" if node.op == "!=" else ")")
    return True

  def _format_const_field_default(self, d_expr: Any, field_type: Any) -> str:
    """Formats a struct/proto field default with nested optional wraps."""
    wraps = (
      self._nested_opt_wraps(d_expr, None, field_type)
      if field_type is not None
      else 0
    )
    expr_s = self.capture_expr(d_expr)
    return f"{'_SapphireSome(' * wraps}{expr_s}{')' * wraps}"

  def _field_sig_default(self, m_f: str, f: Any) -> tuple[str, Any | None]:
    """Formats an `__init__` parameter default and returns any deferred expr."""
    from sapphire.code_gen.base_transpiler import (
      get_default_value_for_type_node,
    )

    d_expr = f.default_expr or get_default_value_for_type_node(f.field_type)
    if d_expr is None:
      return f"{m_f}=None", None
    if self._is_const_default_expr(d_expr):
      val_s = self._format_const_field_default(d_expr, f.field_type)
      return f"{m_f}={val_s}", None
    return f"{m_f}=_SP_UNSET", (d_expr, f.field_type)

  def visit_TernaryExprNode(self, node: TernaryExprNode) -> None:
    if id(node) in self._lifted_short_circuits:
      self.emit(self._lifted_short_circuits[id(node)])
      return
    res_t = self.get_inferred_type(node)
    self.emit("(")
    self._emit_nested_opt_wrapped_py(node.true_expr, res_t)
    self.emit(" if ")
    self.visit(node.condition)
    self.emit(" else ")
    self._emit_nested_opt_wrapped_py(node.false_expr, res_t)
    self.emit(")")

  def visit_UnaryOpNode(self, node: UnaryOpNode) -> None:
    op_map = {"!": "not "}
    op = op_map.get(node.op, node.op)
    self.emit(f"({op}")
    self.visit(node.expr)
    self.emit(")")

  def visit_CastExprNode(self, node: CastExprNode) -> None:
    from sapphire.semantics.types import OptionalType, PrimitiveType

    if isinstance(node.expr, LiteralNode) and node.expr.lit_type == "none":
      self.emit("None")
      return

    target_opt_depth = 0
    inner_type: Any = node.target_type
    while isinstance(inner_type, OptionalTypeNode):
      target_opt_depth += 1
      inner_type = inner_type.base_type
    target = (
      inner_type.name
      if isinstance(inner_type, BasicTypeNode)
      else str(inner_type)
    )

    src_t = self.get_inferred_type(node.expr)
    src_opt_depth = 0
    src_base = src_t
    while isinstance(src_base, OptionalType):
      src_opt_depth += 1
      src_base = src_base.base_type

    dst_t = self.get_inferred_type(node)
    wraps = self._nested_opt_wraps(node.expr, dst_t, node.target_type)

    same_prim = isinstance(src_base, PrimitiveType) and src_base.name == target
    conv_map = {
      "float": "_sp_builtins.float",
      "int": "_sapphire_cast_int",
      "bool": "_sp_builtins.bool",
      "String": "_sapphire_string_from",
    }
    conv = None if same_prim else conv_map.get(target)

    if wraps > 0:
      self.emit("_SapphireSome(" * wraps)
    if conv:
      if target_opt_depth >= 1 and (src_opt_depth >= 1 or src_t is None):
        if isinstance(node.expr, IdentifierNode):
          var_name = self._resolve_var_name(node.expr.name)
          self.emit(
            f"({conv}({var_name}) if {var_name} is not None else None)"
          )
        else:
          c_tmp = self._next_temp_name("_c")
          self.emit(f"({conv}({c_tmp}) if ({c_tmp} := ")
          self.visit(node.expr)
          self.emit(") is not None else None)")
      else:
        self.emit(f"{conv}(")
        self.visit(node.expr)
        self.emit(")")
    else:
      self.visit(node.expr)
    if wraps > 0:
      self.emit(")" * wraps)

  def _get_call_param_signature(
    self, node: CallNode
  ) -> tuple[list[Any], list[str]]:
    """Returns `(param_types, param_names)` for a `CallNode` (excluding `self`
    on method calls).
    """
    from sapphire.semantics.types import FunctionType

    callee_t = self.get_inferred_type(node.callee)
    param_types: list[Any] = []
    param_names: list[str] = []
    if isinstance(callee_t, FunctionType):
      param_types = list(callee_t.param_types)
      param_names = list(callee_t.param_names or [])
      if (
        callee_t.has_self
        and isinstance(node.callee, MemberAccessNode)
        and not self._is_struct_constructor_call(node)
      ):
        param_types = param_types[1:]
        param_names = param_names[1:] if param_names else []
    return param_types, param_names

  def visit_CallNode(self, node: CallNode) -> None:
    if id(node) in self._lifted_short_circuits:
      self.emit(self._lifted_short_circuits[id(node)])
      return

    if IntrinsicRegistry.try_emit("python", self, node):
      return

    param_types, param_names = self._get_call_param_signature(node)

    if isinstance(node.callee, MemberAccessNode) and node.callee.is_optional:
      self._record_consumed_call_moves(node.arguments)
      m_res = self.get_member_resolution(node.callee)
      member_name = (
        m_res.target_name
        if m_res is not None and m_res.target_name
        else self._mangle_name(node.callee.member)
      )
      if isinstance(node.callee.receiver, IdentifierNode):
        r_name = self._resolve_var_name(node.callee.receiver.name)
        self.emit(f"({r_name}.{member_name}(")
        for idx, arg in enumerate(node.arguments):
          if idx > 0:
            self.emit(", ")
          if arg.name:
            self.emit(f"{self._mangle_name(arg.name)}=")
          p_idx = idx
          if arg.name and param_names and arg.name in param_names:
            p_idx = param_names.index(arg.name)
          p_t = param_types[p_idx] if p_idx < len(param_types) else None
          self._emit_nested_opt_wrapped_py(arg.expr, p_t)
        self.emit(f") if {r_name} is not None else None)")
      else:
        r_tmp = self._next_temp_name("_r")
        self.emit(f"({r_tmp}.{member_name}(")
        for idx, arg in enumerate(node.arguments):
          if idx > 0:
            self.emit(", ")
          if arg.name:
            self.emit(f"{self._mangle_name(arg.name)}=")
          p_idx = idx
          if arg.name and param_names and arg.name in param_names:
            p_idx = param_names.index(arg.name)
          p_t = param_types[p_idx] if p_idx < len(param_types) else None
          self._emit_nested_opt_wrapped_py(arg.expr, p_t)
        self.emit(f") if ({r_tmp} := ")
        self.visit(node.callee.receiver)
        self.emit(") is not None else None)")
      return

    if not self._call_takes_arg_ownership(node):
      self._record_consumed_call_moves(node.arguments)

    self.visit(node.callee)
    self.emit("(")
    for idx, arg in enumerate(node.arguments):
      if idx > 0:
        self.emit(", ")
      if arg.name:
        self.emit(f"{self._mangle_name(arg.name)}=")
      p_idx = idx
      if arg.name and param_names and arg.name in param_names:
        p_idx = param_names.index(arg.name)
      p_t = param_types[p_idx] if p_idx < len(param_types) else None
      self._emit_nested_opt_wrapped_py(arg.expr, p_t)
    self.emit(")")

  def visit_MemberAccessNode(self, node: MemberAccessNode) -> None:
    m_res = self.get_member_resolution(node)
    member_name = (
      m_res.target_name
      if m_res is not None and m_res.target_name
      else self._mangle_name(node.member)
    )
    if node.is_optional:
      if isinstance(node.receiver, IdentifierNode):
        r_name = self._resolve_var_name(node.receiver.name)
        self.emit(f"({r_name}.{member_name} if {r_name} is not None else None)")
      else:
        r_tmp = self._next_temp_name("_r")
        self.emit(f"({r_tmp}.{member_name} if ({r_tmp} := ")
        self.visit(node.receiver)
        self.emit(") is not None else None)")
    else:
      self.visit(node.receiver)
      self.emit(f".{member_name}")

  def visit_CloneNode(self, node: CloneNode) -> None:
    if id(node) in self._lifted_short_circuits:
      self.emit(self._lifted_short_circuits[id(node)])
      return
    self.emit("_clone_helper(")
    self.visit(node.expr)

    if node.initializer_block:
      if id(node) in self._lifted_clones:
        self.emit(f", {self._lifted_clones[id(node)]}")
      else:
        self.emit(", lambda self: [")
        assignments = [
          (stmt.target.member, stmt.expr)
          for stmt in node.initializer_block
          if isinstance(stmt, AssignmentNode)
          and isinstance(stmt.target, MemberAccessNode)
          and isinstance(stmt.target.receiver, IdentifierNode)
          and stmt.target.receiver.name == "self"
        ]

        for idx, (member, expr) in enumerate(assignments):
          if idx > 0:
            self.emit(", ")
          self.emit(
            f"_sp_builtins.setattr(self, '{self._mangle_name(member)}', "
          )
          self.visit(expr)
          self.emit(")")
        self.emit("]")
    else:
      if node.arena_expr:
        self.emit(", None")

    if node.arena_expr:
      self.emit(", arena=")
      self.visit(node.arena_expr)

    self.emit(")")

  def visit_MoveNode(self, node: MoveNode) -> None:
    py_name = self._resolve_var_name(node.name)
    self._record_move(py_name)
    self.emit(py_name)

  def visit_CopyNode(self, node: CopyNode) -> None:
    from sapphire.semantics.types import OptionalType, RefType, StructType

    inferred = self.get_inferred_type(node.expr)
    is_opt = isinstance(inferred, OptionalType)
    unwrapped = inferred.base_type if is_opt else inferred
    if (
      not is_opt
      and isinstance(unwrapped, StructType)
      and (
        unwrapped.has_custom_copy
        or (
          unwrapped.name in self.structs_with_custom_copy
          and self._is_local_struct_type(unwrapped)
        )
      )
    ):
      if self._is_plain_local_var(node.expr):
        self.visit(node.expr)
        self.emit(".__copy__()")
      else:
        self.emit("_sapphire_unwrap_read(")
        self.visit(node.expr)
        self.emit(").__copy__()")
      return
    if not is_opt and isinstance(unwrapped, RefType):
      self.emit("_sapphire_copy(")
      self.visit(node.expr)
      self.emit(", _copy_refs=True)")
      return
    kind, _kind_t = self._classify_value_copy(node.expr)
    if kind in ("SHALLOW_ARRAY", "SHALLOW_MAP"):
      if self._is_plain_local_var(node.expr):
        self.visit(node.expr)
        self.emit(".copy()")
      else:
        self.emit("_sapphire_unwrap_read(")
        self.visit(node.expr)
        self.emit(").copy()")
    elif (
      not is_opt
      and isinstance(unwrapped, StructType)
      and unwrapped.name in self._copyable_structs
      and self._is_local_struct_type(unwrapped)
    ):
      cls_name = self._mangle_dotted(unwrapped.name)
      self.emit(f"{cls_name}._sp_copy(")
      self.visit(node.expr)
      self.emit(")")
    elif inferred is not None and self._is_immutable_value_type(inferred):
      self.visit(node.expr)
    else:
      self.emit("_sapphire_copy(")
      self.visit(node.expr)
      self.emit(", _copy_refs=True)")

  def visit_LambdaNode(self, node: LambdaNode) -> None:
    if id(node) in self._lifted_lambdas:
      self.emit(self._lifted_lambdas[id(node)])
      return
    if isinstance(node.body, BlockNode) or self._contains_liftable_expr(
      node.body
    ):
      fn_name = self._emit_lifted_lambda(node)
      self._lifted_lambdas[id(node)] = fn_name
      self.emit(fn_name)
      return

    params = [self._mangle_name(p.name) for p in node.parameters]
    param_raw_names = {p.name for p in node.parameters}
    caps = self._find_captured_loop_vars(node.body, param_raw_names)
    sref_caps = self._find_captured_shared_refs(node)
    sref_cap_set = set(sref_caps)
    bound_params = list(caps)
    for sc in sref_caps:
      if sc not in bound_params:
        bound_params.append(sc)
    ret_types = self._resolve_func_return_types(node)
    ret_t = ret_types[0] if ret_types else None

    from sapphire.code_gen.base_transpiler import is_coroutine_func
    from sapphire.semantics.types import CoroutineType, FunctionType

    lam_t = self.get_inferred_type(node)
    is_coro = is_coroutine_func(node) or (
      isinstance(lam_t, FunctionType)
      and isinstance(lam_t.return_type, CoroutineType)
    )
    # Hoist capture-free lambdas inside function/method bodies to module scope
    # so CPython performs a LOAD_GLOBAL instead of allocating a fresh function
    # object (MAKE_FUNCTION) on every call/iteration.
    if not bound_params and self._can_hoist_lambda(node, is_coro=is_coro):
      hoist_idx = len(self._hoisted_lambdas) + 1
      hoist_sym = f"_sp_fn_{hoist_idx}"
      prev_indent = self.indent_level
      self.indent_level = 0
      try:
        with self.scoped_buffer() as buf:
          self.emit(f"def {hoist_sym}({', '.join(params)}):")
          self.indent()
          self.newline()
          with self.bind_var_param_boxes(
            node.parameters, "[0]", inherit_outer=False
          ):
            self.emit("return ")
            self._emit_nested_opt_wrapped_py(
              node.body, ret_t, copy_fixed_array=True
            )
          self.dedent()
      finally:
        self.indent_level = prev_indent
      self._hoisted_lambdas.append((hoist_sym, buf.get_output()))
      self.emit(hoist_sym)
      return

    with self.bind_var_param_boxes(
      node.parameters, "[0]", inherit_outer=True
    ):
      if bound_params:
        cap_param_str = ", ".join(bound_params)
        cap_arg_str = ", ".join(
          f"_sapphire_retain_shared_ref({c})" if c in sref_cap_set else c
          for c in bound_params
        )
        self.emit(f"((lambda {cap_param_str}: (lambda {', '.join(params)}: ")
        self._emit_nested_opt_wrapped_py(
          node.body, ret_t, copy_fixed_array=True
        )
        self.emit(f"))({cap_arg_str}))")
      else:
        self.emit(f"(lambda {', '.join(params)}: ")
        self._emit_nested_opt_wrapped_py(
          node.body, ret_t, copy_fixed_array=True
        )
        self.emit(")")

  def _is_fixed_array_expr(self, expr: Any) -> bool:
    """Returns True if *expr*'s inferred type is a fixed-size array `[T; N]`
    (possibly wrapped in OptionalType).
    """
    from sapphire.semantics.types import ArrayType, OptionalType

    t = self.get_inferred_type(expr)
    while isinstance(t, OptionalType):
      t = t.base_type
    return isinstance(t, ArrayType) and bool(t.is_fixed_size)

  def _emit_nested_opt_wrapped_py(
    self,
    expr: ASTNode,
    target_type: Any,
    type_node: Any = None,
    *,
    copy_fixed_array: bool = False,
  ) -> None:
    wraps = self._nested_opt_wraps(expr, target_type, type_node)
    if wraps > 0:
      self.emit("_SapphireSome(" * wraps)
    if copy_fixed_array and self._is_fixed_array_expr(expr):
      self._emit_value_expr(expr)
    else:
      self.visit(expr)
    if wraps > 0:
      self.emit(")" * wraps)

  def visit_ArrayLiteralNode(self, node: ArrayLiteralNode) -> None:
    from sapphire.semantics.types import ArrayType

    arr_t = self.get_inferred_type(node)
    elem_t = arr_t.element_type if isinstance(arr_t, ArrayType) else None
    self.emit("[")
    for idx, elem in enumerate(node.elements):
      if idx > 0:
        self.emit(", ")
      self._emit_nested_opt_wrapped_py(elem, elem_t, copy_fixed_array=True)
    self.emit("]")

  def visit_MapLiteralNode(self, node: MapLiteralNode) -> None:
    from sapphire.semantics.types import MapType

    map_t = self.get_inferred_type(node)
    key_t = map_t.key_type if isinstance(map_t, MapType) else None
    val_t = map_t.value_type if isinstance(map_t, MapType) else None
    self.emit("{")
    for idx, entry in enumerate(node.entries):
      if idx > 0:
        self.emit(", ")
      self._emit_nested_opt_wrapped_py(entry.key, key_t)
      self.emit(": ")
      self._emit_nested_opt_wrapped_py(
        entry.value, val_t, copy_fixed_array=True
      )
    self.emit("}")

  def visit_IndexExprNode(self, node: IndexExprNode) -> None:
    from sapphire.semantics.types import (
      ArrayType,
      OptionalType,
      RefType,
      SharedRefType,
    )

    self.visit(node.array)
    self.emit("[")
    arr_t = self.get_inferred_type(node.array)
    while isinstance(arr_t, (OptionalType, RefType, SharedRefType)):
      arr_t = (
        arr_t.base_type if isinstance(arr_t, OptionalType) else arr_t.inner_type
      )
    is_non_neg_lit = (
      isinstance(node.index, LiteralNode)
      and node.index.lit_type == "int"
      and int(node.index.value) >= 0
    )
    if isinstance(arr_t, ArrayType) and not is_non_neg_lit:
      self.emit("_sapphire_array_idx(")
      self.visit(node.index)
      self.emit(")")
    else:
      self.visit(node.index)
    self.emit("]")

  def visit_StructInitializerNode(self, node: StructInitializerNode) -> None:
    from sapphire.semantics.types import StructType

    st_t = self.get_inferred_type(node)
    st_fields = st_t.fields if isinstance(st_t, StructType) else {}
    if node.arena_expr:
      self.visit(node.arena_expr)
      self.emit(".register(")
    self.emit(f"{self._mangle_dotted(node.struct_name)}(")
    plan = self.get_struct_init_plan(node)
    resolved_exprs = plan.resolved_field_exprs if plan is not None else None
    field_names_by_idx = list(st_fields.keys())
    use_positional = False
    last_provided = -1
    if (
      resolved_exprs is not None
      and plan is not None
      and not plan.requires_eval_order_temps
    ):
      for idx, expr in enumerate(resolved_exprs):
        if expr is not None:
          last_provided = idx
      use_positional = all(
        resolved_exprs[i] is not None for i in range(last_provided + 1)
      )
    if use_positional and resolved_exprs is not None:
      for idx in range(last_provided + 1):
        if idx > 0:
          self.emit(", ")
        expr = resolved_exprs[idx]
        if expr is not None:
          f_t = (
            st_fields[field_names_by_idx[idx]].field_type
            if idx < len(field_names_by_idx)
            else None
          )
          self._emit_nested_opt_wrapped_py(expr, f_t, copy_fixed_array=True)
    else:
      for idx, arg in enumerate(node.fields):
        if idx > 0:
          self.emit(", ")
        if arg.name:
          self.emit(f"{self._mangle_name(arg.name)}=")
        f_obj = st_fields.get(arg.name) if arg.name else None
        f_t = f_obj.field_type if f_obj is not None else None
        self._emit_nested_opt_wrapped_py(arg.expr, f_t, copy_fixed_array=True)
    self.emit(")")
    if node.arena_expr:
      self.emit(")")
