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
