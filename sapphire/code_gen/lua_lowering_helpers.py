"""Pure Lua 5.1 / LuaJIT 2.1 lowering classification helpers.

Kept outside `LuaTranspiler` mixins so individual emitters stay compact and
within the class base-count and module line-count guardrails.
"""

from __future__ import annotations

from typing import Any, Literal

SmartRefUnwrapKind = Literal["shared_ref", "ref", "generic"]


def classify_smart_ref_unwrap(expr_type: Any) -> SmartRefUnwrapKind | None:
  """Classifies how to unwrap a smart-ref receiver without runtime loops.

  Returns:
    - `"shared_ref"` for single-layer `SharedRef<T>` where `T` cannot itself be
      another smart-ref or CoW proxy (lowered to loop-free
      `_SP_RT._unwrap_shared_ref`).
    - `"ref"` for single-layer `Ref<T>` where `T` cannot itself be another
      smart-ref or CoW proxy (lowered to loop-free `_SP_RT._unwrap_ref`).
    - `"generic"` for nested smart-ref wrappers (e.g. `Ref<SharedRef<T>>`),
      which still require `_SP_RT._unwrap_read`.
    - `None` when *expr_type* is not a `Ref<T>` or `SharedRef<T>` (after
      stripping a single outer `OptionalType`).
  """
  from sapphire.semantics.types import (
    OptionalType,
    RefType,
    SharedRefType,
    StructType,
    TraitType,
  )

  unwrapped = expr_type
  if isinstance(unwrapped, OptionalType):
    unwrapped = unwrapped.base_type
  if not isinstance(unwrapped, (RefType, SharedRefType)):
    return None
  inner = unwrapped.inner_type
  if isinstance(inner, OptionalType):
    inner = inner.base_type
  # Nested smart refs or arena/proto-capable payloads may require multi-hop
  # unwrapping; fall back to `_unwrap_read` for those rare cases.
  if isinstance(inner, (RefType, SharedRefType)):
    return "generic"
  if isinstance(inner, StructType) and inner.is_prototype:
    return "generic"
  if isinstance(inner, TraitType) and inner.is_arena_safe:
    return "generic"
  return "shared_ref" if isinstance(unwrapped, SharedRefType) else "ref"


def smart_ref_unwrap_prefix(kind: SmartRefUnwrapKind) -> str:
  """Returns the Lua runtime call prefix for a classified smart-ref unwrap."""
  if kind == "shared_ref":
    return "_SP_RT._unwrap_shared_ref("
  if kind == "ref":
    return "_SP_RT._unwrap_ref("
  return "_SP_RT._unwrap_read("


def expr_may_be_proxied(transpiler: Any, expr: Any) -> bool:
  """Returns False when *expr* is statically guaranteed not to be a CoW proxy
  or smart-ref wrapper at runtime.

  Soundness rationale:
  Function parameters (even typed as `[T]` or `[K: V]`) may receive a nested
  CoW proxy projected from a cloned `proto` instance (e.g., `f(cloned.items)`),
  so parameters conservatively return True. Local containers tracked in
  `_plain_local_containers`, fresh literals / non-proto struct initializers,
  primitives, and non-optional non-proto fields chained off guaranteed
  non-proxied plain structs can never be CoW proxies or smart-ref wrappers.
  """
  from sapphire.parser.ast import (
    ArrayLiteralNode,
    LiteralNode,
    MapLiteralNode,
    MemberAccessNode,
    StructInitializerNode,
  )
  from sapphire.semantics.types import (
    OptionalType,
    PrimitiveType,
    RefType,
    SharedRefType,
    StringType,
    StructType,
    TraitType,
    WeakRefType,
  )

  if expr is None:
    return True
  if isinstance(expr, (LiteralNode, ArrayLiteralNode, MapLiteralNode)):
    return False
  # Only locals proven to hold a fresh local container (not parameters, proto
  # clones, or borrowed projections) are guaranteed unproxied.
  if transpiler._is_plain_local_var(expr):
    return False
  expr_t = transpiler.get_inferred_type(expr)
  if isinstance(expr_t, (PrimitiveType, StringType)):
    return False
  if isinstance(expr, StructInitializerNode) and not expr.arena_expr:
    return not (isinstance(expr_t, StructType) and not expr_t.is_prototype)
  if isinstance(expr, MemberAccessNode) and not expr.is_optional:
    if expr_t is None or isinstance(
      expr_t, (OptionalType, RefType, SharedRefType, WeakRefType)
    ):
      return True
    if isinstance(expr_t, StructType) and expr_t.is_prototype:
      return True
    if isinstance(expr_t, TraitType) and expr_t.is_arena_safe:
      return True
    recv_t = transpiler.get_inferred_type(expr.receiver)
    if isinstance(recv_t, StructType) and not recv_t.is_prototype:
      return expr_may_be_proxied(transpiler, expr.receiver)
  return True


def get_local_proto_static_class(
  transpiler: Any, receiver: Any
) -> str | None:
  """Returns the Lua class symbol for static method dispatch on a local `proto`.

  Because `proto` delegation in Sapphire is strictly data-only, concrete
  `proto` method calls can dispatch directly to `ProtoType.method(recv, ...)`
  without traversing `_PROTO_MT.__index` (`__shadow__` -> `__proto__` ->
  `_K_CLASS`).
  """
  from sapphire.semantics.types import StructType

  recv_t = transpiler.get_inferred_type(receiver)
  if (
    isinstance(recv_t, StructType)
    and recv_t.is_prototype
    and transpiler._is_local_struct_type(recv_t)
    and recv_t.name in transpiler.known_structs
  ):
    return str(transpiler._lua_mod_sym(recv_t.name))
  return None


def find_ro_proto_leaf_chain(
  transpiler: Any, node: Any
) -> tuple[Any, str, list[str]] | None:
  """Detects an immediate read-only scalar/enum field chain rooted at a `proto`.

  Returns `(proto_receiver, proto_field_name, trailing_field_names)` when:
  - *node* evaluates to an immutable scalar (`int`/`float`/`bool`/`String`/
    `enum`), so no intermediate nested table can escape or be mutated through
    the result (preserving soundness even under `proto` handle aliasing).
  - The member chain traverses a concrete `proto` `StructType` receiver
    followed by zero or more non-optional plain `struct` field hops.
  """
  from sapphire.parser.ast import MemberAccessNode
  from sapphire.semantics.types import (
    EnumType,
    PrimitiveType,
    StringType,
    StructType,
  )

  if transpiler._emitting_assign_lhs:
    return None
  leaf_t = transpiler.get_inferred_type(node)
  if not isinstance(leaf_t, (PrimitiveType, StringType, EnumType)):
    return None

  # Walk non-optional MemberAccessNode hops back to the first `proto` receiver.
  hops: list[tuple[Any, str]] = []
  curr: Any = node
  while isinstance(curr, MemberAccessNode):
    if transpiler._is_optional_member(curr):
      return None
    if curr.member in ("__proto__", "__shadow__"):
      return None
    m_res = transpiler.get_member_resolution(curr)
    m_name = (
      m_res.target_name
      if m_res is not None and m_res.target_name
      else transpiler._mangle_name(curr.member)
    )
    recv_t = transpiler.get_inferred_type(curr.receiver)
    if isinstance(recv_t, StructType) and recv_t.is_prototype:
      # Require a nested struct hop (len(hops) > 0) so we specifically avoid
      # `_create_cow_proxy` table allocation, OR direct proto scalar field read
      # to bypass `_PROTO_MT.__index` overhead.
      trailing = [name for _, name in reversed(hops)]
      return curr.receiver, m_name, trailing
    if not (isinstance(recv_t, StructType) and not recv_t.is_prototype):
      return None
    hops.append((curr, m_name))
    curr = curr.receiver
  return None


_READONLY_COLLECTION_METHODS = frozenset({
  "size",
  "empty",
  "contains",
  "get",
  "first",
  "last",
  "join",
  "slice",
})


def is_compile_time_const_expr(node: Any, transpiler: Any) -> bool:
  """Returns True if *node* evaluates purely from compile-time constants."""
  from sapphire.parser.ast import (
    ArrayLiteralNode,
    LiteralNode,
    MapLiteralNode,
    MemberAccessNode,
    StructInitializerNode,
    UnaryOpNode,
  )
  from sapphire.semantics.types import EnumType, StructType

  if node is None:
    return False
  if isinstance(node, LiteralNode):
    return True
  if isinstance(node, UnaryOpNode):
    return node.op in ("-", "+", "!") and is_compile_time_const_expr(
      node.expr, transpiler
    )
  if isinstance(node, MemberAccessNode) and not node.is_optional:
    return isinstance(transpiler.get_inferred_type(node), EnumType)
  if isinstance(node, ArrayLiteralNode):
    return all(
      is_compile_time_const_expr(e, transpiler) for e in node.elements
    )
  if isinstance(node, MapLiteralNode):
    return all(
      is_compile_time_const_expr(entry.key, transpiler)
      and is_compile_time_const_expr(entry.value, transpiler)
      for entry in node.entries
    )
  if isinstance(node, StructInitializerNode) and not node.arena_expr:
    st_t = transpiler.get_inferred_type(node)
    if not isinstance(st_t, StructType) or st_t.is_prototype:
      return False
    if transpiler._type_needs_destructor(st_t) or st_t.has_custom_copy:
      return False
    if "__init__" in st_t.methods:
      return False
    plan = transpiler.get_struct_init_plan(node)
    if plan is not None and plan.requires_eval_order_temps:
      return False
    return all(
      is_compile_time_const_expr(f.expr, transpiler) for f in node.fields
    )
  return False


def is_compile_time_const_container_literal(
  node: Any, transpiler: Any
) -> bool:
  """Returns True if *node* is a non-empty constant array/map/struct literal."""
  from sapphire.parser.ast import (
    ArrayLiteralNode,
    MapLiteralNode,
    StructInitializerNode,
  )

  if isinstance(node, ArrayLiteralNode):
    return bool(node.elements) and is_compile_time_const_expr(node, transpiler)
  if isinstance(node, MapLiteralNode):
    return bool(node.entries) and is_compile_time_const_expr(node, transpiler)
  if isinstance(node, StructInitializerNode):
    return is_compile_time_const_expr(node, transpiler)
  return False


def _find_const_literal_candidates(
  body: Any, transpiler: Any
) -> tuple[set[int], dict[str, int], set[str]]:
  """Collects read-only `for` literal IDs and candidate local `let` bindings."""
  from sapphire.parser.ast import (
    ASTNode,
    ForNode,
    FuncDeclNode,
    LambdaNode,
    VarDeclNode,
  )

  hoistable: set[int] = set()
  candidates: dict[str, int] = {}
  disqualified: set[str] = set()

  def _walk(node: Any, in_nested_fn: bool = False) -> None:
    if node is None:
      return
    if isinstance(node, (LambdaNode, FuncDeclNode)):
      _walk(node.body, in_nested_fn=True)
      return
    if (
      isinstance(node, ForNode)
      and not node.is_mutable
      and is_compile_time_const_container_literal(node.iterable, transpiler)
    ):
      hoistable.add(id(node.iterable))
    if (
      not in_nested_fn
      and isinstance(node, VarDeclNode)
      and not node.is_mutable
      and len(node.names) == 1
      and len(node.exprs) == 1
    ):
      name = node.names[0]
      if name in candidates:
        disqualified.add(name)
      elif is_compile_time_const_container_literal(node.exprs[0], transpiler):
        candidates[name] = id(node.exprs[0])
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
  return hoistable, candidates, disqualified


def _check_const_call_uses(
  node: Any,
  transpiler: Any,
  check_fn: Any,
) -> None:
  """Validates receiver and argument uses of candidate constants in a call."""
  from sapphire.parser.ast import MemberAccessNode
  from sapphire.semantics.types import FunctionType

  callee = node.callee
  if isinstance(callee, MemberAccessNode):
    m_res = transpiler.get_member_resolution(callee)
    callee_t = transpiler.get_inferred_type(callee)
    is_self_mut = bool(
      isinstance(callee_t, FunctionType)
      and callee_t.param_mutabilities
      and callee_t.param_mutabilities[0]
    )
    is_ro_method = callee.member in _READONLY_COLLECTION_METHODS or (
      isinstance(callee_t, FunctionType)
      and callee_t.has_self
      and not is_self_mut
      and not callee_t.extern_name
    )
    if m_res is not None and m_res.is_static_method:
      is_ro_method = False
    check_fn(callee.receiver, safe_ident=is_ro_method)
  else:
    check_fn(callee, safe_ident=False)

  callee_t = transpiler.get_inferred_type(callee)
  c_res = transpiler.get_call_resolution(node)
  can_borrow_args = isinstance(callee_t, FunctionType) and not (
    callee_t.extern_name
  )
  offset = (
    1
    if (
      can_borrow_args
      and isinstance(callee_t, FunctionType)
      and callee_t.has_self
      and isinstance(callee, MemberAccessNode)
    )
    else 0
  )
  eval_slots = c_res.eval_order_slots if c_res is not None else []
  for idx, arg in enumerate(node.arguments):
    slot = eval_slots[idx] if idx < len(eval_slots) else idx
    p_idx = slot + offset
    is_ro_param = False
    if can_borrow_args and isinstance(callee_t, FunctionType):
      mut_list = callee_t.param_mutabilities or []
      move_list = callee_t.param_moves or []
      is_mut = mut_list[p_idx] if p_idx < len(mut_list) else True
      is_mv = move_list[p_idx] if p_idx < len(move_list) else True
      is_ro_param = not is_mut and not is_mv
    check_fn(arg.expr, safe_ident=is_ro_param)


def _scan_const_candidate_uses(
  body: Any,
  transpiler: Any,
  candidates: dict[str, int],
  disqualified: set[str],
) -> None:
  """Disqualifies any candidate `let` constant used in a mutating or escaping
  context.
  """
  from sapphire.parser.ast import (
    AssignmentNode,
    ASTNode,
    CallNode,
    CopyNode,
    ForNode,
    FuncDeclNode,
    IdentifierNode,
    IndexExprNode,
    LambdaNode,
    MemberAccessNode,
  )
  from sapphire.semantics.types import EnumType, PrimitiveType, StringType

  def _walk(node: Any, *, safe_ident: bool = False) -> None:
    if node is None:
      return
    if isinstance(node, IdentifierNode):
      if node.name in candidates and not safe_ident:
        disqualified.add(node.name)
      return
    if isinstance(node, CopyNode):
      # Explicit `copy x` duplicates the constant before any mutation.
      _walk(node.expr, safe_ident=True)
      return
    if isinstance(node, AssignmentNode):
      _walk(node.targets, safe_ident=False)
      _walk(node.exprs, safe_ident=False)
      return
    if isinstance(node, (LambdaNode, FuncDeclNode)):
      _walk(node.body, safe_ident=False)
      return
    if isinstance(node, ForNode):
      _walk(node.iterable, safe_ident=not node.is_mutable)
      _walk(node.block, safe_ident=False)
      return
    if isinstance(node, IndexExprNode):
      _walk(node.array, safe_ident=True)
      _walk(node.index, safe_ident=False)
      return
    if isinstance(node, MemberAccessNode):
      mem_t = transpiler.get_inferred_type(node)
      is_ro_leaf = isinstance(mem_t, (PrimitiveType, StringType, EnumType))
      _walk(node.receiver, safe_ident=safe_ident or is_ro_leaf)
      return
    if isinstance(node, CallNode):
      _check_const_call_uses(node, transpiler, _walk)
      return
    if isinstance(node, list):
      for item in node:
        _walk(item, safe_ident=False)
      return
    if isinstance(node, ASTNode):
      for k, v in node.iter_fields():
        if k.startswith("_"):
          continue
        if isinstance(v, (ASTNode, list)):
          _walk(v, safe_ident=False)

  _walk(body)


def collect_hoistable_const_literals(body: Any, transpiler: Any) -> set[int]:
  """Collects AST node IDs of constant container literals inside *body* that
  can be safely hoisted to module-level constants `_sp_const_<N>`.
  """
  if body is None:
    return set()
  hoistable, candidates, disqualified = _find_const_literal_candidates(
    body, transpiler
  )
  if not candidates:
    return hoistable
  _scan_const_candidate_uses(body, transpiler, candidates, disqualified)
  for name, init_id in candidates.items():
    if name not in disqualified:
      hoistable.add(init_id)
  return hoistable
