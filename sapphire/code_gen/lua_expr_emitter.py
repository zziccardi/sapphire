"""Expression, literal, and initializer code generation mixin for LuaTranspiler.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sapphire.code_gen.lua_call_emitter import LuaCallMixin
from sapphire.code_gen.lua_lowering_helpers import (
  classify_smart_ref_unwrap,
  find_ro_proto_leaf_chain,
  smart_ref_unwrap_prefix,
)
from sapphire.parser.ast import (
  ArrayLiteralNode,
  ASTNode,
  BasicTypeNode,
  BinaryOpNode,
  BlockNode,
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
from sapphire.semantics.symbol_table import ArrayType, MapType


def _unwrap_ref_opt_type(t: Any) -> Any:
  """Unwraps OptionalType / RefType / SharedRefType wrappers to their inner
  type.
  """
  from sapphire.semantics.types import OptionalType, RefType, SharedRefType

  while isinstance(t, (OptionalType, RefType, SharedRefType)):
    t = t.base_type if isinstance(t, OptionalType) else t.inner_type
  return t


def _unwrap_opt_type(t: Any) -> Any:
  """Unwraps only `OptionalType` wrappers, preserving smart-ref handles."""
  from sapphire.semantics.types import OptionalType

  while isinstance(t, OptionalType):
    t = t.base_type
  return t


if TYPE_CHECKING:
  from sapphire.code_gen.lua_transpiler import (
    LuaTranspiler as _LuaTranspilerBase,
  )
else:
  _LuaTranspilerBase = object




class LuaExprMixin(LuaCallMixin):
  """Provides expression, call, and literal AST emission for Lua 5.1."""

  def _is_fixed_array_type(self, t: Any) -> bool:
    """Returns True if *t* (unwrapping optionals) is a fixed-size `[T; N]`."""
    from sapphire.semantics.types import OptionalType

    while isinstance(t, OptionalType):
      t = t.base_type
    return isinstance(t, ArrayType) and bool(t.is_fixed_size)

  def _emit_fixed_array_value(self, expr: ASTNode) -> None:
    """Emits *expr*, value-copying if it is a fixed-size array (`[T; N]`)."""
    if self._is_fixed_array_type(self.get_inferred_type(expr)):
      self._emit_value_expr(expr)
    else:
      self.visit(expr)

  def _emit_nested_opt_wrapped_lua(
    self,
    expr: ASTNode,
    target_type: Any,
    type_node: Any = None,
    *,
    value_copy: bool = False,
    copy_fixed_array: bool = False,
  ) -> None:
    """Emits *expr* wrapped in `_SP_RT._some(...)` layers when targeting `T??`.
    """
    wraps = self._nested_opt_wraps(expr, target_type, type_node)
    if wraps > 0:
      self.emit("_SP_RT._some(" * wraps)
    if value_copy:
      self._emit_value_expr(expr)
    elif copy_fixed_array:
      self._emit_fixed_array_value(expr)
    else:
      self.visit(expr)
    if wraps > 0:
      self.emit(")" * wraps)

  def _emit_opt_wrapped(
    self,
    expr: ASTNode,
    is_optional_slot: bool = False,
    *,
    copy_fixed_array: bool = False,
  ) -> None:
    """Emits *expr*, preserving explicit/runtime `none` via `_SP_NONE` when
    needed.
    """
    from sapphire.semantics.types import OptionalType

    if isinstance(expr, LiteralNode) and expr.lit_type == "none":
      self.emit("_SP_RT._SP_NONE")
      return
    inferred = self.get_inferred_type(expr)
    if is_optional_slot or isinstance(inferred, OptionalType):
      self.emit("_SP_RT._wrap_opt(")
      if copy_fixed_array:
        self._emit_fixed_array_value(expr)
      else:
        self.visit(expr)
      self.emit(")")
      return
    if copy_fixed_array:
      self._emit_fixed_array_value(expr)
    else:
      self.visit(expr)

  def _is_runtime_method_call(self, member_node: MemberAccessNode) -> bool:
    """Returns True if *member_node* invokes a Lua runtime method needing `:`.
    """
    m_res = self.get_member_resolution(member_node)
    if m_res is not None and (
      m_res.is_shared_ref_share
      or m_res.is_shared_ref_downgrade
      or m_res.is_weak_ref_upgrade
      or m_res.is_coroutine_method
    ):
      return True
    from sapphire.semantics.types import (
      ArenaType,
      CoroutineType,
      OptionalType,
      RefType,
      SharedRefType,
      WeakRefType,
    )

    recv_t = self.get_inferred_type(member_node.receiver)
    if isinstance(recv_t, OptionalType):
      recv_t = recv_t.base_type
    if isinstance(recv_t, CoroutineType) and member_node.member in (
      "step",
      "is_done",
      "reset",
    ):
      return True
    if isinstance(recv_t, ArenaType) and member_node.member in (
      "destroy",
      "register",
    ):
      return True
    if isinstance(recv_t, SharedRefType) and member_node.member in (
      "share",
      "downgrade",
    ):
      return True
    if isinstance(recv_t, WeakRefType) and member_node.member == "upgrade":
      return True
    return bool(isinstance(recv_t, RefType) and member_node.member == "get")

  def visit_LiteralNode(self, node: LiteralNode) -> None:
    if node.lit_type == "bool":
      self.emit("true" if node.value else "false")
    elif node.lit_type == "none":
      self.emit("nil")
    elif node.lit_type == "string":
      from sapphire.common.string_escapes import (
        decode_sapphire_string,
        encode_lua_string,
      )

      self.emit(encode_lua_string(decode_sapphire_string(str(node.value))))
    else:
      self.emit(str(node.value))

  def _is_non_opt_string_expr(self, expr: ASTNode) -> bool:
    """Returns True if *expr* is statically a non-optional String."""
    from sapphire.semantics.types import PrimitiveType

    if isinstance(expr, InterpolatedStringNode):
      return True
    if isinstance(expr, LiteralNode) and expr.lit_type == "string":
      return True
    t = self.get_inferred_type(expr)
    return isinstance(t, PrimitiveType) and t.name == "String"

  def _collection_format_spec(self, t: Any) -> str | None:
    """Returns a compact recursive format spec ('a'/'m') for collections."""
    unwrapped = _unwrap_ref_opt_type(t)
    if isinstance(unwrapped, ArrayType):
      inner = self._collection_format_spec(unwrapped.element_type)
      return "a" + (inner or "")
    if isinstance(unwrapped, MapType):
      inner = self._collection_format_spec(unwrapped.value_type)
      return "m" + (inner or "")
    return None

  def _emit_fstring_part(self, part: ASTNode) -> None:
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
    else:
      spec = self._collection_format_spec(self.get_inferred_type(part))
      if spec is not None:
        self.emit("_SP_RT._sapphire_format_collection(")
        self.visit(part)
        self.emit(f', "{spec}")')
      else:
        self.emit("_SP_RT._tostring(")
        self.visit(part)
        self.emit(")")

  def visit_InterpolatedStringNode(self, node: InterpolatedStringNode) -> None:
    if not node.parts:
      self.emit('""')
      return

    if len(node.parts) == 1:
      self._emit_fstring_part(node.parts[0])
      return

    self.emit("(")
    for idx, part in enumerate(node.parts):
      if idx > 0:
        self.emit(" .. ")
      self._emit_fstring_part(part)
    self.emit(")")

  def visit_IdentifierNode(self, node: IdentifierNode) -> None:
    if node.name == "Arena":
      self.emit("Arena.init")
    else:
      name = self._identifier_map.get(node.name, self._mangle_name(node.name))
      if self.is_implicit_move(node) and self._is_active_destructible_var(name):
        self._record_move(name)
      self.emit(name)

  def visit_BinaryOpNode(self, node: BinaryOpNode) -> None:
    if id(node) in self._lifted_short_circuits:
      self.emit(self._lifted_short_circuits[id(node)])
      return

    if node.op == "??":
      from sapphire.code_gen.base_transpiler import optional_depth

      unbox = (
        ".v" if optional_depth(self.get_inferred_type(node.left)) >= 2 else ""
      )
      v_tmp = self._next_temp_name("_v")
      self.emit(f"((function() local {v_tmp} = ")
      self._emit_fixed_array_value(node.left)
      self.emit(f"; if {v_tmp} ~= nil then return {v_tmp}{unbox} else return ")
      self._emit_nested_opt_wrapped_lua(
        node.right, self.get_inferred_type(node), copy_fixed_array=True
      )
      self.emit(" end end)())")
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
          helper = "_SP_RT._sapphire_div"
      elif is_int_op:
        helper = "_SP_RT._sapphire_mod"
      elif is_float_op:
        helper = "_SP_RT._sapphire_fmod"
      if helper is not None:
        self.emit(f"{helper}(")
        self.visit(node.left)
        self.emit(", ")
        self.visit(node.right)
        self.emit(")")
        return

    if node.op in ("==", "!=") and self._try_emit_equality_op(node):
      return

    op_map = {"&&": "and", "||": "or", "!=": "~="}
    op = op_map.get(node.op, node.op)

    if op == "+" and self._is_string_concat_binop(node):
      parts: list[ASTNode] = []
      self._collect_string_concat_parts(node, parts)
      self.emit("(")
      for idx, part in enumerate(parts):
        if idx > 0:
          self.emit(" .. ")
        self._visit_concat_operand(part, is_string_concat=True)
      self.emit(")")
      return

    self.emit("(")
    self._visit_concat_operand(node.left, is_string_concat=(op == ".."))
    self.emit(f" {op} ")
    self._visit_concat_operand(node.right, is_string_concat=(op == ".."))
    self.emit(")")

  def _try_emit_equality_op(self, node: BinaryOpNode) -> bool:
    """Emits structural equality for Lua structs, traits, and collections."""
    from sapphire.code_gen.base_transpiler import optional_depth
    from sapphire.semantics.types import (
      GenericTypeParameter,
      StructType,
      TraitType,
    )

    raw_lt = self.get_inferred_type(node.left)
    raw_rt = self.get_inferred_type(node.right)
    lt = _unwrap_opt_type(raw_lt)
    rt = _unwrap_opt_type(raw_rt)
    is_nested_opt_eq = (
      optional_depth(raw_lt) >= 2 or optional_depth(raw_rt) >= 2
    )
    def _is_structural_eq_type(t: Any) -> bool:
      if isinstance(t, TraitType):
        return not t.is_extern_handle
      return isinstance(t, (StructType, GenericTypeParameter))

    is_none_lit = (
      isinstance(node.left, LiteralNode) and node.left.lit_type == "none"
    ) or (isinstance(node.right, LiteralNode) and node.right.lit_type == "none")
    is_struct_eq = not is_none_lit and (
      _is_structural_eq_type(lt) or _is_structural_eq_type(rt)
    )
    if not (
      is_nested_opt_eq
      or is_struct_eq
      or isinstance(lt, (ArrayType, MapType))
      or isinstance(rt, (ArrayType, MapType))
    ):
      return False
    eq_fn = (
      "_SP_RT._sapphire_array_eq"
      if not is_nested_opt_eq
      and isinstance(lt, ArrayType)
      and isinstance(rt, ArrayType)
      else "_SP_RT._sapphire_eq"
    )
    l_wraps = self._nested_opt_wraps(node.left, raw_rt)
    r_wraps = self._nested_opt_wraps(node.right, raw_lt)
    self.emit(f"(not {eq_fn}(" if node.op == "!=" else f"{eq_fn}(")
    if l_wraps > 0:
      self.emit("_SP_RT._some(" * l_wraps)
    self.visit(node.left)
    if l_wraps > 0:
      self.emit(")" * l_wraps)
    self.emit(", ")
    if r_wraps > 0:
      self.emit("_SP_RT._some(" * r_wraps)
    self.visit(node.right)
    if r_wraps > 0:
      self.emit(")" * r_wraps)
    self.emit("))" if node.op == "!=" else ")")
    return True

  def _is_string_concat_binop(self, node: BinaryOpNode) -> bool:
    """Returns True if *node* is a string concatenation `+` BinaryOpNode."""
    return node.op == "+" and (
      self.is_string_concat(node)
      or (isinstance(node.left, LiteralNode) and node.left.lit_type == "string")
      or (
        isinstance(node.right, LiteralNode) and node.right.lit_type == "string"
      )
    )

  def _collect_string_concat_parts(
    self, expr: ASTNode, out: list[ASTNode]
  ) -> None:
    """Flattens associative string `+` chains into a single operand list."""
    if isinstance(expr, BinaryOpNode) and self._is_string_concat_binop(expr):
      self._collect_string_concat_parts(expr.left, out)
      self._collect_string_concat_parts(expr.right, out)
    else:
      out.append(expr)

  def _visit_concat_operand(
    self, expr: ASTNode, is_string_concat: bool
  ) -> None:
    if not is_string_concat:
      self.visit(expr)
      return
    if (
      self._is_non_opt_string_expr(expr)
      or (
        isinstance(expr, LiteralNode)
        and expr.lit_type
        in (
          "string",
          "int",
          "float",
        )
      )
      or (
        isinstance(expr, UnaryOpNode)
        and expr.op in ("-", "+")
        and isinstance(expr.expr, LiteralNode)
        and expr.expr.lit_type in ("int", "float")
      )
    ):
      self.visit(expr)
    else:
      self.emit("_SP_RT._tostring(")
      self.visit(expr)
      self.emit(")")

  def visit_TernaryExprNode(self, node: TernaryExprNode) -> None:
    if id(node) in self._lifted_short_circuits:
      self.emit(self._lifted_short_circuits[id(node)])
      return
    res_t = self.get_inferred_type(node)
    self.emit("((function() if ")
    self.visit(node.condition)
    self.emit(" then return ")
    self._emit_nested_opt_wrapped_lua(
      node.true_expr, res_t, copy_fixed_array=True
    )
    self.emit(" else return ")
    self._emit_nested_opt_wrapped_lua(
      node.false_expr, res_t, copy_fixed_array=True
    )
    self.emit(" end end)())")

  def visit_UnaryOpNode(self, node: UnaryOpNode) -> None:
    if node.op == "+":
      self.emit("(")
      self.visit(node.expr)
      self.emit(")")
      return
    op_map = {"!": "not "}
    op = op_map.get(node.op, node.op)
    self.emit(f"({op}")
    self.visit(node.expr)
    self.emit(")")

  def visit_CastExprNode(self, node: CastExprNode) -> None:
    from sapphire.semantics.types import OptionalType, PrimitiveType

    if id(node) in self._lifted_short_circuits:
      self.emit(self._lifted_short_circuits[id(node)])
      return
    dst_t = self.get_inferred_type(node)
    wraps = self._nested_opt_wraps(node.expr, dst_t, node.target_type)
    is_opt_target = isinstance(node.target_type, OptionalTypeNode)
    inner_type: Any = node.target_type
    while isinstance(inner_type, OptionalTypeNode):
      inner_type = inner_type.base_type
    target = (
      inner_type.name
      if isinstance(inner_type, BasicTypeNode)
      else str(inner_type)
    )
    src_t = self.get_inferred_type(node.expr)
    src_base = src_t
    while isinstance(src_base, OptionalType):
      src_base = src_base.base_type

    if wraps > 0:
      self.emit("_SP_RT._some(" * wraps)

    if not is_opt_target and isinstance(src_t, PrimitiveType):
      if src_t.name == target or (src_t.name == "int" and target == "float"):
        self.visit(node.expr)
        if wraps > 0:
          self.emit(")" * wraps)
        return
      if src_t.name == "float" and target == "int":
        self.emit("_SP_RT._sapphire_trunc(")
        self.visit(node.expr)
        self.emit(")")
        if wraps > 0:
          self.emit(")" * wraps)
        return
    if (
      is_opt_target
      and isinstance(src_base, PrimitiveType)
      and (
        src_base.name == target
        or (src_base.name == "int" and target == "float")
      )
    ):
      self.visit(node.expr)
      if wraps > 0:
        self.emit(")" * wraps)
      return
    if (
      not is_opt_target
      and target == "bool"
      and isinstance(node.expr, (IdentifierNode, LiteralNode))
    ):
      expr_code = self.capture_expr(node.expr)
      self.emit(
        f"({expr_code} ~= false and {expr_code} ~= nil and {expr_code} ~= 0)"
      )
      if wraps > 0:
        self.emit(")" * wraps)
      return

    cast_fn_map = {
      "float": "_SP_RT._sapphire_cast_float",
      "int": "_SP_RT._sapphire_cast_int",
      "bool": "_SP_RT._sapphire_cast_bool",
      "String": "_SP_RT._tostring",
    }
    cast_fn = cast_fn_map.get(target)
    if not cast_fn:
      self.visit(node.expr)
      if wraps > 0:
        self.emit(")" * wraps)
      return
    if is_opt_target:
      if (
        target == "int"
        and isinstance(src_base, PrimitiveType)
        and src_base.name == "float"
      ):
        cast_fn = "_SP_RT._sapphire_trunc"
      c_tmp = self._next_temp_name("_c")
      self.emit(
        f"((function({c_tmp}) if {c_tmp} ~= nil then "
        f"return {cast_fn}({c_tmp}) else return nil end end)("
      )
      self.visit(node.expr)
      self.emit("))")
      if wraps > 0:
        self.emit(")" * wraps)
      return
    self.emit(f"{cast_fn}(")
    self.visit(node.expr)
    self.emit(")")
    if wraps > 0:
      self.emit(")" * wraps)

  def visit_MemberAccessNode(self, node: MemberAccessNode) -> None:
    if id(node) in self._lifted_short_circuits:
      self.emit(self._lifted_short_circuits[id(node)])
      return
    m_res = self.get_member_resolution(node)
    member_name = (
      m_res.target_name
      if m_res is not None and m_res.target_name
      else self._mangle_name(node.member)
    )
    if self._is_optional_member(node):
      self.emit("((function(_r) if _r ~= nil then return _r.")
      self.emit(member_name)
      self.emit(" else return nil end end)(")
      self.visit(node.receiver)
      self.emit("))")
    else:
      proto_ro = find_ro_proto_leaf_chain(self, node)
      if proto_ro is not None:
        proto_recv, proto_field, trailing = proto_ro
        self.emit("_SP_RT._proto_get_ro(")
        self.visit(proto_recv)
        self.emit(f', "{proto_field}")')
        for hop in trailing:
          self.emit(f".{hop}")
        return
      smart_ref_kind = (
        None
        if self._is_runtime_method_call(node)
        else classify_smart_ref_unwrap(self.get_inferred_type(node.receiver))
      )
      if smart_ref_kind is not None:
        self.emit(smart_ref_unwrap_prefix(smart_ref_kind))
        self.visit(node.receiver)
        self.emit(f").{member_name}")
      else:
        self.visit(node.receiver)
        self.emit(f".{member_name}")

  def visit_CloneNode(self, node: CloneNode) -> None:
    if id(node) in self._lifted_short_circuits:
      self.emit(self._lifted_short_circuits[id(node)])
      return
    self.emit("_SP_RT._clone_helper(")
    self.visit(node.expr)

    if node.initializer_block:
      self.emit(", function(self)")
      self.indent()
      with self.scoped_function_state():
        self.visit(BlockNode(node.initializer_block))
      self.dedent()
      self.newline()
      self.emit("end")
    else:
      if node.arena_expr:
        self.emit(", nil")

    if node.arena_expr:
      self.emit(", ")
      self.visit(node.arena_expr)

    self.emit(")")

  def visit_MoveNode(self, node: MoveNode) -> None:
    m_name = self._identifier_map.get(node.name, self._mangle_name(node.name))
    self._record_move(m_name)
    self.emit(m_name)

  def visit_CopyNode(self, node: CopyNode) -> None:
    from sapphire.semantics.types import OptionalType, RefType, StructType

    inferred = self.get_inferred_type(node.expr)
    is_opt = isinstance(inferred, OptionalType)
    unwrapped = inferred
    while isinstance(unwrapped, OptionalType):
      unwrapped = unwrapped.base_type
    if (
      not is_opt
      and isinstance(unwrapped, StructType)
      and (
        unwrapped.has_custom_copy
        or unwrapped.name in self.structs_with_custom_copy
      )
    ):
      self.emit("_SP_RT._unwrap_read(")
      self.visit(node.expr)
      self.emit("):__copy__()")
      return
    if not is_opt and isinstance(unwrapped, RefType):
      self.emit("_SP_RT._sapphire_copy(")
      self.visit(node.expr)
      self.emit(", nil, true)")
      return
    kind, kind_t = self._classify_value_copy(node.expr)
    if kind == "SHALLOW_ARRAY":
      self.emit("_SP_RT._sapphire_copy_array_flat(")
      self.visit(node.expr)
      self.emit(")")
    elif kind == "SHALLOW_MAP":
      self.emit("_SP_RT._sapphire_copy_map_flat(")
      self.visit(node.expr)
      self.emit(")")
    elif kind == "FLAT_STRUCT" and kind_t is not None:
      cls_name = self._mangle_dotted(kind_t.name)
      self.emit(f"{cls_name}._copy(")
      self.visit(node.expr)
      self.emit(")")
    elif (
      isinstance(inferred, StructType)
      and not inferred.is_prototype
      and not self._type_needs_destructor(inferred)
      and inferred.name in self._copyable_structs
      and self._is_local_struct_type(inferred)
    ):
      # Use specialized field-wise `Struct._copy(v)` for acyclic composite
      # structs instead of generic `_SP_RT._sapphire_copy` (`seen = {}` +
      # `pairs()`).
      cls_name = self._mangle_dotted(inferred.name)
      self.emit(f"{cls_name}._copy(")
      self.visit(node.expr)
      self.emit(")")
    elif inferred is not None and self._is_explicit_copy_noop_type(inferred):
      # Only truly immutable/handle-identity types are no-ops for explicit
      # `copy`; optional RAII/custom-copy structs and `Ref<T>` must still copy.
      self.visit(node.expr)
    else:
      self.emit("_SP_RT._sapphire_copy(")
      self.visit(node.expr)
      self.emit(", nil, true)")

  def _collect_lua_wrapper_captures(
    self, node: LambdaNode
  ) -> list[tuple[str, str]]:
    """Builds `(param_name, arg_expr)` pairs for explicit and SharedRef caps."""
    from sapphire.semantics.types import (
      EnumType,
      OptionalType,
      PrimitiveType,
      RangeType,
      SharedRefType,
      StringType,
      WeakRefType,
    )

    pairs: list[tuple[str, str]] = []
    seen: set[str] = set()
    cap_info = (
      self.semantic_context.get_closure_captures(node)
      if self.semantic_context is not None
      else None
    )
    cap_types = cap_info.captured_types if cap_info is not None else {}
    for cap in node.captures:
      mangled = self._mangle_name(cap.name)
      seen.add(mangled)
      src_expr = self._resolve_var_name(cap.name)
      if cap.mode == "move":
        self._record_move(mangled)
        pairs.append((mangled, src_expr))
        continue
      cap_t = cap_types.get(cap.name)
      base_t = cap_t.base_type if isinstance(cap_t, OptionalType) else cap_t
      if isinstance(base_t, SharedRefType):
        arg_expr = f"_SP_RT._retain_shared_ref({src_expr})"
      elif isinstance(
        base_t, (PrimitiveType, StringType, EnumType, RangeType, WeakRefType)
      ):
        arg_expr = src_expr
      else:
        arg_expr = f"_SP_RT._sapphire_copy({src_expr})"
      pairs.append((mangled, arg_expr))
    pairs.extend(
      (sc, f"_SP_RT._retain_shared_ref({sc})")
      for sc in self._find_captured_shared_refs(node)
      if sc not in seen
    )
    return pairs

  def _resolve_lua_lambda_ret_types(
    self, node: LambdaNode, lam_t: Any
  ) -> list[Any]:
    """Resolves Lua return type list for a lambda expression."""
    from sapphire.semantics.types import FunctionType, MultiReturnType

    if node.return_type is not None:
      return [node.return_type]
    if isinstance(lam_t, FunctionType):
      if isinstance(lam_t.return_type, MultiReturnType):
        return list(lam_t.return_type.types)
      if lam_t.return_type is not None:
        return [lam_t.return_type]
    return []

  def visit_LambdaNode(self, node: LambdaNode) -> None:
    from sapphire.code_gen.base_transpiler import is_coroutine_func
    from sapphire.semantics.types import CoroutineType, FunctionType

    params = [self._mangle_name(p.name) for p in node.parameters]
    lam_t = self.get_inferred_type(node)
    is_coro = is_coroutine_func(node) or (
      isinstance(lam_t, FunctionType)
      and isinstance(lam_t.return_type, CoroutineType)
    )
    lam_ret_types = self._resolve_lua_lambda_ret_types(node, lam_t)

    # Hoist non-capturing, non-coroutine lambdas inside function/method bodies
    # to module scope so LuaJIT executes a constant upvalue load (`UGET`)
    # instead of allocating a fresh closure (`NYI: bytecode FNEW`) on every
    # call/frame (e.g., `entries.sort(by = ...)` inside 60 FPS draw loops).
    can_hoist = not node.captures and self._can_hoist_lambda(
      node, is_coro=is_coro
    )
    if can_hoist:
      hoist_idx = len(self._hoisted_lambdas) + 1
      hoist_sym = (
        f"_MOD._sp_fn_{hoist_idx}"
        if self._module_ns_names
        else f"_sp_fn_{hoist_idx}"
      )
      with self.scoped_buffer() as buf:
        self.emit(f"function({', '.join(params)})")
        self.indent()
        with (
          self.scoped_function_state(),
          self.bind_var_param_boxes(
            node.parameters, "[1]", inherit_outer=False
          ),
        ):
          self._current_return_types = lam_ret_types
          if isinstance(node.body, BlockNode):
            self.visit(node.body)
          else:
            if self._contains_liftable_expr(node.body, include_moves=True):
              self._lift_match_expressions(node.body)
            self.newline()
            self.emit("return ")
            ret_t = lam_ret_types[0] if lam_ret_types else None
            self._emit_nested_opt_wrapped_lua(
              node.body, ret_t, copy_fixed_array=True
            )
        self.dedent()
        self.newline()
        self.emit("end")
      self._hoisted_lambdas.append((hoist_sym, buf.get_output()))
      self.emit(hoist_sym)
      return

    wrapper_caps = self._collect_lua_wrapper_captures(node)
    if wrapper_caps:
      cap_params = ", ".join(p_name for p_name, _ in wrapper_caps)
      self.emit(f"(function({cap_params})")
      self.indent()
      self.newline()
      self.emit(f"return function({', '.join(params)})")
    else:
      self.emit(f"(function({', '.join(params)})")
    self.indent()
    with (
      self.scoped_function_state(),
      self.bind_var_param_boxes(node.parameters, "[1]", inherit_outer=True),
      self.shadow_local_names([c.name for c in node.captures]),
    ):
      self._current_return_types = lam_ret_types
      if is_coro:
        self.newline()
        if params:
          self.emit(
            f"return _SP_RT._Coroutine.create(function({', '.join(params)})"
          )
        else:
          self.emit("return _SP_RT._Coroutine.create(function()")
        self.indent()
        if isinstance(node.body, BlockNode):
          self.visit(node.body)
        else:
          if self._contains_liftable_expr(node.body, include_moves=True):
            self._lift_match_expressions(node.body)
          self.newline()
          self.emit("return ")
          self.visit(node.body)
        self.dedent()
        self.newline()
        if params:
          self.emit(f"end, {', '.join(params)})")
        else:
          self.emit("end)")
      elif isinstance(node.body, BlockNode):
        self.visit(node.body)
      else:
        if self._contains_liftable_expr(node.body, include_moves=True):
          self._lift_match_expressions(node.body)
        self.newline()
        self.emit("return ")
        ret_t = lam_ret_types[0] if lam_ret_types else None
        self._emit_nested_opt_wrapped_lua(
          node.body, ret_t, copy_fixed_array=True
        )
    self.dedent()
    self.newline()
    if wrapper_caps:
      self.emit("end")
      self.dedent()
      self.newline()
      cap_args = ", ".join(arg_expr for _, arg_expr in wrapper_caps)
      self.emit(f"end)({cap_args})")
    else:
      self.emit("end)")

  def _try_emit_hoisted_const_literal(self, node: ASTNode) -> bool:
    """Hoists an eligible immutable constant literal to `_sp_const_<N>`."""
    node_id = id(node)
    if self._in_function_depth <= 0 or (
      node_id not in self._hoistable_const_literals
    ):
      return False
    self._hoistable_const_literals.discard(node_id)
    hoist_idx = len(self._hoisted_lambdas) + 1
    hoist_sym = (
      f"_MOD._sp_const_{hoist_idx}"
      if self._module_ns_names
      else f"_sp_const_{hoist_idx}"
    )
    with self.scoped_buffer() as buf:
      self.visit(node)
    self._hoisted_lambdas.append((hoist_sym, buf.get_output()))
    self.emit(hoist_sym)
    return True

  def visit_ArrayLiteralNode(self, node: ArrayLiteralNode) -> None:
    if self._try_emit_hoisted_const_literal(node):
      return
    from sapphire.semantics.types import OptionalType

    arr_t = self.get_inferred_type(node)
    elem_t = arr_t.element_type if isinstance(arr_t, ArrayType) else None
    is_opt_arr = isinstance(elem_t, OptionalType)
    self.emit("{")
    for idx, elem in enumerate(node.elements):
      if idx > 0:
        self.emit(", ")
      wraps = self._nested_opt_wraps(elem, elem_t)
      if wraps > 0:
        self.emit("_SP_RT._some(" * wraps)
        self._emit_fixed_array_value(elem)
        self.emit(")" * wraps)
      else:
        self._emit_opt_wrapped(
          elem, is_optional_slot=is_opt_arr, copy_fixed_array=True
        )
    self.emit("}")

  def visit_MapLiteralNode(self, node: MapLiteralNode) -> None:
    if self._try_emit_hoisted_const_literal(node):
      return
    from sapphire.semantics.types import OptionalType

    map_t = self.get_inferred_type(node)
    val_t = map_t.value_type if isinstance(map_t, MapType) else None
    is_opt_map = isinstance(val_t, OptionalType)
    self.emit("{")
    for idx, entry in enumerate(node.entries):
      if idx > 0:
        self.emit(", ")
      self.emit("[")
      self.visit(entry.key)
      self.emit("] = ")
      wraps = self._nested_opt_wraps(entry.value, val_t)
      if wraps > 0:
        self.emit("_SP_RT._some(" * wraps)
        self._emit_fixed_array_value(entry.value)
        self.emit(")" * wraps)
      else:
        self._emit_opt_wrapped(
          entry.value, is_optional_slot=is_opt_map, copy_fixed_array=True
        )
    self.emit("}")

  def visit_IndexExprNode(self, node: IndexExprNode) -> None:
    from sapphire.semantics.types import OptionalType

    recv_t = _unwrap_ref_opt_type(self.get_inferred_type(node.array))
    if isinstance(recv_t, MapType):
      self.emit("_SP_RT._sapphire_map_at(")
      self.visit(node.array)
      self.emit(", ")
      self.visit(node.index)
      self.emit(")")
      return

    at_fn = (
      "_SP_RT._sapphire_array_at_val"
      if isinstance(recv_t, ArrayType)
      and not isinstance(recv_t.element_type, OptionalType)
      else "_SP_RT._sapphire_array_at"
    )
    self.emit(f"{at_fn}(")
    self.visit(node.array)
    self.emit(", ")
    self.visit(node.index)
    self.emit(")")

  def _emit_struct_init_eval_order_fallback(
    self,
    node: StructInitializerNode,
    plan: Any,
    st_fields: dict[str, Any],
    field_names_by_idx: list[str],
    mangled_struct: str,
    last_needed: int,
  ) -> None:
    """Emits unlifted out-of-order struct initializer fallback."""
    opt_explicit_defaults = plan.optional_explicit_default_slots
    self.emit("(function() ")
    for f_idx, f_arg in enumerate(node.fields):
      slot = (
        plan.eval_order_slots[f_idx]
        if f_idx < len(plan.eval_order_slots)
        else f_idx
      )
      f_t = (
        st_fields[field_names_by_idx[slot]].field_type
        if slot < len(field_names_by_idx)
        else None
      )
      self.emit(f"local _a{f_idx} = ")
      self._emit_nested_opt_wrapped_lua(f_arg.expr, f_t, copy_fixed_array=True)
      self.emit("; ")
    slot_to_temp = {
      slot: f"_a{f_idx}" for f_idx, slot in enumerate(plan.eval_order_slots)
    }
    args_out = [
      slot_to_temp[idx]
      if idx in slot_to_temp
      else ("_SP_RT._SP_UNSET" if idx in opt_explicit_defaults else "nil")
      for idx in range(last_needed + 1)
    ]
    self.emit(f"return {mangled_struct}._new({', '.join(args_out)}) end)()")

  def visit_StructInitializerNode(self, node: StructInitializerNode) -> None:
    if id(node) in self._lifted_short_circuits:
      self.emit(self._lifted_short_circuits[id(node)])
      return
    if self._try_emit_hoisted_const_literal(node):
      return

    from sapphire.semantics.types import StructType

    st_t = self.get_inferred_type(node)
    st_fields = st_t.fields if isinstance(st_t, StructType) else {}
    field_names_by_idx = list(st_fields.keys())
    if node.arena_expr:
      self.visit(node.arena_expr)
      self.emit(":register(")

    mangled_struct = self._mangle_dotted(node.struct_name)
    plan = self.get_struct_init_plan(node)
    resolved_exprs = plan.resolved_field_exprs if plan is not None else None
    if resolved_exprs is not None and plan is not None:
      opt_explicit_defaults = plan.optional_explicit_default_slots
      last_needed = -1
      for idx, expr in enumerate(resolved_exprs):
        if expr is not None or idx in opt_explicit_defaults:
          last_needed = idx

      if plan.requires_eval_order_temps:
        self._emit_struct_init_eval_order_fallback(
          node, plan, st_fields, field_names_by_idx, mangled_struct, last_needed
        )
      else:
        self.emit(f"{mangled_struct}._new(")
        for idx in range(last_needed + 1):
          if idx > 0:
            self.emit(", ")
          expr = resolved_exprs[idx]
          if expr is not None:
            f_t = (
              st_fields[field_names_by_idx[idx]].field_type
              if idx < len(field_names_by_idx)
              else None
            )
            self._emit_nested_opt_wrapped_lua(expr, f_t, copy_fixed_array=True)
          elif idx in opt_explicit_defaults:
            self.emit("_SP_RT._SP_UNSET")
          else:
            self.emit("nil")
        self.emit(")")
    else:
      self.emit(f"{mangled_struct}.init({{")
      for idx, arg in enumerate(node.fields):
        if idx > 0:
          self.emit(", ")
        if arg.name:
          self.emit(f"{self._mangle_name(arg.name)} = ")
          f_obj = st_fields.get(arg.name)
          f_t = f_obj.field_type if f_obj is not None else None
        else:
          self.emit(f"[{idx + 1}] = ")
          f_t = (
            st_fields[field_names_by_idx[idx]].field_type
            if idx < len(field_names_by_idx)
            else None
          )
        wraps = self._nested_opt_wraps(arg.expr, f_t)
        if wraps > 0:
          self.emit("_SP_RT._some(" * wraps)
          self._emit_fixed_array_value(arg.expr)
          self.emit(")" * wraps)
        else:
          self._emit_opt_wrapped(arg.expr, copy_fixed_array=True)
      self.emit("})")

    if node.arena_expr:
      self.emit(")")
