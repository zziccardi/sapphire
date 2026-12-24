"""AST-to-MIR lowerer for Sapphire (Phases 1A-2A: scalars, structs & modules).

Lowers type-checked Sapphire `ProgramNode` + `SemanticContext` (plus any
transitively imported user modules from `TypeChecker._imported_module_sessions`)
into a verified `MirProgram`. Covers:

- Scalars (`int`, `float`, `bool`, `void`), integer-backed `enum`s, and
  `MultiReturn` return values
- Module-level `let`/`var` globals (compile-time folded or initialized via
  synthesized `__sapphire_init_globals`) and static `let` struct constants
- Structs, inline C-ABI layouts, inheritance/delegation, qualified ancestor
  dispatch (`Parent.method(self, ...)`), monomorphized generics, `impl` &
  concrete `impl Trait for Struct` methods, `copy`, and cross-module imports
- Control flow (`if`/`else`, `while`, `for i in range(...)`, `match`),
  named/default arguments, and `assert(cond[, msg])`
"""

from __future__ import annotations

from contextlib import suppress
from pathlib import Path
from typing import Any, override

from antlr4 import CommonTokenStream, InputStream

from sapphire.common.errors import SapphireSyntaxError
from sapphire.parser.ast import (
  ASTNode,
  EnumDeclNode,
  FuncDeclNode,
  ImplBlockNode,
  ProgramNode,
  StructDeclNode,
  TraitDeclNode,
  VarDeclNode,
)
from sapphire.parser.ast_builder import ASTBuilder
from sapphire.parser.error_listener import CustomErrorListener
from sapphire.parser.gen.SapphireLexer import SapphireLexer
from sapphire.parser.gen.SapphireParser import SapphireParser
from sapphire.semantics.semantic_context import SemanticContext
from sapphire.semantics.symbol_table import VariableSymbol
from sapphire.semantics.type_checker import SemanticError, TypeChecker
from sapphire.semantics.types import ArenaType as SemaArenaType
from sapphire.semantics.types import ArrayType as SemaArrayType
from sapphire.semantics.types import CoroutineType as SemaCoroutineType
from sapphire.semantics.types import EnumType as SemaEnumType
from sapphire.semantics.types import FunctionType as SemaFunctionType
from sapphire.semantics.types import MapType as SemaMapType
from sapphire.semantics.types import MultiReturnType as SemaMultiReturnType
from sapphire.semantics.types import NoneType as SemaNoneType
from sapphire.semantics.types import OptionalType as SemaOptionalType
from sapphire.semantics.types import PrimitiveType as SemaPrimitiveType
from sapphire.semantics.types import RangeType as SemaRangeType
from sapphire.semantics.types import RefType as SemaRefType
from sapphire.semantics.types import SharedRefType as SemaSharedRefType
from sapphire.semantics.types import StringType as SemaStringType
from sapphire.semantics.types import StructType as SemaStructType
from sapphire.semantics.types import TraitType as SemaTraitType
from sapphire.semantics.types import Type as SemaType
from sapphire.semantics.types import WeakRefType as SemaWeakRefType

from .lowerer_arenas import _MirArenasLoweringMixin
from .lowerer_calls import _MirCallsLoweringMixin
from .lowerer_closures import _MirClosuresLoweringMixin
from .lowerer_collections import _MirCollectionsLoweringMixin
from .lowerer_coroutines import _MirCoroutinesLoweringMixin
from .lowerer_expr import _MirExprLoweringMixin
from .lowerer_hofs import _MirHofsLoweringMixin
from .lowerer_maps import _MirMapsLoweringMixin
from .lowerer_match import _MirMatchLoweringMixin
from .lowerer_optionals import _MirOptionalsLoweringMixin
from .lowerer_refs import _MirRefsLoweringMixin
from .lowerer_state import (
  MirLoweringError,
  _collect_ast_names,
  _FuncEntry,
  _FunctionBuilder,
  _make_span,
  _ModuleSession,
  _StructInfo,
  _TraitInfo,
  _TypeInterner,
)
from .lowerer_stdlib import _MirStdlibLoweringMixin
from .lowerer_stmt import _MirStmtLoweringMixin
from .lowerer_strings import _MirStringsLoweringMixin
from .lowerer_structs import _is_stdlib_file, _MirStructsLoweringMixin, _qualify
from .lowerer_traits import _MirTraitsLoweringMixin
from .schema import (
  AggregateRvalue,
  ArenaType,
  ArrayType,
  AssignStmt,
  BorrowType,
  CastRvalue,
  ConstOperand,
  ConstValue,
  CopyOperand,
  CoroutineFunc,
  CoroutineType,
  DestructorFunc,
  EnumDef,
  EnumType,
  EnumVariantDef,
  FixedArrayType,
  FloatConst,
  FloatType,
  FuncId,
  FunctionType,
  GlobalId,
  IntConst,
  IntType,
  Lvalue,
  MapType,
  MirFunction,
  MirGlobal,
  MirProgram,
  MirSpan,
  MirTypeDef,
  MoveOperand,
  MultiReturnType,
  NoneConst,
  NormalFunc,
  Operand,
  OptionalAggregate,
  OptionalType,
  ProtoType,
  RangeType,
  RefType,
  ReturnTerm,
  SharedRefType,
  StringConst,
  StringType,
  StructDef,
  StructType,
  TestFunc,
  TraitDef,
  TraitUnionType,
  TypeDefId,
  TypeId,
  UnreachableTerm,
  UseRvalue,
  VoidType,
  WeakRefType,
)


def _collect_sema_type_names(sema_type: SemaType | None, out: set[str]) -> None:
  """Collects struct, enum, and trait names reachable from *sema_type*."""
  if isinstance(sema_type, (SemaStructType, SemaEnumType)):
    out.add(sema_type.name)
    if isinstance(sema_type, SemaStructType):
      for parent in sema_type.parent_types:
        _collect_sema_type_names(parent, out)
  elif isinstance(sema_type, SemaTraitType):
    out.add(sema_type.name)
    for impl_st in sema_type.implementors:
      _collect_sema_type_names(impl_st, out)
  elif isinstance(sema_type, SemaCoroutineType):
    _collect_sema_type_names(sema_type.yield_type, out)
  elif isinstance(sema_type, SemaOptionalType):
    _collect_sema_type_names(sema_type.base_type, out)
  elif isinstance(sema_type, (SemaRefType, SemaSharedRefType, SemaWeakRefType)):
    _collect_sema_type_names(sema_type.inner_type, out)
  elif isinstance(sema_type, SemaArrayType):
    _collect_sema_type_names(sema_type.element_type, out)
  elif isinstance(sema_type, SemaMapType):
    _collect_sema_type_names(sema_type.key_type, out)
    _collect_sema_type_names(sema_type.value_type, out)
  elif isinstance(sema_type, SemaMultiReturnType):
    for sub in sema_type.types:
      _collect_sema_type_names(sub, out)
  elif isinstance(sema_type, SemaFunctionType):
    for param in sema_type.param_types:
      _collect_sema_type_names(param, out)
    _collect_sema_type_names(sema_type.return_type, out)


def _collect_ctx_type_names(
  node: Any, ctx: SemanticContext, out: set[str]
) -> None:
  """Collects semantic type names recorded on AST nodes under *node*."""
  if isinstance(node, ASTNode):
    _collect_sema_type_names(ctx.get_type(node), out)
    for _fname, val in node.iter_fields():
      _collect_ctx_type_names(val, ctx, out)
  elif isinstance(node, (list, tuple)):
    for item in node:
      _collect_ctx_type_names(item, ctx, out)


class _MirLowerer(
  _MirStructsLoweringMixin,
  _MirCallsLoweringMixin,
  _MirTraitsLoweringMixin,
  _MirHofsLoweringMixin,
  _MirCoroutinesLoweringMixin,
  _MirClosuresLoweringMixin,
  _MirRefsLoweringMixin,
  _MirArenasLoweringMixin,
  _MirCollectionsLoweringMixin,
  _MirMapsLoweringMixin,
  _MirStdlibLoweringMixin,
  _MirStringsLoweringMixin,
  _MirOptionalsLoweringMixin,
  _MirMatchLoweringMixin,
  _MirStmtLoweringMixin,
  _MirExprLoweringMixin,
):
  """Lowers a type-checked Sapphire `ProgramNode` into a `MirProgram`."""

  def __init__(
    self,
    program: ProgramNode,
    ctx: SemanticContext,
    *,
    source_file: str,
    only_functions: set[str] | None = None,
    imported_sessions: dict[str, tuple[ProgramNode, str, Any]] | None = None,
  ) -> None:
    self._program = program
    self._ctx = ctx
    self._source_file = source_file
    self._only_functions = only_functions
    self._current_module_key = ""

    self._sessions: dict[str, _ModuleSession] = {}
    self._path_to_module_key: dict[str, str] = {}
    self._init_module_sessions(program, ctx, source_file, imported_sessions)

    self._interner = _TypeInterner()
    self._type_defs: list[MirTypeDef] = []
    self._enum_defs: dict[
      tuple[str, str], tuple[TypeDefId, dict[str, int]]
    ] = {}
    self._struct_by_key: dict[tuple[str, str], _StructInfo] = {}
    self._struct_by_def_id: dict[TypeDefId, _StructInfo] = {}
    self._trait_by_key: dict[tuple[str, str], _TraitInfo] = {}
    self._trait_by_def_id: dict[TypeDefId, _TraitInfo] = {}
    self._trait_param_specs: dict[
      tuple[FuncId, tuple[tuple[str, TypeDefId], ...]], _FuncEntry
    ] = {}
    self._globals: list[MirGlobal] = []
    self._global_by_key: dict[
      tuple[str, str], tuple[GlobalId, TypeId, bool]
    ] = {}
    self._const_global_values: dict[tuple[str, str], ConstValue] = {}
    self._type_aliases: set[tuple[str, str]] = set()
    self._runtime_global_inits: list[tuple[GlobalId, TypeId, ASTNode, str]] = []
    self._func_entries: list[_FuncEntry] = []
    self._func_by_key: dict[tuple[str, str], _FuncEntry] = {}
    self._closure_counter: int = 0

  def _init_module_sessions(
    self,
    program: ProgramNode,
    ctx: SemanticContext,
    source_file: str,
    imported_sessions: dict[str, tuple[ProgramNode, str, Any]] | None,
  ) -> None:
    root_session = _ModuleSession(
      key="", file_path=source_file, program=program, ctx=ctx
    )
    self._sessions[""] = root_session
    self._path_to_module_key[source_file] = ""
    with suppress(OSError):
      self._path_to_module_key[str(Path(source_file).resolve())] = ""
    if not imported_sessions:
      return
    used_keys: set[str] = {""}
    for mod_path, (mod_ast, _src, sub_checker) in imported_sessions.items():
      if _is_stdlib_file(mod_path):
        continue
      base_key = Path(mod_path).stem or "mod"
      key = base_key
      suffix = 1
      while key in used_keys:
        key = f"{base_key}_{suffix}"
        suffix += 1
      used_keys.add(key)
      self._sessions[key] = _ModuleSession(
        key=key, file_path=mod_path, program=mod_ast, ctx=sub_checker.context
      )
      self._path_to_module_key[mod_path] = key
      with suppress(OSError):
        self._path_to_module_key[str(Path(mod_path).resolve())] = key

  @override
  def _span(self, node: ASTNode | None) -> MirSpan:
    return _make_span(node, self._source_file)

  @override
  def _error(
    self, message: str, node: ASTNode | None = None
  ) -> MirLoweringError:
    loc = ""
    if node is not None and node.start_line is not None:
      loc = f"{self._source_file}:{node.start_line}:{node.start_column or 0}: "
    return MirLoweringError(f"{loc}{message}")

  def _index_root_declarations(
    self,
  ) -> tuple[
    dict[str, FuncDeclNode],
    dict[str, StructDeclNode],
    dict[str, list[ImplBlockNode]],
    dict[str, VarDeclNode],
    dict[str, TraitDeclNode],
  ]:
    decl_funcs: dict[str, FuncDeclNode] = {}
    decl_structs: dict[str, StructDeclNode] = {}
    decl_impls: dict[str, list[ImplBlockNode]] = {}
    decl_globals: dict[str, VarDeclNode] = {}
    decl_traits: dict[str, TraitDeclNode] = {}
    for decl in self._program.declarations:
      if isinstance(decl, FuncDeclNode) and not decl.type_params:
        decl_funcs[decl.name] = decl
      elif isinstance(decl, StructDeclNode) and not decl.type_params:
        decl_structs[decl.name] = decl
      elif isinstance(decl, ImplBlockNode) and not decl.type_params:
        decl_impls.setdefault(decl.struct_name, []).append(decl)
      elif isinstance(decl, VarDeclNode):
        for gname in decl.names:
          decl_globals[gname] = decl
      elif isinstance(decl, TraitDeclNode) and not decl.type_params:
        decl_traits[decl.name] = decl
    return decl_funcs, decl_structs, decl_impls, decl_globals, decl_traits

  def _compute_reachable_names(self) -> set[str] | None:
    if self._only_functions is None:
      return None
    decl_funcs, decl_structs, decl_impls, decl_globals, decl_traits = (
      self._index_root_declarations()
    )
    missing = self._only_functions - set(decl_funcs.keys())
    if missing:
      names = ", ".join(sorted(missing))
      raise MirLoweringError(f"Requested function(s) not found: {names}")

    reachable: set[str] = set()
    worklist = list(self._only_functions)
    while worklist:
      name = worklist.pop()
      if name in reachable:
        continue
      reachable.add(name)
      refs: set[str] = set()
      if name in decl_funcs:
        _collect_ast_names(decl_funcs[name], refs)
        _collect_ctx_type_names(decl_funcs[name], self._ctx, refs)
      if name in decl_structs:
        sdecl = decl_structs[name]
        _collect_ast_names(sdecl, refs)
        _collect_ctx_type_names(sdecl, self._ctx, refs)
        for cfield in self._ctx.canonical_struct_fields.get(sdecl, ()):
          _collect_ast_names(cfield, refs)
          _collect_ctx_type_names(cfield, self._ctx, refs)
        for impl in decl_impls.get(name, ()):
          _collect_ast_names(impl, refs)
          _collect_ctx_type_names(impl, self._ctx, refs)
      if name in decl_traits:
        tdecl = decl_traits[name]
        _collect_ast_names(tdecl, refs)
        _collect_ctx_type_names(tdecl, self._ctx, refs)
        tsym = self._ctx.symbol_table.lookup(name)
        if tsym is not None and isinstance(tsym.symbol_type, SemaTraitType):
          for impl_st in tsym.symbol_type.implementors:
            refs.add(impl_st.name)
      if name in decl_globals:
        _collect_ast_names(decl_globals[name], refs)
        _collect_ctx_type_names(decl_globals[name], self._ctx, refs)
      worklist.extend(ref for ref in refs if ref not in reachable)
    return reachable

  def _intern_primitive_type(self, name: str) -> TypeId | None:
    """Maps a primitive semantic type name to its interned `TypeId`."""
    prim_map = {
      "int": self._interner.int_id,
      "float": self._interner.float_id,
      "bool": self._interner.bool_id,
      "void": self._interner.void_id,
      "none": self._interner.void_id,
    }
    return prim_map.get(name)

  @override
  def _intern_sema_type(
    self, sema_type: SemaType | None, node: ASTNode | None = None
  ) -> TypeId:
    if sema_type is None or isinstance(sema_type, SemaNoneType):
      return self._interner.void_id
    if isinstance(sema_type, SemaPrimitiveType):
      prim_tid = self._intern_primitive_type(sema_type.name)
      if prim_tid is not None:
        return prim_tid
    if isinstance(sema_type, SemaStringType):
      return self._interner.string_id()
    if isinstance(sema_type, SemaEnumType):
      entry = self._lookup_enum_entry(sema_type.name, sema_type.defining_module)
      if entry is None:
        raise self._error(f"Unregistered enum type '{sema_type.name}'", node)
      return self._interner.intern(EnumType(def_id=entry[0]))
    if isinstance(sema_type, SemaStructType):
      return self._lookup_struct_info(sema_type, node).type_id
    if isinstance(sema_type, SemaTraitType):
      return self._ensure_trait_info(sema_type, node).type_id
    if isinstance(sema_type, SemaCoroutineType):
      return self._intern_coroutine_type(sema_type, node)
    return self._intern_composite_sema_type(sema_type, node)

  def _intern_composite_sema_type(
    self, sema_type: SemaType, node: ASTNode | None
  ) -> TypeId:
    if isinstance(sema_type, SemaArrayType):
      elem_tid = self._intern_sema_type(sema_type.element_type, node)
      if sema_type.is_fixed_size and sema_type.size is not None:
        return self._interner.intern(
          FixedArrayType(elem=elem_tid, length=sema_type.size)
        )
      return self._interner.intern(ArrayType(elem=elem_tid))
    if isinstance(sema_type, SemaMapType):
      key_tid = self._intern_sema_type(sema_type.key_type, node)
      val_tid = self._intern_sema_type(sema_type.value_type, node)
      return self._interner.intern(MapType(key=key_tid, value=val_tid))
    if isinstance(sema_type, SemaOptionalType):
      inner_tid = self._intern_sema_type(sema_type.base_type, node)
      return self._interner.intern(OptionalType(inner=inner_tid))
    if isinstance(sema_type, SemaRefType):
      inner_tid = self._intern_sema_type(sema_type.inner_type, node)
      return self._interner.intern(RefType(inner=inner_tid))
    if isinstance(sema_type, SemaSharedRefType):
      inner_tid = self._intern_sema_type(sema_type.inner_type, node)
      return self._interner.intern(SharedRefType(inner=inner_tid))
    if isinstance(sema_type, SemaArenaType):
      return self._interner.intern(ArenaType())
    if isinstance(sema_type, SemaRangeType):
      return self._interner.intern(RangeType())
    if isinstance(sema_type, SemaWeakRefType):
      inner_tid = self._intern_sema_type(sema_type.inner_type, node)
      return self._interner.intern(WeakRefType(inner=inner_tid))
    if isinstance(sema_type, SemaMultiReturnType):
      sub_ids = tuple(
        self._intern_sema_type(sub, node) for sub in sema_type.types
      )
      return self._interner.intern(MultiReturnType(types=sub_ids))
    if isinstance(sema_type, SemaFunctionType):
      return self._intern_function_type(sema_type, node)
    raise self._error(
      f"Type '{sema_type}' is not supported in Phase 6B MIR lowering", node
    )

  @override
  def _intern_type_node(self, type_node: ASTNode) -> TypeId:
    """Resolves an explicit AST `TypeNode` annotation (e.g. `int?`)."""
    recorded = self._ctx.get_type(type_node)
    if recorded is not None:
      return self._intern_sema_type(recorded, type_node)
    raise self._error(
      f"Could not resolve type annotation '{type(type_node).__name__}'",
      type_node,
    )

  def _register_enum_decl(
    self,
    decl: EnumDeclNode,
    module_key: str,
    reachable: set[str] | None,
  ) -> None:
    if (
      module_key == "" and reachable is not None and decl.name not in reachable
    ):
      return
    sema_sym = self._ctx.symbol_table.lookup(decl.name)
    sema_enum = sema_sym.symbol_type if sema_sym is not None else None
    is_string_backed = (
      isinstance(sema_enum, SemaEnumType) and sema_enum.value_type == "String"
    ) or any(isinstance(m.value, str) for m in decl.members)
    variants: list[EnumVariantDef] = []
    variant_idx_map: dict[str, int] = {}
    next_int = 0
    for idx, member in enumerate(decl.members):
      if is_string_backed:
        str_val = (
          member.value if isinstance(member.value, str) else member.name
        )
        variants.append(
          EnumVariantDef(name=member.name, value=StringConst(str_val))
        )
      else:
        val = member.value if isinstance(member.value, int) else next_int
        next_int = val + 1
        variants.append(EnumVariantDef(name=member.name, value=IntConst(val)))
      variant_idx_map[member.name] = idx
    def_id = len(self._type_defs)
    self._type_defs.append(
      MirTypeDef(
        id=def_id,
        name=_qualify(module_key, decl.name),
        kind=EnumDef(
          is_string_backed=is_string_backed, variants=tuple(variants)
        ),
      )
    )
    self._enum_defs[(module_key, decl.name)] = (def_id, variant_idx_map)

  def _register_global_decl(
    self,
    decl: VarDeclNode,
    module_key: str,
    reachable: set[str] | None,
  ) -> None:
    for idx, gname in enumerate(decl.names):
      if module_key == "" and reachable is not None and gname not in reachable:
        continue
      sym = self._ctx.symbol_table.lookup(gname)
      if isinstance(sym, VariableSymbol) and sym.is_type_alias:
        self._type_aliases.add((module_key, gname))
        continue
      sema_t = sym.symbol_type if sym is not None else None
      tid = self._intern_sema_type(sema_t, decl)
      init_expr = decl.exprs[idx] if idx < len(decl.exprs) else None
      init_const: ConstValue | None = None
      if init_expr is not None:
        init_const = self._try_eval_const_expr(init_expr, tid)
      gid = len(self._globals)
      self._globals.append(
        MirGlobal(
          id=gid,
          name=_qualify(module_key, gname),
          type_id=tid,
          mutable=decl.is_mutable,
          initializer=init_const,
          span=self._span(decl),
        )
      )
      self._global_by_key[(module_key, gname)] = (gid, tid, decl.is_mutable)
      if init_const is not None and not decl.is_mutable:
        self._const_global_values[(module_key, gname)] = init_const
      elif init_expr is not None and init_const is None:
        self._runtime_global_inits.append((gid, tid, init_expr, module_key))

  def _register_func_decl(
    self,
    decl: FuncDeclNode,
    module_key: str,
    reachable: set[str] | None,
  ) -> None:
    if decl.type_params:
      return
    if (
      module_key == "" and reachable is not None and decl.name not in reachable
    ):
      return
    for ann in decl.annotations:
      if ann.name not in ("test", "export"):
        raise self._error(
          f"Annotation '@{ann.name}' on '{decl.name}' is not supported "
          "in Phase 6A",
          decl,
        )
    sym = self._ctx.symbol_table.lookup(decl.name)
    sema_fn = sym.symbol_type if sym is not None else None
    if not isinstance(sema_fn, SemaFunctionType):
      raise self._error(
        f"Missing resolved signature for function '{decl.name}'", decl
      )
    is_test = module_key == "" and any(
      ann.name == "test" for ann in decl.annotations
    )
    is_coro = isinstance(sema_fn.return_type, SemaCoroutineType)
    fid = len(self._func_entries)
    entry = _FuncEntry(
      func_id=fid,
      mir_name=_qualify(module_key, decl.name),
      decl=decl,
      sema_fn=sema_fn,
      module_key=module_key,
      is_test=is_test,
      is_coroutine=is_coro,
    )
    self._func_entries.append(entry)
    self._func_by_key[(module_key, decl.name)] = entry

  def _register_declarations(self, reachable: set[str] | None) -> None:
    # Order imported modules before root so cross-module types and constants
    # are registered before the root module references them.
    ordered_keys = [k for k in self._sessions if k != ""] + [""]

    # Pass 1a: enums, trait shells, and struct/proto shells across all modules.
    for mod_key in ordered_keys:
      with self._in_module(mod_key):
        for decl in self._sessions[mod_key].program.declarations:
          if isinstance(decl, EnumDeclNode):
            self._register_enum_decl(decl, mod_key, reachable)
          elif isinstance(decl, TraitDeclNode):
            self._register_trait_shell(decl, mod_key, reachable)
          elif isinstance(decl, StructDeclNode):
            self._register_struct_shell(decl, mod_key, reachable)

    # Pass 1b: populate canonical flattened struct fields and static constants.
    for info in list(self._struct_by_key.values()):
      self._populate_struct_fields(info)

    # Pass 1c: module globals, free functions, and impl block methods.
    for mod_key in ordered_keys:
      with self._in_module(mod_key):
        for decl in self._sessions[mod_key].program.declarations:
          if isinstance(decl, (EnumDeclNode, StructDeclNode, TraitDeclNode)):
            continue
          if isinstance(decl, VarDeclNode):
            self._register_global_decl(decl, mod_key, reachable)
          elif isinstance(decl, FuncDeclNode):
            self._register_func_decl(decl, mod_key, reachable)
          elif isinstance(decl, ImplBlockNode):
            self._register_impl_block(decl, mod_key)
          elif reachable is None:
            raise self._error(
              f"Declaration '{type(decl).__name__}' is not supported "
              "in Phase 6B",
              decl,
            )
    self._finalize_struct_destructors()
    self._finalize_traits()
    self._register_test_suite_wrappers()

  @override
  def _type_needs_drop(self, tid: TypeId) -> bool:
    """Returns True when values of *tid* require deterministic RAII teardown."""
    return self._type_needs_drop_seen(tid, set())

  def _type_needs_drop_seen(self, tid: TypeId, seen: set[TypeId]) -> bool:
    if tid in seen:
      return False
    seen.add(tid)
    mir_t = self._interner.get(tid)
    if isinstance(
      mir_t,
      (
        StringType,
        ArrayType,
        MapType,
        FunctionType,
        CoroutineType,
        RefType,
        SharedRefType,
        WeakRefType,
        ArenaType,
      ),
    ):
      return True
    if isinstance(mir_t, OptionalType):
      return self._type_needs_drop_seen(mir_t.inner, seen)
    if isinstance(mir_t, FixedArrayType):
      return self._type_needs_drop_seen(mir_t.elem, seen)
    if isinstance(mir_t, StructType):
      td = self._type_defs[mir_t.def_id]
      if isinstance(td.kind, StructDef):
        if td.kind.destructor is not None or td.kind.parent_destructors:
          return True
        return any(
          self._type_needs_drop_seen(f.type_id, seen) for f in td.kind.fields
        )
    if isinstance(mir_t, TraitUnionType):
      td = self._type_defs[mir_t.def_id]
      if isinstance(td.kind, TraitDef):
        for impl_def_id in td.kind.implementors:
          impl_info = self._struct_by_def_id.get(impl_def_id)
          if impl_info is not None and self._type_needs_drop_seen(
            impl_info.type_id, seen
          ):
            return True
    return False

  @override
  def _type_has_unique_ownership(self, tid: TypeId) -> bool:
    """True when shallow-copying *tid* would alias unique RAII/Ref handles."""
    return self._type_has_unique_seen(tid, set())

  def _type_has_unique_seen(self, tid: TypeId, seen: set[TypeId]) -> bool:
    if tid in seen:
      return False
    seen.add(tid)
    mir_t = self._interner.get(tid)
    if isinstance(mir_t, (RefType, ArenaType, CoroutineType)):
      return True
    if isinstance(mir_t, OptionalType):
      return self._type_has_unique_seen(mir_t.inner, seen)
    if isinstance(mir_t, FixedArrayType):
      return self._type_has_unique_seen(mir_t.elem, seen)
    if isinstance(mir_t, StructType):
      td = self._type_defs[mir_t.def_id]
      if isinstance(td.kind, StructDef):
        if td.kind.destructor is not None or td.kind.parent_destructors:
          return True
        return any(
          self._type_has_unique_seen(f.type_id, seen) for f in td.kind.fields
        )
    if isinstance(mir_t, TraitUnionType):
      td = self._type_defs[mir_t.def_id]
      if isinstance(td.kind, TraitDef):
        return any(
          (info := self._struct_by_def_id.get(impl_id)) is not None
          and self._type_has_unique_seen(info.type_id, seen)
          for impl_id in td.kind.implementors
        )
    return False

  @override
  def _param_passed_by_borrow(self, tid: TypeId) -> bool:
    """Returns True when an immutable parameter of *tid* uses `borrow T`."""
    mir_t = self._interner.get(tid)
    return isinstance(
      mir_t, (StructType, FixedArrayType, TraitUnionType, CoroutineType)
    ) or self._type_needs_drop(tid)

  @override
  def _coerce_operand(
    self,
    fb: _FunctionBuilder,
    op: Operand,
    actual_tid: TypeId,
    expected_tid: TypeId | None,
    span: MirSpan,
  ) -> tuple[Operand, TypeId]:
    if expected_tid is None or actual_tid == expected_tid:
      return op, actual_tid
    actual_t = self._interner.get(actual_tid)
    expected_t = self._interner.get(expected_tid)
    if isinstance(expected_t, TraitUnionType) and isinstance(
      actual_t, (StructType, ProtoType)
    ):
      return self._coerce_to_trait_union(
        fb, op, actual_t, expected_tid, expected_t, span
      )
    if isinstance(actual_t, FixedArrayType) and isinstance(
      expected_t, ArrayType
    ):
      # Assigning or passing a stack `[T; N]` where dynamic `[T]` is expected
      # allocates an independent CoW `SpArray` retaining any RC elements.
      fixed_b = self._borrow_operand(fb, op, actual_tid, span)
      return self._emit_intrinsic_call(
        fb, "Array.from_fixed", (fixed_b,), expected_tid, None, span
      )
    if isinstance(expected_t, OptionalType):
      if isinstance(op, ConstOperand) and isinstance(op.value, NoneConst):
        return ConstOperand(NoneConst(), expected_tid), expected_tid
      # Distinguish `T? -> T??` wrapping (`actual_tid == expected_t.inner`, e.g.
      # `Some(none)`) from inner-type coercion (`Circle? -> Describable?`).
      if isinstance(actual_t, OptionalType) and actual_tid != expected_t.inner:
        return self._coerce_optional_to_optional(
          fb, op, actual_tid, actual_t, expected_tid, expected_t, span
        )
      inner_op, _ = self._coerce_operand(
        fb, op, actual_tid, expected_t.inner, span
      )
      # Track drop-bearing optional temps so moving them transfers ownership.
      needs_drop = self._type_needs_drop(expected_tid)
      tmp = fb.alloc_local(
        expected_tid, mutable=False, needs_drop=needs_drop, span=span
      )
      if needs_drop:
        fb.start_temp_local(tmp)
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=tmp),
          rvalue=AggregateRvalue(
            aggregate_kind=OptionalAggregate(inner_type=expected_t.inner),
            fields=(inner_op,),
          ),
          span=span,
        )
      )
      out_op: Operand = (
        MoveOperand(Lvalue(local=tmp))
        if needs_drop
        else CopyOperand(Lvalue(local=tmp))
      )
      return out_op, expected_tid
    if isinstance(actual_t, (RefType, SharedRefType)) and not isinstance(
      expected_t, (RefType, SharedRefType)
    ):
      return self._coerce_smart_ref_operand(
        fb, op, actual_tid, expected_tid, span
      )
    if isinstance(actual_t, IntType) and isinstance(expected_t, FloatType):
      if isinstance(op, ConstOperand) and isinstance(op.value, IntConst):
        fc = FloatConst(float(op.value.value))
        return ConstOperand(fc, expected_tid), expected_tid
      tmp = fb.alloc_local(expected_tid, mutable=False, span=span)
      fb.emit(AssignStmt(Lvalue(tmp), CastRvalue(op, expected_tid), span=span))
      return CopyOperand(Lvalue(local=tmp)), expected_tid
    return op, actual_tid

  def _lower_function(self, entry: _FuncEntry) -> MirFunction:
    with self._in_module(entry.module_key):
      decl = entry.decl
      ret_tid = self._intern_sema_type(entry.sema_fn.return_type, decl)
      coro_yield_tid: TypeId | None = None
      if entry.is_coroutine:
        coro_mir_t = self._interner.get(ret_tid)
        assert isinstance(coro_mir_t, CoroutineType)
        coro_yield_tid = coro_mir_t.yield_type
        fn_kind: (
          NormalFunc | TestFunc | DestructorFunc | CoroutineFunc
        ) = CoroutineFunc(yield_type=coro_yield_tid)
      elif entry.is_destructor and entry.dtor_owner_def_id is not None:
        fn_kind = DestructorFunc(owner=entry.dtor_owner_def_id)
      elif entry.is_test:
        fn_kind = TestFunc()
      else:
        fn_kind = NormalFunc()
      fb = _FunctionBuilder(
        func_id=entry.func_id,
        name=entry.mir_name,
        kind=fn_kind,
        return_type=ret_tid,
        span=self._span(decl),
        self_struct=entry.self_struct,
        param_sema_overrides=entry.param_type_overrides,
        coroutine_yield_tid=coro_yield_tid,
      )
      if entry.self_struct is not None:
        # Instance methods receive `self` as a borrow matching mutability.
        self_tid = self._interner.intern(
          BorrowType(
            inner=entry.self_struct.type_id, mutable=entry.self_mutable
          )
        )
        fb.add_param("self", self_tid, mutable=False, span=self._span(decl))

      for param, orig_p_sema_t in zip(
        decl.parameters, entry.sema_fn.param_types, strict=True
      ):
        # Monomorphized trait-param specializations replace Trait with Struct.
        p_sema_t = entry.param_type_overrides.get(param.name, orig_p_sema_t)
        p_tid = self._intern_sema_type(p_sema_t, param)
        if param.is_mutable:
          p_tid = self._interner.intern(BorrowType(inner=p_tid, mutable=True))
        elif not entry.is_coroutine and self._param_passed_by_borrow(p_tid):
          # Coroutines capture immutable parameters by value so frames can
          # safely outlive the caller's stack frame.
          p_tid = self._interner.intern(BorrowType(inner=p_tid, mutable=False))
        fb.add_param(param.name, p_tid, mutable=False, span=self._span(param))

      if (
        isinstance(decl, FuncDeclNode)
        and decl.base_initializers
        and entry.self_struct is not None
      ):
        self._lower_base_initializers(
          fb, entry.self_struct, decl.base_initializers
        )

      if decl.body is not None:
        self._lower_block_stmts(fb, decl.body.statements)

      if not fb.is_terminated():
        if entry.is_coroutine or isinstance(
          self._interner.get(ret_tid), VoidType
        ):
          fb.emit_end_locals_for_scopes(0)
          fb.terminate(ReturnTerm())
        else:
          fb.terminate(UnreachableTerm())

      return fb.build()

  def _lower_base_initializers(
    self,
    fb: _FunctionBuilder,
    child_info: _StructInfo,
    base_calls: list[Any],
  ) -> None:
    """Lowers `: Parent1(...), Parent2(...)` base init chains in `__init__`."""
    self_lid = fb.lookup_local("self")
    if self_lid is None:
      return
    for base_call in base_calls:
      span = self._span(base_call)
      parent_sema = self._ctx.get_type(base_call)
      if not isinstance(parent_sema, SemaStructType):
        parent_sema = self._ctx.get_type(base_call.callee)
      if not isinstance(parent_sema, SemaStructType):
        callee_name = getattr(base_call.callee, "name", None)
        if isinstance(callee_name, str):
          for pt in child_info.sema_struct.parent_types:
            if pt.name == callee_name:
              parent_sema = pt
              break
          if not isinstance(parent_sema, SemaStructType):
            looked = self._ctx.symbol_table.lookup_type(callee_name)
            if isinstance(looked, SemaStructType):
              parent_sema = looked
      if not isinstance(parent_sema, SemaStructType):
        raise self._error(
          "Expected parent struct in base initializer", base_call
        )
      parent_init = parent_sema.methods.get("__init__")
      if parent_init is None:
        continue
      init_entry = self._resolve_ancestor_method(
        child_info, parent_sema, "__init__", parent_init, base_call
      )
      init_entry.self_mutable = True
      init_entry = self._maybe_specialize_trait_param_call(
        fb, base_call, init_entry
      )
      args = self._lower_ordered_call_args(fb, base_call, init_entry, span)
      void_loc = fb.alloc_local(
        self._interner.void_id, mutable=True, span=span
      )
      self._emit_direct_call(
        fb,
        init_entry,
        (CopyOperand(Lvalue(local=self_lid)), *args),
        Lvalue(local=void_loc),
        span,
      )

  def _lower_init_globals(self, fid: FuncId) -> MirFunction:
    """Synthesizes `__sapphire_init_globals()` for non-const module globals."""
    fb = _FunctionBuilder(
      func_id=fid,
      name="__sapphire_init_globals",
      kind=NormalFunc(),
      return_type=self._interner.void_id,
      span=MirSpan(file=self._source_file),
    )
    for gid, tid, init_expr, mod_key in self._runtime_global_inits:
      with self._in_module(mod_key), fb.temp_scope():
        span = self._span(init_expr)
        op, actual_tid = self._lower_expr(fb, init_expr, expected_tid=tid)
        op, _ = self._coerce_operand(fb, op, actual_tid, tid, span)
        fb.emit(
          AssignStmt(
            lvalue=Lvalue(local=0, global_id=gid),
            rvalue=UseRvalue(op),
            span=span,
          )
        )
    fb.terminate(ReturnTerm())
    return fb.build()

  def lower(self) -> MirProgram:
    reachable = self._compute_reachable_names()
    self._register_declarations(reachable)

    # Lower in a queue loop so lazily specialized inherited/ancestor methods
    # discovered while lowering bodies are also emitted.
    lowered_functions: list[MirFunction] = []

    def _drain() -> None:
      while len(lowered_functions) < len(self._func_entries):
        entry = self._func_entries[len(lowered_functions)]
        lowered_functions.append(
          entry.prebuilt_fn or self._lower_function(entry)
        )

    _drain()
    init_globals_fid: FuncId | None = None
    if self._runtime_global_inits:
      # Reserve a slot before lowering __sapphire_init_globals so helpers
      # synthesized during global init get subsequent FuncIds and drain cleanly.
      init_globals_fid = len(self._func_entries)
      dummy_fn = SemaFunctionType(param_types=[], return_type=SemaNoneType())
      self._register_synth_func_slot(
        "__sapphire_init_globals", dummy_fn, self._span(None)
      )
      self._func_entries[init_globals_fid].prebuilt_fn = (
        self._lower_init_globals(init_globals_fid)
      )
      _drain()

    entry_point: FuncId | None = None
    for entry in self._func_entries:
      if entry.module_key == "" and entry.decl.name == "main":
        entry_point = entry.func_id
        break
    return MirProgram(
      types=tuple(self._interner.types),
      type_defs=tuple(self._type_defs),
      globals=tuple(self._globals),
      init_globals=init_globals_fid,
      functions=tuple(lowered_functions),
      entry_point=entry_point,
    )


def lower_program(
  program: ProgramNode,
  ctx: SemanticContext,
  *,
  source_file: str = "<input>",
  only_functions: set[str] | None = None,
  imported_sessions: dict[str, tuple[ProgramNode, str, Any]] | None = None,
) -> MirProgram:
  """Lowers a type-checked Sapphire `ProgramNode` into a `MirProgram`."""
  return _MirLowerer(
    program,
    ctx,
    source_file=source_file,
    only_functions=only_functions,
    imported_sessions=imported_sessions,
  ).lower()


def _parse_and_check_source(
  source: str, *, source_file: str
) -> tuple[ProgramNode, TypeChecker]:
  """Parses and type-checks Sapphire source, raising on syntax/type errors."""
  stream = InputStream(source)
  lexer = SapphireLexer(stream)
  listener = CustomErrorListener(
    file_path=source_file, source_content=source, quiet=True
  )
  lexer.removeErrorListeners()
  lexer.addErrorListener(listener)
  tokens = CommonTokenStream(lexer)
  parser = SapphireParser(tokens)
  parser.removeErrorListeners()
  parser.addErrorListener(listener)
  tree = parser.program()
  if listener.errors:
    raise SapphireSyntaxError("\n".join(listener.error_messages))

  ast = ASTBuilder().visit(tree)
  if not isinstance(ast, ProgramNode):
    raise MirLoweringError("Parser did not produce a ProgramNode")

  checker = TypeChecker(source_file_path=source_file, source_content=source)
  checker.check(ast)
  if checker.errors:
    raise SemanticError("\n".join(checker.errors))
  return ast, checker


def _collect_missing_sessions(
  root_ctx: SemanticContext,
  sessions: dict[str, tuple[ProgramNode, str, Any]],
) -> None:
  """Backfills imported module ASTs skipped by `ImportLoaderMixin` cache."""
  from sapphire.semantics.symbol_table import ModuleSymbol

  queue = [root_ctx]
  seen_ctx: set[int] = set()
  while queue:
    cur_ctx = queue.pop()
    if id(cur_ctx) in seen_ctx:
      continue
    seen_ctx.add(id(cur_ctx))
    for sym in cur_ctx.symbol_table.current_scope.symbols.values():
      if not isinstance(sym, ModuleSymbol) or not sym.file_path:
        continue
      if _is_stdlib_file(sym.file_path):
        continue
      if sym.file_path not in sessions:
        sub_src = Path(sym.file_path).read_text(encoding="utf-8")
        sub_ast, sub_checker = _parse_and_check_source(
          sub_src, source_file=sym.file_path
        )
        sessions[sym.file_path] = (sub_ast, sub_src, sub_checker)
        for k, v in sub_checker._imported_module_sessions.items():
          sessions.setdefault(k, v)
      queue.append(sessions[sym.file_path][2].context)


def lower_source(
  source: str,
  *,
  source_file: str = "<input>",
  only_functions: set[str] | None = None,
) -> MirProgram:
  """Parses, type-checks, and lowers Sapphire source into a `MirProgram`."""
  ast, checker = _parse_and_check_source(source, source_file=source_file)
  sessions: dict[str, tuple[ProgramNode, str, Any]] = dict(
    checker._imported_module_sessions
  )
  _collect_missing_sessions(checker.context, sessions)
  return lower_program(
    ast,
    checker.context,
    source_file=source_file,
    only_functions=only_functions,
    imported_sessions=sessions,
  )


def lower_file(
  source_file: str, *, only_functions: set[str] | None = None
) -> MirProgram:
  """Reads, parses, type-checks, and lowers a `.sp` file into a `MirProgram`."""
  source = Path(source_file).read_text(encoding="utf-8")
  return lower_source(
    source, source_file=source_file, only_functions=only_functions
  )
