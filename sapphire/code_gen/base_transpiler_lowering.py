"""Shared backend-agnostic lowering analysis mixin for Sapphire transpilers.

Provides static analyses consumed by both `LuaTranspiler` and
`PythonTranspiler` (and future backends) so ABI unboxing rules, struct copy
classification, and non-capturing lambda hoisting eligibility stay strictly
aligned across backends:

1. **Unboxed `var` container parameters**: Identifies statically resolved
   non-trait functions and non-trait instance methods whose `var` container
   parameters (`StructType` non-proto, `ArrayType`, `MapType`) are never
   reassigned, moved, captured, or forwarded into boxed `var` slots, enabling
   zero-allocation pass-by-reference without 1-element box wrappers.
2. **Copyable struct & field copy classification**: Classifies each field of an
   acyclic value struct into a `FieldCopyStrategy` (`DIRECT`,
   `NESTED_STRUCT_COPY`, `FLAT_ARRAY`, `FLAT_MAP`, or `DEEP_COPY`) so each
   backend can emit a specialized struct copy helper (`Struct._copy` in Lua,
   `__copy__` in Python) without generic cycle-tracking reflection.
3. **Non-capturing lambda hoisting eligibility**: Determines when a `LambdaNode`
   inside a function or method body can be hoisted to module scope based on
   `ClosureCaptures.has_local_captures`.
4. **Shared statement-lifting plans**: Produces backend-agnostic
   `OptionalExtractPlan` and `MapGetOrInsertPlan` descriptors for
   `opt.extract()` and `map.get_or_insert(k, default)` so Python and Lua
   emitters share receiver classification and argument resolution while
   retaining target-specific straight-line emission.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from sapphire.parser.ast import (
  ASTNode,
  CallNode,
  FuncDeclNode,
  IdentifierNode,
  ImplMemberNode,
  IndexExprNode,
  LambdaNode,
  MemberAccessNode,
  ProgramNode,
  StructDeclNode,
)


class FieldCopyStrategy(StrEnum):
  """Static copy strategy for a single field of a copyable value struct."""

  DIRECT = "direct"
  NESTED_STRUCT_COPY = "nested_struct_copy"
  FLAT_ARRAY = "flat_array"
  FLAT_MAP = "flat_map"
  DEEP_COPY = "deep_copy"


class OptionalExtractKind(StrEnum):
  """Receiver target shape for a lifted `opt.extract()` call."""

  IDENT = "ident"
  MEMBER = "member"
  ARRAY_INDEX = "array_index"
  MAP_INDEX = "map_index"


@dataclass(frozen=True, slots=True)
class OptionalExtractPlan:
  """Backend-agnostic lowering plan for a lifted `opt.extract()` call."""

  kind: OptionalExtractKind
  receiver: ASTNode
  member_name: str | None = None
  container_expr: ASTNode | None = None
  index_expr: ASTNode | None = None


@dataclass(frozen=True, slots=True)
class MapGetOrInsertPlan:
  """Backend-agnostic lowering plan for a lifted `map.get_or_insert(...)`."""

  receiver: ASTNode
  key_expr: ASTNode
  default_expr: ASTNode
  value_type: Any


if TYPE_CHECKING:
  from sapphire.code_gen.base_transpiler import (
    BaseTranspiler as _BaseTranspilerHost,
  )
else:
  _BaseTranspilerHost = object


class BaseTranspilerLoweringMixin(
  _BaseTranspilerHost,  # pyright: ignore[reportGeneralTypeIssues]
):
  """Backend-agnostic lowering analyses mixed into `BaseTranspiler`."""

  _hoisted_lambdas: list[tuple[str, str]]
  _hoistable_const_literals: set[int]
  _in_function_depth: int
  _emitting_assign_lhs: bool
  _unboxed_var_params_by_decl: dict[int, set[str]]
  _local_unboxed_func_slots: dict[str, set[int]]
  _method_unboxed_slots_cache: dict[int, set[int]]
  _copyable_structs: set[str]

  @staticmethod
  def _is_var_param(param: Any) -> bool:
    """Returns True if *param* is a borrowed mutable `var` parameter (not a
    consuming `move var` parameter, which takes ownership by value).
    """
    return bool(getattr(param, "is_mutable", False)) and not bool(
      getattr(param, "is_move", False)
    )

  def _init_lowering_state(self) -> None:
    """Initializes or resets per-module lowering analysis caches."""
    self._hoisted_lambdas = []
    self._hoistable_const_literals = set()
    self._in_function_depth = 0
    self._emitting_assign_lhs = False
    self._unboxed_var_params_by_decl = {}
    self._local_unboxed_func_slots = {}
    self._method_unboxed_slots_cache = {}
    self._copyable_structs = set()

  # ==========================================
  # Unboxed `var` Container Parameter Analysis
  # ==========================================

  @staticmethod
  def _is_mutable_container_var_param_type(t: Any) -> bool:
    """Returns True if *t* is always represented as a mutable heap object/table
    passed by reference (non-optional, non-proto `StructType`, `ArrayType`, or
    `MapType`).

    Soundness rationale:
    In both Lua (tables) and Python (objects/lists/dicts), containers are passed
    by reference. When a `var` parameter has a guaranteed mutable container type
    and its callee never reassigns the parameter binding itself (only mutating
    fields/elements in place), passing the container directly preserves exact
    pass-by-reference semantics while eliminating 1-element box allocations
    (`{val}` in Lua, `[val]` in Python) and write-back temps at every call site.
    Primitives, Strings, Enums, Optionals, Traits, Protos, and SmartRefs return
    False and retain the uniform boxed ABI.
    """
    from sapphire.semantics.types import ArrayType, MapType, StructType

    if isinstance(t, (ArrayType, MapType)):
      return True
    if isinstance(t, StructType):
      return not t.is_prototype
    return False

  @staticmethod
  def _scan_var_param_unsafe_uses(
    body: Any,
    candidate_names: set[str],
    *,
    allow_local_call_forwarding: bool = False,
  ) -> tuple[set[str], list[tuple[str, str, int, str | None]]]:
    """Scans *body* for uses that require boxing a `var` parameter.

    A candidate `var` parameter requires a reference box if it is:
    1. Directly reassigned (`p = ...` or `p += ...`).
    2. Explicitly moved (`move p`).
    3. Captured by a nested lambda or local function.
    4. Passed directly as an argument to another call's `var` slot (unless
       `allow_local_call_forwarding` is True, in which case local direct calls
       are returned as `(param_name, callee_name, arg_idx, arg_name)` edges for
       fixed-point resolution).
    """
    from sapphire.parser.ast import AssignmentNode, CallNode, MoveNode

    must_box: set[str] = set()
    fwd_edges: list[tuple[str, str, int, str | None]] = []
    if not candidate_names or body is None:
      return must_box, fwd_edges

    def _walk(node: Any, in_nested_fn: bool = False) -> None:
      if node is None:
        return
      if isinstance(node, (LambdaNode, FuncDeclNode)):
        _walk(node.body, in_nested_fn=True)
        return
      if (
        in_nested_fn
        and isinstance(node, IdentifierNode)
        and node.name in candidate_names
      ):
        must_box.add(node.name)
        return
      if isinstance(node, AssignmentNode):
        for target in node.targets:
          if (
            isinstance(target, IdentifierNode)
            and target.name in candidate_names
          ):
            must_box.add(target.name)
          else:
            _walk(target, in_nested_fn)
        _walk(node.exprs, in_nested_fn)
        return
      if isinstance(node, MoveNode):
        if node.name in candidate_names:
          must_box.add(node.name)
        return
      if isinstance(node, CallNode):
        _walk(node.callee, in_nested_fn)
        callee_name = (
          node.callee.name if isinstance(node.callee, IdentifierNode) else None
        )
        for idx, arg in enumerate(node.arguments):
          if (
            isinstance(arg.expr, IdentifierNode)
            and arg.expr.name in candidate_names
          ):
            if allow_local_call_forwarding and callee_name is not None:
              fwd_edges.append((arg.expr.name, callee_name, idx, arg.name))
            else:
              fwd_edges.append((arg.expr.name, "", idx, arg.name))
          _walk(arg.expr, in_nested_fn)
        return
      if isinstance(node, list):
        for item in node:
          _walk(item, in_nested_fn)
        return
      if isinstance(node, ASTNode):
        for k, v in node.iter_fields():
          if k.startswith("_"):
            continue
          if isinstance(v, (ASTNode, list)):
            _walk(v, in_nested_fn)

    _walk(body)
    return must_box, fwd_edges

  def _compute_unboxed_slots_for_method(self, method: Any) -> set[int]:
    """Deterministically computes unboxed `var` parameter slots (0-based,
    excluding `self`) for a non-trait, non-static `StructMethod`.

    Because `StructMethod` carries `method_type` and `ast_decl` across module
    imports, both the defining module and every importing call site compute the
    exact same slot set, guaranteeing 100% caller/callee ABI agreement.
    """
    from sapphire.code_gen.base_transpiler import is_coroutine_func

    cache_key = id(method)
    if cache_key in self._method_unboxed_slots_cache:
      return self._method_unboxed_slots_cache[cache_key]

    result: set[int] = set()
    self._method_unboxed_slots_cache[cache_key] = result
    if (
      method is None
      or getattr(method, "impl_trait_name", None) is not None
      or getattr(method, "is_trait_default", False)
      or getattr(method, "modifier", "") == "static"
    ):
      return result

    sig = getattr(method, "method_type", None)
    ast_decl = getattr(method, "ast_decl", None) or (
      getattr(sig, "ast_decl", None) if sig is not None else None
    )
    func = getattr(ast_decl, "func_decl", ast_decl)
    if not isinstance(func, FuncDeclNode) or func.body is None:
      return result
    if func.name == "__init__":
      return result
    if func.type_params or any(a.name == "export" for a in func.annotations):
      return result
    if is_coroutine_func(func):
      return result

    if sig is None:
      return result
    param_types = (
      list(sig.param_types[1:])
      if getattr(sig, "has_self", False)
      else list(sig.param_types)
    )
    non_self = [p for p in func.parameters if p.name != "self"]
    if len(non_self) != len(param_types):
      return result

    candidates: dict[str, int] = {}
    for idx, (p, pt) in enumerate(zip(non_self, param_types, strict=False)):
      if (
        self._is_var_param(p)
        and p.default_expr is None
        and self._is_mutable_container_var_param_type(pt)
      ):
        candidates[p.name] = idx
    if not candidates:
      return result

    must_box, fwd_edges = self._scan_var_param_unsafe_uses(
      func.body, set(candidates.keys()), allow_local_call_forwarding=False
    )
    # Conservatively box any method `var` parameter forwarded as a bare
    # identifier argument to another call so defining and importing modules
    # compute identical slot sets from the method AST alone.
    for pname, _, _, _ in fwd_edges:
      must_box.add(pname)

    for pname, idx in candidates.items():
      if pname not in must_box:
        result.add(idx)
    return result

  def _param_passed_to_any_var_slot(self, body: Any, pname: str) -> bool:
    """Returns True if identifier *pname* is passed into any `var` slot of any
    call in *body* (conservatively True when semantic CallResolution is absent).
    """
    from sapphire.parser.ast import CallNode

    found = False

    def _walk(node: Any) -> None:
      nonlocal found
      if found or node is None:
        return
      if isinstance(node, CallNode):
        c_res = self.get_call_resolution(node)
        eval_slots = c_res.eval_order_slots if c_res is not None else []
        for a_idx, arg in enumerate(node.arguments):
          if isinstance(arg.expr, IdentifierNode) and arg.expr.name == pname:
            if c_res is None:
              found = True
              return
            slot = eval_slots[a_idx] if a_idx < len(eval_slots) else a_idx
            if slot in c_res.var_param_slots:
              found = True
              return
          _walk(arg.expr)
        _walk(node.callee)
        return
      if isinstance(node, list):
        for item in node:
          _walk(item)
        return
      if isinstance(node, ASTNode):
        for k, v in node.iter_fields():
          if k.startswith("_"):
            continue
          if isinstance(v, (ASTNode, list)):
            _walk(v)

    _walk(body)
    return found

  def _get_method_unboxed_var_param_names(
    self, node: ImplMemberNode, struct_name: str
  ) -> set[str]:
    """Returns unboxed `var` param names for an `ImplMemberNode` definition."""
    if self.semantic_context is None:
      return set()
    st_t = self.semantic_context.symbol_table.lookup_type(struct_name)
    if st_t is None or not hasattr(st_t, "methods"):
      return set()
    method = st_t.methods.get(node.func_decl.name)
    if method is None:
      return set()
    unboxed_slots = self._compute_unboxed_slots_for_method(method)
    if not unboxed_slots:
      return set()
    non_self = [p for p in node.func_decl.parameters if p.name != "self"]
    return {
      non_self[idx].name
      for idx in unboxed_slots
      if idx < len(non_self)
    }

  def _collect_unboxed_var_params(self, program: ProgramNode) -> None:
    """Computes unboxed `var` parameter sets for module-private functions.

    Only module-private, non-`@export`, non-generic functions that are never
    referenced as first-class function values are eligible here so external
    importers and indirect function pointers always keep the uniform boxed ABI.
    """
    from sapphire.code_gen.base_transpiler import is_coroutine_func
    from sapphire.parser.ast import CallNode
    from sapphire.semantics.types import FunctionType

    if self.semantic_context is None:
      return

    exported_names: set[str] = set()
    if program.export_block:
      for spec in program.export_block.specifiers:
        if spec.module_prefix is None:
          exported_names.add(spec.symbol)

    indirect_refs: set[str] = set()
    call_callee_ids: set[int] = set()

    def _collect_callees(node: Any) -> None:
      if node is None:
        return
      if isinstance(node, CallNode) and isinstance(node.callee, IdentifierNode):
        call_callee_ids.add(id(node.callee))
      if isinstance(node, list):
        for item in node:
          _collect_callees(item)
      elif isinstance(node, ASTNode):
        for k, v in node.iter_fields():
          if k.startswith("_"):
            continue
          if isinstance(v, (ASTNode, list)):
            _collect_callees(v)

    def _collect_indirect(node: Any) -> None:
      if node is None:
        return
      if isinstance(node, IdentifierNode) and id(node) not in call_callee_ids:
        indirect_refs.add(node.name)
      if isinstance(node, list):
        for item in node:
          _collect_indirect(item)
      elif isinstance(node, ASTNode):
        for k, v in node.iter_fields():
          if k.startswith("_"):
            continue
          if isinstance(v, (ASTNode, list)):
            _collect_indirect(v)

    _collect_callees(program)
    _collect_indirect(program)

    func_decls_by_name: dict[str, FuncDeclNode] = {}
    candidates_by_func: dict[str, dict[str, int]] = {}
    must_box_by_func: dict[str, set[str]] = {}
    fwd_edges_by_func: dict[str, list[tuple[str, str, int, str | None]]] = {}

    for decl in program.declarations:
      if not isinstance(decl, FuncDeclNode) or decl.body is None:
        continue
      if (
        decl.type_params
        or decl.name in exported_names
        or decl.name in indirect_refs
        or any(a.name == "export" for a in decl.annotations)
        or is_coroutine_func(decl)
      ):
        continue
      sym = self.semantic_context.symbol_table.lookup(decl.name)
      if sym is None or not isinstance(sym.symbol_type, FunctionType):
        continue
      param_types = sym.symbol_type.param_types
      if len(decl.parameters) != len(param_types):
        continue
      cands: dict[str, int] = {}
      for idx, (p, pt) in enumerate(
        zip(decl.parameters, param_types, strict=False)
      ):
        if (
          self._is_var_param(p)
          and p.default_expr is None
          and self._is_mutable_container_var_param_type(pt)
        ):
          cands[p.name] = idx
      if not cands:
        continue
      func_decls_by_name[decl.name] = decl
      candidates_by_func[decl.name] = cands
      mb, edges = self._scan_var_param_unsafe_uses(
        decl.body, set(cands.keys()), allow_local_call_forwarding=True
      )
      must_box_by_func[decl.name] = mb
      fwd_edges_by_func[decl.name] = edges

    changed = True
    while changed:
      changed = False
      for fname, edges in fwd_edges_by_func.items():
        mb = must_box_by_func[fname]
        for pname, callee_name, arg_idx, arg_name in edges:
          if pname in mb:
            continue
          if callee_name in candidates_by_func:
            callee_cands = candidates_by_func[callee_name]
            callee_mb = must_box_by_func[callee_name]
            callee_decl = func_decls_by_name[callee_name]
            cp = None
            if arg_name is not None:
              for p in callee_decl.parameters:
                if p.name == arg_name:
                  cp = p
                  break
            elif arg_idx < len(callee_decl.parameters):
              cp = callee_decl.parameters[arg_idx]
            if (
              cp is not None
              and self._is_var_param(cp)
              and (cp.name not in callee_cands or cp.name in callee_mb)
            ):
              mb.add(pname)
              changed = True
          else:
            if self._param_passed_to_any_var_slot(
              func_decls_by_name[fname].body, pname
            ):
              mb.add(pname)
              changed = True

    for fname, decl in func_decls_by_name.items():
      cands = candidates_by_func[fname]
      mb = must_box_by_func[fname]
      unboxed_names = {p for p in cands if p not in mb}
      if unboxed_names:
        self._unboxed_var_params_by_decl[id(decl)] = unboxed_names
        self._local_unboxed_func_slots[fname] = {
          cands[p] for p in unboxed_names
        }

  def _get_boxed_var_param_slots(self, node: Any) -> set[int]:
    """Returns the subset of `call_res.var_param_slots` that require 1-element
    reference boxing for *node* (excluding `@export` callbacks and statically
    resolved unboxed container `var` slots).
    """
    from sapphire.parser.ast import MemberAccessNode
    from sapphire.semantics.types import OptionalType, StructType

    call_res = self.get_call_resolution(node)
    if not call_res or not call_res.var_param_slots:
      return set()
    if self._is_export_callee(node):
      return set()

    unboxed: set[int] = set()
    if isinstance(node.callee, IdentifierNode):
      unboxed = self._local_unboxed_func_slots.get(node.callee.name, set())
    elif isinstance(node.callee, MemberAccessNode):
      recv_t = call_res.receiver_type or self.get_inferred_type(
        node.callee.receiver
      )
      if isinstance(recv_t, OptionalType):
        recv_t = recv_t.base_type
      if isinstance(recv_t, StructType):
        method = recv_t.methods.get(node.callee.member)
        if method is not None:
          unboxed = self._compute_unboxed_slots_for_method(method)

    if not unboxed:
      return set(call_res.var_param_slots)
    return set(call_res.var_param_slots) - unboxed

  # ==========================================
  # Copyable Structs & Field Copy Classification
  # ==========================================

  def _collect_copyable_structs(self, program: ProgramNode) -> None:
    """Collects all non-proto, non-destructible structs without custom
    `__copy__` that have locally known flattened fields, enabling specialized
    field-wise copy helper generation (`Struct._copy` in Lua, `__copy__` in
    Python) instead of generic cycle-tracking `_sapphire_copy`.
    """
    self._copyable_structs = set(self._flat_value_structs)
    for decl in program.declarations:
      if (
        isinstance(decl, StructDeclNode)
        and not decl.type_params
        and not decl.is_prototype
        and decl.name not in self.structs_with_destructor
        and decl.name not in self.structs_with_custom_copy
      ):
        _flat_fields, all_local = self._get_flattened_struct_fields(decl)
        if all_local:
          self._copyable_structs.add(decl.name)

  def _classify_struct_copy_field(
    self, field_type: Any
  ) -> tuple[FieldCopyStrategy, Any | None, bool]:
    """Classifies how a single struct field should be copied in a synthesized
    struct copy helper.

    Returns `(strategy, nested_struct_type, is_optional)`:
    - `DIRECT`: immutable scalar/enum/string/SharedRef/WeakRef — copy reference.
    - `NESTED_STRUCT_COPY`: local copyable value struct (possibly optional).
    - `FLAT_ARRAY`: `[T]` of immutable non-Ref elements (shallow copy suffices).
    - `FLAT_MAP`: `[K: V]` of immutable non-Ref values (shallow copy suffices).
    - `DEEP_COPY`: `Ref<T>`, nested containers, prototypes, traits, etc.
    """
    from sapphire.semantics.types import (
      ArrayType,
      MapType,
      OptionalType,
      RefType,
      StructType,
    )

    is_opt = isinstance(field_type, OptionalType)
    inner = field_type
    while isinstance(inner, OptionalType):
      inner = inner.base_type

    if isinstance(inner, RefType):
      return (FieldCopyStrategy.DEEP_COPY, None, is_opt)
    if self._is_immutable_value_type(field_type):
      return (FieldCopyStrategy.DIRECT, None, is_opt)
    if (
      isinstance(inner, StructType)
      and not inner.is_prototype
      and not self._type_needs_destructor(inner)
      and inner.name in self._copyable_structs
      and self._is_local_struct_type(inner)
    ):
      return (FieldCopyStrategy.NESTED_STRUCT_COPY, inner, is_opt)
    if isinstance(inner, ArrayType):
      elem = inner.element_type
      while isinstance(elem, OptionalType):
        elem = elem.base_type
      if not isinstance(elem, RefType) and self._is_immutable_value_type(
        inner.element_type
      ):
        return (FieldCopyStrategy.FLAT_ARRAY, None, is_opt)
      return (FieldCopyStrategy.DEEP_COPY, None, is_opt)
    if isinstance(inner, MapType):
      val_t = inner.value_type
      while isinstance(val_t, OptionalType):
        val_t = val_t.base_type
      if not isinstance(val_t, RefType) and self._is_immutable_value_type(
        inner.value_type
      ):
        return (FieldCopyStrategy.FLAT_MAP, None, is_opt)
      return (FieldCopyStrategy.DEEP_COPY, None, is_opt)
    return (FieldCopyStrategy.DEEP_COPY, None, is_opt)

  # ==========================================
  # Module-Scope Lambda Hoisting Eligibility
  # ==========================================

  def _can_hoist_lambda(self, node: LambdaNode, *, is_coro: bool) -> bool:
    """Returns True when *node* is eligible for module-scope hoisting.

    Hoisting eliminates per-call closure allocations (`FNEW` in LuaJIT,
    `MAKE_FUNCTION` in CPython) for capture-free lambdas inside function and
    method bodies. Relies on `ClosureCaptures.has_local_captures` (`read`,
    `mutated`, and `value_reads`) as the single source of truth.
    """
    if is_coro or getattr(self, "dev_mode", False):
      return False
    if self._in_function_depth <= 0 or self.semantic_context is None:
      return False
    caps = self.semantic_context.closure_captures.get(node)
    if caps is None or caps.has_local_captures:
      return False
    return not self.semantic_context.stack_borrow_symbols.get(node)

  def _find_captured_shared_refs(self, node: LambdaNode) -> list[str]:
    """Returns sorted mangled names of immutable local `SharedRef<T>` or
    `SharedRef<T>?` bindings captured by *node* so codegen can implicitly
    retain (`.share()`) them at closure creation time per SPEC.md §Closures.
    """
    if self.semantic_context is None:
      return []
    caps = self.semantic_context.closure_captures.get(node)
    if caps is None or not caps.shared_ref_captures:
      return []
    param_names = {p.name for p in node.parameters}
    return [
      self._mangle_name(name)
      for name in sorted(caps.shared_ref_captures)
      if name not in param_names
    ]

  # ==========================================
  # Shared Statement-Lifting Plans
  # ==========================================

  def _plan_optional_extract(
    self, node: CallNode
  ) -> OptionalExtractPlan | None:
    """Produces a backend-agnostic lowering plan for `opt.extract()`.

    Centralizes receiver target classification (`IDENT`, `MEMBER`,
    `ARRAY_INDEX`, `MAP_INDEX`), member target resolution, and smart-pointer
    unwrapping so Python and Lua emitters stay aligned without sharing target
    syntax or introducing closure thunks.
    """
    from sapphire.semantics.types import (
      MapType,
      OptionalType,
      RefType,
      SharedRefType,
    )

    if not isinstance(node.callee, MemberAccessNode):
      return None
    recv = node.callee.receiver
    if isinstance(recv, IdentifierNode):
      return OptionalExtractPlan(kind=OptionalExtractKind.IDENT, receiver=recv)
    if isinstance(recv, MemberAccessNode):
      m_res = self.get_member_resolution(recv)
      member_name = (
        m_res.target_name
        if m_res is not None and m_res.target_name
        else self._mangle_name(recv.member)
      )
      return OptionalExtractPlan(
        kind=OptionalExtractKind.MEMBER,
        receiver=recv.receiver,
        member_name=member_name,
      )
    if isinstance(recv, IndexExprNode):
      cont_t = self.get_inferred_type(recv.array)
      while isinstance(cont_t, (OptionalType, RefType, SharedRefType)):
        cont_t = (
          cont_t.base_type
          if isinstance(cont_t, OptionalType)
          else cont_t.inner_type
        )
      kind = (
        OptionalExtractKind.MAP_INDEX
        if isinstance(cont_t, MapType)
        else OptionalExtractKind.ARRAY_INDEX
      )
      return OptionalExtractPlan(
        kind=kind,
        receiver=recv,
        container_expr=recv.array,
        index_expr=recv.index,
      )
    return None

  def _plan_map_get_or_insert(
    self, node: CallNode
  ) -> MapGetOrInsertPlan | None:
    """Produces a backend-agnostic lowering plan for `map.get_or_insert(...)`.

    Wraps `_resolve_map_get_or_insert_parts` in a typed descriptor so Python
    and Lua emitters share receiver/key/default/value-type unpacking while
    keeping target-specific lazy straight-line emission (zero LuaJIT `FNEW`).
    """
    parts = self._resolve_map_get_or_insert_parts(node)
    if parts is None:
      return None
    recv, key_expr, default_expr, val_t = parts
    return MapGetOrInsertPlan(
      receiver=recv,
      key_expr=key_expr,
      default_expr=default_expr,
      value_type=val_t,
    )

  # ==========================================
  # Definite-Assignment Analysis for `__init__`
  # ==========================================

  @staticmethod
  def _scan_self_reads(node: Any) -> tuple[bool, set[str]]:
    """Scans *node* for reads of `self.<field>` or bare `self`."""
    reads_whole_self = False
    read_fields: set[str] = set()

    def _walk(cur: Any) -> None:
      nonlocal reads_whole_self
      if cur is None or reads_whole_self:
        return
      if isinstance(cur, MemberAccessNode):
        if isinstance(cur.receiver, IdentifierNode) and (
          cur.receiver.name == "self"
        ):
          read_fields.add(cur.member)
          return
        _walk(cur.receiver)
        return
      if isinstance(cur, IdentifierNode):
        if cur.name == "self":
          reads_whole_self = True
        return
      if isinstance(cur, list):
        for item in cur:
          _walk(item)
        return
      if isinstance(cur, ASTNode):
        for k, v in cur.iter_fields():
          if k.startswith("_"):
            continue
          if isinstance(v, (ASTNode, list)):
            _walk(v)

    _walk(node)
    return reads_whole_self, read_fields

  @staticmethod
  def _is_pure_field_default(expr: Any) -> bool:
    """Returns True if a struct field default expression has no side effects."""
    from sapphire.parser.ast import (
      ArrayLiteralNode,
      LiteralNode,
      MapLiteralNode,
      StructInitializerNode,
      UnaryOpNode,
    )

    if expr is None:
      return True
    if isinstance(expr, LiteralNode):
      return True
    if isinstance(expr, UnaryOpNode):
      return BaseTranspilerLoweringMixin._is_pure_field_default(expr.expr)
    if isinstance(expr, ArrayLiteralNode):
      return all(
        BaseTranspilerLoweringMixin._is_pure_field_default(e)
        for e in expr.elements
      )
    if isinstance(expr, MapLiteralNode):
      return all(
        BaseTranspilerLoweringMixin._is_pure_field_default(entry.key)
        and BaseTranspilerLoweringMixin._is_pure_field_default(entry.value)
        for entry in expr.entries
      )
    if isinstance(expr, StructInitializerNode) and not expr.arena_expr:
      return all(
        BaseTranspilerLoweringMixin._is_pure_field_default(f.expr)
        for f in expr.fields
      )
    return False

  @classmethod
  def collect_definitely_assigned_init_fields(
    cls, init_func: FuncDeclNode, own_field_names: set[str]
  ) -> set[str]:
    """Returns own field names unconditionally overwritten in `__init__`
    before any read of that field or method call on `self`.

    Used by `Struct._new` to skip allocating throwaway default values (such as
    `{}`/`[]` collection tables) that `__init__` immediately replaces.
    """
    from sapphire.parser.ast import (
      AssignmentNode,
      BlockNode,
      ExprStmtNode,
      VarDeclNode,
    )

    if not own_field_names or not isinstance(init_func.body, BlockNode):
      return set()
    assigned: set[str] = set()
    blocked: set[str] = set()
    for stmt in init_func.body.statements:
      if isinstance(stmt, AssignmentNode) and stmt.op == "=":
        whole, rfields = cls._scan_self_reads(stmt.exprs)
        if whole:
          break
        blocked.update(rfields)
        saw_whole_in_target = False
        for target in stmt.targets:
          if (
            isinstance(target, MemberAccessNode)
            and isinstance(target.receiver, IdentifierNode)
            and target.receiver.name == "self"
          ):
            if (
              target.member in own_field_names
              and target.member not in blocked
            ):
              assigned.add(target.member)
          else:
            t_whole, t_fields = cls._scan_self_reads(target)
            if t_whole:
              saw_whole_in_target = True
              break
            blocked.update(t_fields)
        if saw_whole_in_target:
          break
      elif isinstance(stmt, VarDeclNode):
        whole, rfields = cls._scan_self_reads(stmt.exprs)
        if whole:
          break
        blocked.update(rfields)
      elif isinstance(stmt, ExprStmtNode):
        # Allow pure precondition statements (e.g., `assert(n > 0)`) that do
        # not touch `self`; stop on any method call or read through `self`.
        whole, rfields = cls._scan_self_reads(stmt.expr)
        if whole or rfields:
          break
      else:
        break
    return assigned
