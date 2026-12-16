"""AST type-parameter substitution and collision-free generic name mangling.

Extracted from `sapphire/semantics/generics_checker.py` so monomorphization
orchestration stays concise and readable.
"""

from __future__ import annotations

import copy
import hashlib
import os
from dataclasses import fields as dataclass_fields
from pathlib import Path
from typing import Any

from sapphire.parser.ast import (
  ArrayTypeNode,
  ASTNode,
  BasicTypeNode,
  FunctionTypeNode,
  MapTypeNode,
  OptionalTypeNode,
  TypeNode,
)
from sapphire.semantics.symbol_table import (
  ArrayType,
  CoroutineType,
  EnumType,
  FunctionType,
  MapType,
  NoneType,
  OptionalType,
  RefType,
  SharedRefType,
  StructType,
  TraitType,
  Type,
  WeakRefType,
)


def substitute_ast(node: Any, param_map: dict[str, TypeNode]) -> Any:
  """Recursively replaces generic parameter identifiers with concrete TypeNodes
  in an AST snippet.
  """
  if node is None:
    return None
  if isinstance(node, BasicTypeNode):
    if node.name in param_map:
      return copy.deepcopy(param_map[node.name])
    if node.type_args:
      new_args = [substitute_ast(t, param_map) for t in node.type_args]
      new_node = copy.deepcopy(node)
      new_node.type_args = new_args
      return new_node
    return copy.deepcopy(node)
  if isinstance(node, list):
    return [substitute_ast(item, param_map) for item in node]
  if isinstance(node, ASTNode):
    new_node = copy.copy(node)
    for f in dataclass_fields(node):
      v = getattr(node, f.name)
      if isinstance(v, (ASTNode, list)):
        setattr(new_node, f.name, substitute_ast(v, param_map))
      else:
        setattr(new_node, f.name, v)
    return new_node
  return copy.deepcopy(node)


def module_hash(defining_module: str | None) -> str | None:
  """Returns a short deterministic hash for non-main defining modules."""
  if not defining_module or defining_module == "__main__":
    return None
  norm = (
    str(Path(defining_module).resolve())
    if (os.sep in defining_module or defining_module.endswith(".sp"))
    else defining_module
  )
  return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:8]


def canonical_type_key(type_obj: Type) -> str:
  """Produces an unambiguous canonical structural key for hashing."""
  match type_obj:
    case OptionalType():
      return f"opt({canonical_type_key(type_obj.base_type)})"
    case ArrayType():
      elem_k = canonical_type_key(type_obj.element_type)
      if type_obj.is_fixed_size and type_obj.size is not None:
        return f"farr({type_obj.size},{elem_k})"
      return f"arr({elem_k})"
    case MapType():
      k_k = canonical_type_key(type_obj.key_type)
      v_k = canonical_type_key(type_obj.value_type)
      return f"map({k_k},{v_k})"
    case RefType() | SharedRefType() | WeakRefType():
      inner_k = canonical_type_key(type_obj.inner_type)
      return f"{type(type_obj).__name__}({inner_k})"
    case CoroutineType():
      y_k = (
        "void"
        if isinstance(type_obj.yield_type, NoneType)
        else canonical_type_key(type_obj.yield_type)
      )
      return f"coro({y_k})"
    case FunctionType():
      muts = type_obj.param_mutabilities or [False] * len(type_obj.param_types)
      p_keys = ",".join(
        f"{'var:' if m else ''}{canonical_type_key(p)}"
        for p, m in zip(type_obj.param_types, muts, strict=False)
      )
      r_keys = ",".join(canonical_type_key(r) for r in type_obj.return_types)
      return f"fn([{p_keys}]->[{r_keys}])"
    case TraitType():
      mod_h = module_hash(type_obj.defining_module) or ""
      args_k = ",".join(canonical_type_key(a) for a in type_obj.type_args)
      return f"trait({mod_h}:{len(type_obj.name)}:{type_obj.name}<{args_k}>)"
    case StructType() | EnumType():
      mod_h = module_hash(type_obj.defining_module) or ""
      kind = "struct" if isinstance(type_obj, StructType) else "enum"
      return f"{kind}({mod_h}:{len(type_obj.name)}:{type_obj.name})"
    case _:
      raw = str(type_obj)
      return f"prim({len(raw)}:{raw})"


def _sanitize_ident(raw: str, fallback: str) -> str:
  clean = "".join(c if c.isalnum() else "_" for c in raw)
  return "_".join(filter(None, clean.split("_"))) or fallback


def mangle_type_name(type_obj: Type) -> str:
  """Recursively converts a semantic Type into a clean, collision-free
  identifier component.
  """
  match type_obj:
    case OptionalType():
      return f"Opt_{mangle_type_name(type_obj.base_type)}"
    case ArrayType():
      elem_m = mangle_type_name(type_obj.element_type)
      if type_obj.is_fixed_size and type_obj.size is not None:
        return f"FixedArr_{type_obj.size}_{elem_m}"
      return f"Arr_{elem_m}"
    case MapType():
      key_m = mangle_type_name(type_obj.key_type)
      val_m = mangle_type_name(type_obj.value_type)
      base = f"Map_{key_m}_{val_m}"
      if "_" in key_m or "_" in val_m:
        h = hashlib.sha256(
          canonical_type_key(type_obj).encode("utf-8")
        ).hexdigest()[:8]
        return f"{base}_h{h}"
      return base
    case RefType():
      return f"Ref_{mangle_type_name(type_obj.inner_type)}"
    case SharedRefType():
      return f"SharedRef_{mangle_type_name(type_obj.inner_type)}"
    case WeakRefType():
      return f"WeakRef_{mangle_type_name(type_obj.inner_type)}"
    case CoroutineType():
      if isinstance(type_obj.yield_type, NoneType):
        return "Coroutine_void"
      return f"Coroutine_{mangle_type_name(type_obj.yield_type)}"
    case FunctionType():
      muts = type_obj.param_mutabilities or [False] * len(type_obj.param_types)
      p_parts = [
        (
          f"var_{mangle_type_name(t)}"
          if is_m
          else mangle_type_name(t)
        )
        for t, is_m in zip(type_obj.param_types, muts, strict=False)
      ]
      r_parts = [mangle_type_name(t) for t in type_obj.return_types]
      base = f"Fn_{'_'.join(p_parts)}_to_{'_'.join(r_parts) or 'void'}"
      if (len(p_parts) > 1 and any("_" in p for p in p_parts)) or (
        len(r_parts) > 1 and any("_" in r for r in r_parts)
      ):
        h = hashlib.sha256(
          canonical_type_key(type_obj).encode("utf-8")
        ).hexdigest()[:8]
        return f"{base}_h{h}"
      return base
    case TraitType():
      clean = _sanitize_ident(type_obj.name, "trait")
      if type_obj.type_args:
        clean = mangle_generic_name(clean, type_obj.type_args)
      mod_h = module_hash(type_obj.defining_module)
      return f"m{mod_h}_{clean}" if mod_h else clean
    case StructType() | EnumType():
      clean = _sanitize_ident(type_obj.name, "type")
      mod_h = module_hash(type_obj.defining_module)
      return f"m{mod_h}_{clean}" if mod_h else clean
    case _:
      return _sanitize_ident(str(type_obj), "type")


def mangle_generic_name(base_name: str, resolved_type_args: list[Type]) -> str:
  """Combines a generic declaration name with mangled type arguments.

  Preserves readable names like ``Pair__String_int`` when arguments contain no
  underscores, and appends a short canonical hash whenever multiple arguments
  could collide on underscore boundaries (e.g. ``Pair<A_B, C>`` vs
  ``Pair<A, B_C>``).
  """
  arg_names = [mangle_type_name(t) for t in resolved_type_args]
  mangled = f"{base_name}__{'_'.join(arg_names)}"
  if len(arg_names) > 1 and any("_" in a for a in arg_names):
    sig = ",".join(canonical_type_key(t) for t in resolved_type_args)
    sig_hash = hashlib.sha256(sig.encode("utf-8")).hexdigest()[:8]
    return f"{mangled}_h{sig_hash}"
  return mangled


def prepare_cross_module_type_args(
  def_root: Any, resolved_type_args: list[Type]
) -> tuple[list[TypeNode], list[str]]:
  """Builds AST TypeNodes for *resolved_type_args* in *def_root*.

  Recursively injects every nominal type (including those nested inside arrays,
  maps, optionals, refs, coroutines, functions, and generic traits) under a
  unique non-shadowing alias in *def_root.types* whenever *def_root* does not
  already map that exact type by name.
  """
  injected_types: list[str] = []
  alias_by_type_id: dict[int, str] = {}

  def _convert(t: Type) -> TypeNode:
    match t:
      case OptionalType():
        return OptionalTypeNode(_convert(t.base_type))
      case ArrayType():
        size = t.size if t.is_fixed_size else None
        return ArrayTypeNode(_convert(t.element_type), size=size)
      case MapType():
        return MapTypeNode(_convert(t.key_type), _convert(t.value_type))
      case RefType():
        return BasicTypeNode("Ref", type_args=[_convert(t.inner_type)])
      case SharedRefType():
        return BasicTypeNode("SharedRef", type_args=[_convert(t.inner_type)])
      case WeakRefType():
        return BasicTypeNode("WeakRef", type_args=[_convert(t.inner_type)])
      case CoroutineType():
        yield_node: TypeNode = (
          BasicTypeNode("void")
          if isinstance(t.yield_type, NoneType)
          else _convert(t.yield_type)
        )
        return BasicTypeNode("Coroutine", type_args=[yield_node])
      case FunctionType():
        p_nodes = [_convert(p) for p in t.param_types]
        r_nodes: list[TypeNode] = [_convert(r) for r in t.return_types]
        if not r_nodes:
          r_nodes = [BasicTypeNode("void")]
        return FunctionTypeNode(p_nodes, r_nodes)
      case StructType() | EnumType() | TraitType():
        if not (isinstance(t, TraitType) and t.type_args) and "." not in t.name:
          existing = def_root.lookup_type(t.name)
          if existing is t or (existing is not None and existing == t):
            return BasicTypeNode(t.name)
        cached = alias_by_type_id.get(id(t))
        if cached is not None:
          return BasicTypeNode(cached)
        base_alias = f"__sp_xm_{mangle_type_name(t)}"
        alias = base_alias
        if alias in def_root.types and def_root.types[alias] != t:
          alias = f"{base_alias}_{id(t)}"
        if alias not in def_root.types:
          def_root.define_type(alias, t)
          injected_types.append(alias)
        alias_by_type_id[id(t)] = alias
        return BasicTypeNode(alias)
      case _:
        return BasicTypeNode(str(t))

  return [_convert(t) for t in resolved_type_args], injected_types
