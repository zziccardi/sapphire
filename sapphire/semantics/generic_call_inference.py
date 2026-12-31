"""Generic function call type-argument inference and unification.

When a call to a generic function omits explicit `<T, ...>` type arguments,
this module speculatively inspects the argument expressions, unifies them
against the generic parameter types, synthesizes corresponding AST
`TypeNode`s, and triggers monomorphization.
"""

from __future__ import annotations

from typing import Any

from sapphire.parser.ast import (
  ArrayTypeNode,
  BasicTypeNode,
  CallNode,
  FunctionTypeNode,
  IdentifierNode,
  MapTypeNode,
  MemberAccessNode,
  OptionalTypeNode,
  TypeNode,
)
from sapphire.semantics.symbol_table import (
  ArrayType,
  CoroutineType,
  EnumType,
  FunctionSymbol,
  FunctionType,
  GenericTypeParameter,
  MapType,
  ModuleSymbol,
  NoneType,
  OptionalType,
  RefType,
  SharedRefType,
  StructType,
  Symbol,
  TraitType,
  Type,
  WeakRefType,
  is_void_type,
)


def unify_generic_type(
  checker: Any,
  param_t: Type,
  arg_t: Type,
  inferred_map: dict[str, Type],
) -> None:
  """Recursively unifies generic type parameters in *param_t* against *arg_t*.
  """
  if isinstance(param_t, GenericTypeParameter):
    if param_t.name not in inferred_map:
      inferred_map[param_t.name] = arg_t
    else:
      widened = checker._widen_types(inferred_map[param_t.name], arg_t)
      if widened is not None:
        inferred_map[param_t.name] = widened
    return
  # Auto-dereference `Ref`/`SharedRef` arguments when the parameter expects the
  # unwrapped generic type `T` rather than a matching reference wrapper.
  if isinstance(arg_t, (RefType, SharedRefType)) and not isinstance(
    param_t, (RefType, SharedRefType)
  ):
    unify_generic_type(checker, param_t, arg_t.inner_type, inferred_map)
    return

  match (param_t, arg_t):
    case (OptionalType(), OptionalType()):
      unify_generic_type(
        checker, param_t.base_type, arg_t.base_type, inferred_map
      )
    case (OptionalType(), _) if not isinstance(arg_t, NoneType):
      unify_generic_type(checker, param_t.base_type, arg_t, inferred_map)
    case (ArrayType(), ArrayType()) if not isinstance(
      arg_t.element_type, NoneType
    ):
      unify_generic_type(
        checker, param_t.element_type, arg_t.element_type, inferred_map
      )
    case (MapType(), MapType()):
      if not isinstance(arg_t.key_type, NoneType):
        unify_generic_type(
          checker, param_t.key_type, arg_t.key_type, inferred_map
        )
      if not isinstance(arg_t.value_type, NoneType):
        unify_generic_type(
          checker, param_t.value_type, arg_t.value_type, inferred_map
        )
    case (RefType(), RefType()) | (SharedRefType(), SharedRefType()) | (
      WeakRefType(),
      WeakRefType(),
    ):
      unify_generic_type(
        checker, param_t.inner_type, arg_t.inner_type, inferred_map
      )
    case (CoroutineType(), CoroutineType()) if not isinstance(
      arg_t.yield_type, NoneType
    ):
      unify_generic_type(
        checker, param_t.yield_type, arg_t.yield_type, inferred_map
      )
    case (StructType(), StructType()) | (TraitType(), TraitType()):
      p_base = param_t.generic_base or param_t
      a_base = arg_t.generic_base or arg_t
      if p_base == a_base and param_t.type_args and arg_t.type_args:
        for p_sub, a_sub in zip(
          param_t.type_args, arg_t.type_args, strict=False
        ):
          unify_generic_type(checker, p_sub, a_sub, inferred_map)
    case (FunctionType(), FunctionType()):
      for p_sub, a_sub in zip(
        param_t.param_types, arg_t.param_types, strict=False
      ):
        unify_generic_type(checker, p_sub, a_sub, inferred_map)
      unify_generic_type(
        checker, param_t.return_type, arg_t.return_type, inferred_map
      )


def type_to_type_node(checker: Any, t: Type) -> TypeNode:
  """Converts a resolved semantic Type into a structured AST TypeNode."""
  match t:
    case OptionalType():
      return OptionalTypeNode(type_to_type_node(checker, t.base_type))
    case ArrayType():
      elem_node = type_to_type_node(checker, t.element_type)
      size = t.size if t.is_fixed_size else None
      return ArrayTypeNode(elem_node, size=size)
    case MapType():
      return MapTypeNode(
        type_to_type_node(checker, t.key_type),
        type_to_type_node(checker, t.value_type),
      )
    case FunctionType():
      return FunctionTypeNode(
        [type_to_type_node(checker, p) for p in t.param_types],
        [type_to_type_node(checker, r) for r in t.return_types],
      )
    case RefType():
      return BasicTypeNode(
        "Ref", type_args=[type_to_type_node(checker, t.inner_type)]
      )
    case SharedRefType():
      return BasicTypeNode(
        "SharedRef", type_args=[type_to_type_node(checker, t.inner_type)]
      )
    case WeakRefType():
      return BasicTypeNode(
        "WeakRef", type_args=[type_to_type_node(checker, t.inner_type)]
      )
    case CoroutineType():
      t_args = (
        []
        if isinstance(t.yield_type, NoneType)
        else [type_to_type_node(checker, t.yield_type)]
      )
      return BasicTypeNode("Coroutine", type_args=t_args)
    case NoneType():
      return BasicTypeNode("void")
    case TraitType() | StructType() | EnumType():
      if checker.symbol_table.lookup_type(t.name) is t:
        return BasicTypeNode(t.name)
      # Find an imported module alias exporting this exact type object.
      root_scope = checker.symbol_table.current_scope
      while root_scope.parent:
        root_scope = root_scope.parent
      for mod_name, sym in root_scope.symbols.items():
        if isinstance(sym, ModuleSymbol):
          for exp_name, exp_val in sym.exports.items():
            if exp_val is t or (
              isinstance(exp_val, Symbol) and exp_val.symbol_type is t
            ):
              return BasicTypeNode(f"{mod_name}.{exp_name}")
      return BasicTypeNode(t.name)
    case _:
      return BasicTypeNode(str(t))


def _infer_generic_call_args(
  checker: Any,
  node: CallNode,
  sym: FunctionSymbol,
) -> tuple[list[TypeNode], list[Type]] | None:
  """Speculatively visits call arguments to infer omitted generic type params.

  Snapshots move state and diagnostics so speculative visits do not double-move
  arguments or leak duplicate diagnostics before the real call check runs.
  """
  inferred_map: dict[str, Type] = {}
  fn_type = sym.symbol_type
  assert isinstance(fn_type, FunctionType)
  param_names = fn_type.param_names or []
  saved_moved = set(checker.moved_symbols)
  saved_errors_len = len(checker.errors)
  saved_diags_len = len(checker.diagnostics)
  try:
    for idx, arg in enumerate(node.arguments):
      if arg.name:
        param_idx = (
          param_names.index(arg.name) if arg.name in param_names else None
        )
      else:
        param_idx = idx
      if param_idx is not None and param_idx < len(fn_type.param_types):
        param_t = fn_type.param_types[param_idx]
        arg_t = checker.visit(arg.expr)
        unify_generic_type(checker, param_t, arg_t, inferred_map)
  finally:
    checker._restore_moved_symbols(saved_moved)
    del checker.errors[saved_errors_len:]
    del checker.diagnostics[saved_diags_len:]

  type_arg_nodes: list[TypeNode] = []
  resolved_type_args: list[Type] = []
  for p_name in sym.type_params:
    if p_name not in inferred_map:
      checker.error(
        f"Cannot infer generic type parameter '{p_name}' for '{sym.name}'; "
        "specify explicit type arguments.",
        node=node,
      )
      return None
    inf_t = inferred_map[p_name]
    if isinstance(inf_t, NoneType):
      checker.error(
        f"Cannot infer generic type parameter '{p_name}' for '{sym.name}' "
        "from 'none'; specify explicit type arguments.",
        node=node,
      )
      return None
    if is_void_type(inf_t):
      checker.error(
        f"Cannot infer generic type parameter '{p_name}' for '{sym.name}' "
        "as 'void'.",
        node=node,
      )
      return None
    resolved_type_args.append(inf_t)
    type_arg_nodes.append(type_to_type_node(checker, inf_t))
  return type_arg_nodes, resolved_type_args


def try_monomorphize_generic_call(checker: Any, node: CallNode) -> None:
  """Resolves and monomorphizes calls to generic functions when applicable."""
  sym = None
  mod_sym = None
  if isinstance(node.callee, IdentifierNode):
    sym = checker.symbol_table.lookup(node.callee.name)
  elif isinstance(node.callee, MemberAccessNode) and isinstance(
    node.callee.receiver, IdentifierNode
  ):
    mod_sym = checker.symbol_table.lookup(node.callee.receiver.name)
    if isinstance(mod_sym, ModuleSymbol):
      sym = mod_sym.lookup_export(node.callee.member)

  if not (sym and isinstance(sym, FunctionSymbol) and sym.type_params):
    if (
      sym
      and isinstance(sym, FunctionSymbol)
      and node.type_args
      and sym.name not in ("Ref", "SharedRef", "WeakRef")
    ):
      checker.error(
        f"Function '{sym.name}' is not generic and does not accept "
        "type arguments.",
        node=node,
      )
    return

  if node.type_args:
    resolved_type_args = [checker._resolve_type_node(t) for t in node.type_args]
    type_arg_nodes = node.type_args
  else:
    inferred = _infer_generic_call_args(checker, node, sym)
    if inferred is None:
      return
    type_arg_nodes, resolved_type_args = inferred

  mangled_name = checker._monomorphize_function(
    sym, type_arg_nodes, resolved_type_args
  )
  if isinstance(node.callee, IdentifierNode):
    node.callee.name = mangled_name
  elif isinstance(node.callee, MemberAccessNode):
    node.callee.member = mangled_name
  if isinstance(mod_sym, ModuleSymbol):
    mono_sym = checker.symbol_table.lookup(mangled_name)
    if mono_sym:
      mod_sym.exports[mangled_name] = mono_sym
