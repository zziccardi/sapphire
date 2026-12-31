"""Lvalue, borrow, member-access, and call lowering mixin for Sapphire MIR.

Provides `_MirCallsLoweringMixin` for Phase 2A/2B call and lvalue lowering:

- Addressable lvalue chains (locals, borrows, module globals, nested struct
  fields) and borrow forwarding without double indirection
- Explicit `copy` expressions (`ExplicitCopyRvalue`)
- Member access (enum variants, static `let` struct constants, fields)
- Direct free functions, cross-module functions, `std.math.abs` intrinsics,
  struct `__init__` constructors, static/instance methods, and qualified
  ancestor dispatch (`Parent.method(self, ...)`)
- Runtime global initializer synthesis (`__sapphire_init_globals`)
"""

from __future__ import annotations

from sapphire.parser.ast import (
  ASTNode,
  CallNode,
  IdentifierNode,
  MemberAccessNode,
  ParameterNode,
)
from sapphire.semantics.symbol_table import ModuleType as SemaModuleType
from sapphire.semantics.types import ArenaType as SemaArenaType
from sapphire.semantics.types import ArrayType as SemaArrayType
from sapphire.semantics.types import CoroutineType as SemaCoroutineType
from sapphire.semantics.types import EnumType as SemaEnumType
from sapphire.semantics.types import MapType as SemaMapType
from sapphire.semantics.types import OptionalType as SemaOptionalType
from sapphire.semantics.types import RefType as SemaRefType
from sapphire.semantics.types import SharedRefType as SemaSharedRefType
from sapphire.semantics.types import StringType as SemaStringType
from sapphire.semantics.types import StructMethod as SemaStructMethod
from sapphire.semantics.types import StructType as SemaStructType
from sapphire.semantics.types import TraitType as SemaTraitType
from sapphire.semantics.types import Type as SemaType
from sapphire.semantics.types import WeakRefType as SemaWeakRefType

from ._lowerer_host import _MirLowererHost
from .lowerer_state import (
  _FuncEntry,
  _FunctionBuilder,
)
from .schema import (
  BorrowVarOperand,
  CallTerm,
  CopyOperand,
  DirectCallee,
  Lvalue,
  MirSpan,
  MoveOperand,
  Operand,
  TypeId,
)


class _MirCallsLoweringMixin(_MirLowererHost):
  """Lowers function, constructor, and method calls."""

  def _lower_single_call_arg(
    self,
    fb: _FunctionBuilder,
    arg_expr: ASTNode,
    param_tid: TypeId,
    *,
    is_mutable: bool,
    force_by_value: bool = False,
    span: MirSpan,
  ) -> Operand:
    """Lowers one argument expression according to its parameter convention."""
    if is_mutable:
      return self._borrow_expr(
        fb, arg_expr, mutable=True, span=span, expected_inner_tid=param_tid
      )
    if not force_by_value and self._param_passed_by_borrow(param_tid):
      return self._borrow_expr(
        fb, arg_expr, mutable=False, span=span, expected_inner_tid=param_tid
      )
    return self._materialize_arg(fb, arg_expr, param_tid, span)

  def _lower_args_for_signature(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    params: list[ParameterNode],
    sema_param_types: list[SemaType],
    def_module_key: str,
    span: MirSpan,
    *,
    arg_slot_offset: int = 0,
    callee_label: str = "<trait method>",
    force_by_value: bool = False,
  ) -> list[Operand]:
    """Lowers positional, named, reordered, default, and `var` arguments."""
    call_res = self._ctx.get_call(call)
    param_tids = [
      self._intern_sema_type(pt, params[idx] if idx < len(params) else call)
      for idx, pt in enumerate(sema_param_types)
    ]
    slot_ops: dict[int, Operand] = {}

    if (
      call_res is not None
      and call_res.resolved_arguments is not None
      and call_res.eval_order_slots
    ):
      for raw_slot in call_res.eval_order_slots:
        if raw_slot < arg_slot_offset or raw_slot in call_res.omitted_arg_slots:
          continue
        param_idx = raw_slot - arg_slot_offset
        pnode = params[param_idx] if param_idx < len(params) else None
        is_move = pnode is not None and pnode.is_move
        slot_ops[param_idx] = self._lower_single_call_arg(
          fb,
          call_res.resolved_arguments[raw_slot],
          param_tids[param_idx],
          is_mutable=pnode is not None and pnode.is_mutable and not is_move,
          force_by_value=force_by_value or is_move,
          span=span,
        )

    # Evaluate omitted default parameter expressions in the callee's module.
    with self._in_module(def_module_key):
      for param_idx, pnode in enumerate(params):
        if param_idx in slot_ops:
          continue
        if pnode.default_expr is None:
          raise self._error(
            f"Missing argument for parameter '{pnode.name}' in call to "
            f"'{callee_label}'",
            call,
          )
        slot_ops[param_idx] = self._lower_single_call_arg(
          fb,
          pnode.default_expr,
          param_tids[param_idx],
          is_mutable=pnode.is_mutable and not pnode.is_move,
          force_by_value=force_by_value or pnode.is_move,
          span=span,
        )

    return [slot_ops[i] for i in range(len(param_tids))]

  def _lower_ordered_call_args(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    entry: _FuncEntry,
    span: MirSpan,
    *,
    arg_slot_offset: int = 0,
  ) -> list[Operand]:
    """Lowers arguments for *entry*, applying any trait-param overrides."""
    fn_decl = entry.decl
    effective_param_types = [
      entry.param_type_overrides.get(param.name, orig_t)
      for param, orig_t in zip(
        fn_decl.parameters, entry.sema_fn.param_types, strict=True
      )
    ]
    return self._lower_args_for_signature(
      fb,
      call,
      fn_decl.parameters,
      effective_param_types,
      entry.module_key,
      span,
      arg_slot_offset=arg_slot_offset,
      callee_label=entry.mir_name,
      force_by_value=entry.is_coroutine,
    )

  def _emit_direct_call(
    self,
    fb: _FunctionBuilder,
    entry: _FuncEntry,
    args: tuple[Operand, ...],
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    with self._in_module(entry.module_key):
      ret_tid = self._intern_sema_type(entry.sema_fn.return_type, entry.decl)
    dest = dest_lvalue
    needs_drop = self._type_needs_drop(ret_tid)
    if dest is None:
      dest_loc = fb.alloc_local(
        ret_tid, mutable=True, needs_drop=needs_drop, span=span
      )
      if needs_drop:
        fb.start_temp_local(dest_loc)
      dest = Lvalue(local=dest_loc)
    next_bb = fb.new_block()
    fb.terminate(
      CallTerm(
        callee=DirectCallee(func_id=entry.func_id),
        args=args,
        dest=dest,
        next_block=next_bb,
        span=span,
      )
    )
    fb.switch_to(next_bb)
    out_op: Operand = (
      MoveOperand(dest)
      if dest_lvalue is None and needs_drop
      else CopyOperand(dest)
    )
    return out_op, ret_tid

  def _lower_struct_constructor_call(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    sema_t = self._ctx.get_type(call)
    if not isinstance(sema_t, SemaStructType):
      raise self._error("Expected struct type on constructor call", call)
    info = self._lookup_struct_info(sema_t, call)
    obj_lv = dest_lvalue
    needs_drop = self._type_needs_drop(info.type_id)
    if obj_lv is None:
      obj_loc = fb.alloc_local(
        info.type_id, mutable=True, needs_drop=needs_drop, span=span
      )
      if needs_drop:
        fb.start_temp_local(obj_loc)
      obj_lv = Lvalue(local=obj_loc)
    self._emit_default_struct_into(fb, info, obj_lv, call, span)
    if info.init_func_id is not None:
      init_entry = self._maybe_specialize_trait_param_call(
        fb, call, self._func_entries[info.init_func_id]
      )
      args = self._lower_ordered_call_args(fb, call, init_entry, span)
      void_loc = fb.alloc_local(self._interner.void_id, mutable=True, span=span)
      self._emit_direct_call(
        fb,
        init_entry,
        (BorrowVarOperand(obj_lv), *args),
        Lvalue(local=void_loc),
        span,
      )
    out_op: Operand = (
      MoveOperand(obj_lv)
      if dest_lvalue is None and needs_drop
      else CopyOperand(obj_lv)
    )
    return out_op, info.type_id

  def _lower_ancestor_call(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    callee: MemberAccessNode,
    ancestor_type: SemaStructType,
    ancestor_method: SemaStructMethod,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    call_res = self._ctx.get_call(call)
    self_expr = (
      call_res.resolved_arguments[0]
      if call_res is not None and call_res.resolved_arguments
      else call.arguments[0].expr
    )
    self_sema = self._resolve_expr_sema_type(fb, self_expr)
    if not isinstance(self_sema, SemaStructType):
      raise self._error(
        "Qualified ancestor call requires struct receiver", call
      )
    child_info = self._lookup_struct_info(self_sema, call)
    entry = self._resolve_ancestor_method(
      child_info, ancestor_type, callee.member, ancestor_method, call
    )
    entry = self._maybe_specialize_trait_param_call(
      fb, call, entry, arg_slot_offset=1
    )
    self_op = self._borrow_expr(
      fb, self_expr, mutable=entry.self_mutable, span=span
    )
    extra_args = self._lower_ordered_call_args(
      fb, call, entry, span, arg_slot_offset=1
    )
    return self._emit_direct_call(
      fb, entry, (self_op, *extra_args), dest_lvalue, span
    )

  def _lower_struct_member_call(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    callee: MemberAccessNode,
    recv_t: SemaStructType,
    is_static: bool,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    info = self._lookup_struct_info(recv_t, call)
    if is_static:
      fid = info.methods.get(callee.member)
      if fid is None:
        raise self._error(
          f"Static method '{callee.member}' not found on '{info.mir_name}'",
          call,
        )
      entry = self._maybe_specialize_trait_param_call(
        fb, call, self._func_entries[fid]
      )
      args = self._lower_ordered_call_args(fb, call, entry, span)
      return self._emit_direct_call(fb, entry, tuple(args), dest_lvalue, span)
    test_res = self._try_lower_testcase_method_call(
      fb, info, callee.member, call, dest_lvalue, span
    )
    if test_res is not None:
      return test_res
    entry = self._resolve_instance_method(info, callee.member, call)
    entry = self._maybe_specialize_trait_param_call(fb, call, entry)
    self_op = self._borrow_expr(
      fb, callee.receiver, mutable=entry.self_mutable, span=span
    )
    args = self._lower_ordered_call_args(fb, call, entry, span)
    return self._emit_direct_call(
      fb, entry, (self_op, *args), dest_lvalue, span
    )

  def _lower_module_member_call(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    callee: MemberAccessNode,
    recv_t: SemaModuleType,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId] | None:
    """Lowers module-qualified calls (`std.*`, user modules, etc.)."""
    std_res = self._lower_stdlib_call(
      fb, recv_t.path, callee.member, call, dest_lvalue, span
    )
    if std_res is not None:
      return std_res
    mod_key = self._module_key_for_module_type(recv_t, callee.receiver)
    if mod_key is not None:
      mod_entry = self._resolve_module_func_entry(mod_key, callee.member)
      if mod_entry is not None:
        mod_entry = self._maybe_specialize_trait_param_call(fb, call, mod_entry)
        args = self._lower_ordered_call_args(fb, call, mod_entry, span)
        return self._emit_direct_call(
          fb, mod_entry, tuple(args), dest_lvalue, span
        )
    return None

  def _try_lower_builtin_receiver_call(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    callee: MemberAccessNode,
    recv_t: SemaType | None,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId] | None:
    """Dispatches String, collection, Enum, Arena, and smart-ref calls."""
    if (
      isinstance(callee.receiver, IdentifierNode)
      and callee.receiver.name == "String"
      and callee.member == "from"
    ):
      return self._lower_string_from_call(fb, call, dest_lvalue, span)
    if isinstance(recv_t, SemaStringType):
      return self._lower_string_method(fb, call, callee, dest_lvalue, span)
    if isinstance(recv_t, (SemaArrayType, SemaMapType)):
      return self._lower_collection_member_call(
        fb, call, callee, recv_t, dest_lvalue, span
      )
    if isinstance(recv_t, SemaEnumType) and callee.member == "from":
      return self._lower_enum_from_call(fb, call, recv_t, dest_lvalue, span)
    if isinstance(recv_t, SemaArenaType) and callee.member == "reset":
      return self._lower_arena_reset(fb, callee.receiver, dest_lvalue, span)
    if isinstance(recv_t, (SemaRefType, SemaSharedRefType, SemaWeakRefType)):
      return self._lower_smart_ref_member_call(
        fb, call, callee, recv_t, dest_lvalue, span
      )
    if isinstance(recv_t, SemaCoroutineType):
      return self._lower_coroutine_member_call(
        fb, call, callee, dest_lvalue, span
      )
    if isinstance(recv_t, SemaOptionalType) and callee.member == "extract":
      return self._lower_optional_extract(fb, call, callee, dest_lvalue, span)
    return None

  def _lower_member_call(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    callee: MemberAccessNode,
    dest_lvalue: Lvalue | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    if callee.is_optional:
      return self._lower_optional_method_call(
        fb, call, callee, dest_lvalue, span
      )
    m_res = self._ctx.get_member(callee)
    recv_t = self._resolve_expr_sema_type(fb, callee.receiver)

    if (
      m_res is not None
      and m_res.is_qualified_ancestor_call
      and isinstance(m_res.qualified_ancestor_type, SemaStructType)
      and isinstance(m_res.qualified_ancestor_method, SemaStructMethod)
    ):
      return self._lower_ancestor_call(
        fb,
        call,
        callee,
        m_res.qualified_ancestor_type,
        m_res.qualified_ancestor_method,
        dest_lvalue,
        span,
      )

    if isinstance(recv_t, SemaModuleType):
      mod_res = self._lower_module_member_call(
        fb, call, callee, recv_t, dest_lvalue, span
      )
      if mod_res is not None:
        return mod_res

    builtin_res = self._try_lower_builtin_receiver_call(
      fb, call, callee, recv_t, dest_lvalue, span
    )
    if builtin_res is not None:
      return builtin_res

    if isinstance(recv_t, SemaTraitType):
      return self._lower_trait_member_call(
        fb, call, callee, recv_t, dest_lvalue, span
      )

    # Struct static/instance method call, or indirect call on a closure field.
    if isinstance(recv_t, SemaStructType):
      is_static = m_res is not None and m_res.is_static_method
      if not is_static:
        info = self._lookup_struct_info(recv_t, call)
        if (
          callee.member in info.field_index
          and callee.member not in info.methods
        ):
          return self._lower_indirect_call(fb, call, dest_lvalue, span)
      return self._lower_struct_member_call(
        fb, call, callee, recv_t, is_static, dest_lvalue, span
      )

    raise self._error(
      f"Method call '.{callee.member}()' is not supported in Phase 6A", call
    )

  def _lower_call_2a(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    *,
    dest_lvalue: Lvalue | None,
  ) -> tuple[Operand, TypeId]:
    span = self._span(call)
    call_res = self._ctx.get_call(call)
    if call_res is not None and call_res.is_struct_constructor:
      return self._lower_struct_constructor_call(fb, call, dest_lvalue, span)
    if isinstance(call.callee, MemberAccessNode):
      return self._lower_member_call(fb, call, call.callee, dest_lvalue, span)
    if not isinstance(call.callee, IdentifierNode):
      return self._lower_indirect_call(fb, call, dest_lvalue, span)
    callee_name = call.callee.name
    if callee_name == "assert":
      return self._lower_assert(fb, call)
    if callee_name == "print":
      return self._lower_print_call(fb, call, span)
    if callee_name == "Arena":
      return self._lower_arena_init(fb, dest_lvalue, span)
    if callee_name == "range":
      return self._lower_range_call(fb, call, dest_lvalue, span)
    if callee_name in ("Ref", "SharedRef"):
      return self._lower_ref_constructor_call(
        fb, call, callee_name, dest_lvalue, span
      )
    if self._try_resolve_lvalue(fb, call.callee) is not None:
      return self._lower_indirect_call(fb, call, dest_lvalue, span)
    entry = self._func_by_key.get((self._current_module_key, callee_name))
    if entry is None:
      entry = self._func_by_key.get(("", callee_name))
    if entry is None:
      raise self._error(
        f"Callee '{callee_name}' is not supported in Phase 6A", call
      )
    entry = self._maybe_specialize_trait_param_call(fb, call, entry)
    args = self._lower_ordered_call_args(fb, call, entry, span)
    return self._emit_direct_call(fb, entry, tuple(args), dest_lvalue, span)
