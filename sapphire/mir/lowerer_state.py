"""Shared state, type interner, and CFG builder for Sapphire MIR lowering.

Extracted from `sapphire/mir/lowerer.py` so statement and expression lowering
mixins can share `_FunctionBuilder`, `_TypeInterner`, and `MirLoweringError`
without circular imports.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import Any

from sapphire.parser.ast import (
  ASTNode,
  BasicTypeNode,
  FuncDeclNode,
  IdentifierNode,
  ImplBlockNode,
  ProgramNode,
  StructDeclNode,
  StructInitializerNode,
  TraitMemberNode,
  VarDeclNode,
)
from sapphire.semantics.semantic_context import SemanticContext
from sapphire.semantics.types import ArrayType as SemaArrayType
from sapphire.semantics.types import CoroutineType as SemaCoroutineType
from sapphire.semantics.types import EnumType as SemaEnumType
from sapphire.semantics.types import FunctionType as SemaFunctionType
from sapphire.semantics.types import MapType as SemaMapType
from sapphire.semantics.types import MultiReturnType as SemaMultiReturnType
from sapphire.semantics.types import OptionalType as SemaOptionalType
from sapphire.semantics.types import RefType as SemaRefType
from sapphire.semantics.types import SharedRefType as SemaSharedRefType
from sapphire.semantics.types import StructType as SemaStructType
from sapphire.semantics.types import TraitType as SemaTraitType
from sapphire.semantics.types import Type as SemaType
from sapphire.semantics.types import WeakRefType as SemaWeakRefType

from .schema import (
  BasicBlock,
  BlockId,
  BoolType,
  ClosureFunc,
  CoroutineFunc,
  DestructorFunc,
  EndLocalStmt,
  FloatType,
  FuncId,
  GlobalId,
  IntType,
  LocalDecl,
  LocalId,
  Lvalue,
  MirFunction,
  MirGlobal,
  MirSpan,
  MirType,
  NormalFunc,
  OptionalType,
  StartLocalStmt,
  Statement,
  StringType,
  Terminator,
  TestFunc,
  TraitMethodSig,
  TypeDefId,
  TypeId,
  UnreachableTerm,
  VoidType,
)


class MirLoweringError(Exception):
  """Raised when AST-to-MIR lowering encounters an unsupported construct."""


def _make_span(node: ASTNode | None, source_file: str) -> MirSpan:
  """Constructs a `MirSpan` from an optional AST node's source location."""
  if node is None:
    return MirSpan(file=source_file)
  return MirSpan(
    file=source_file,
    start_line=node.start_line or 0,
    start_column=node.start_column or 0,
    end_line=node.end_line or node.start_line or 0,
    end_column=node.end_column or node.start_column or 0,
  )


class _TypeInterner:
  """Deduplicates `MirType` entries into a dense table of `TypeId`s."""

  def __init__(self) -> None:
    self.types: list[MirType] = []
    self._index: dict[MirType, TypeId] = {}
    self.int_id = self.intern(IntType())
    self.float_id = self.intern(FloatType())
    self.bool_id = self.intern(BoolType())
    self.void_id = self.intern(VoidType())

  def intern(self, typ: MirType) -> TypeId:
    existing = self._index.get(typ)
    if existing is not None:
      return existing
    type_id = len(self.types)
    self.types.append(typ)
    self._index[typ] = type_id
    return type_id

  def string_id(self) -> TypeId:
    """Lazily interns `StringType` to preserve non-string type tables."""
    return self.intern(StringType())

  def get(self, type_id: TypeId) -> MirType:
    return self.types[type_id]


def _unwrap_optional_type_id(
  interner: _TypeInterner, type_id: TypeId | None
) -> TypeId | None:
  """Peels outer `OptionalType` wrappers from an expected target `TypeId`."""
  current_type_id = type_id
  while current_type_id is not None:
    mir_type = interner.get(current_type_id)
    if isinstance(mir_type, OptionalType):
      current_type_id = mir_type.inner
    else:
      break
  return current_type_id


@dataclass(slots=True)
class _ModuleSession:
  """Parsed and type-checked module participating in whole-program MIR."""

  key: str
  file_path: str
  program: ProgramNode
  ctx: SemanticContext


@dataclass(slots=True)
class _StructInfo:
  """Lowered metadata and method/field dispatch tables for one MIR struct."""

  def_id: TypeDefId
  type_id: TypeId
  mir_name: str
  module_key: str
  decl: StructDeclNode
  sema_struct: SemaStructType
  field_order: list[str] = field(default_factory=list)
  field_index: dict[str, int] = field(default_factory=dict)
  field_types: dict[str, TypeId] = field(default_factory=dict)
  field_default_exprs: dict[str, ASTNode | None] = field(default_factory=dict)
  field_default_modules: dict[str, str] = field(default_factory=dict)
  static_const_exprs: dict[str, tuple[ASTNode, TypeId, str]] = field(
    default_factory=dict
  )
  methods: dict[str, FuncId] = field(default_factory=dict)
  ancestor_methods: dict[tuple[str, str], FuncId] = field(default_factory=dict)
  init_func_id: FuncId | None = None
  copy_func_id: FuncId | None = None
  dtor_func_id: FuncId | None = None


@dataclass(slots=True)
class _TraitInfo:
  """Lowered metadata and method dispatch table for one MIR trait."""

  def_id: TypeDefId
  type_id: TypeId
  mir_name: str
  module_key: str
  sema_trait: SemaTraitType
  is_arena_safe: bool
  method_order: list[str] = field(default_factory=list)
  method_index: dict[str, int] = field(default_factory=dict)
  method_sigs: list[TraitMethodSig] = field(default_factory=list)
  method_decls: dict[str, TraitMemberNode | None] = field(default_factory=dict)
  method_sema_fns: dict[str, SemaFunctionType] = field(default_factory=dict)
  implementors: list[TypeDefId] = field(default_factory=list)
  populated: bool = False


@dataclass(slots=True)
class _FuncEntry:
  """Registered function or method queued for AST-to-MIR body lowering."""

  func_id: FuncId
  mir_name: str
  decl: FuncDeclNode | TraitMemberNode
  sema_fn: SemaFunctionType
  module_key: str
  self_struct: _StructInfo | None = None
  self_mutable: bool = False
  is_test: bool = False
  is_destructor: bool = False
  is_coroutine: bool = False
  dtor_owner_def_id: TypeDefId | None = None
  prebuilt_fn: MirFunction | None = None
  param_type_overrides: dict[str, SemaType] = field(default_factory=dict)


@dataclass(slots=True)
class _MutableBlock:
  """In-progress basic block accumulated while lowering a function body."""

  block_id: BlockId
  statements: list[Statement] = field(default_factory=list)
  terminator: Terminator | None = None


@dataclass(slots=True)
class _MatchYieldTarget:
  """Destination locals and merge block for block-arm `yield` inside `match`."""

  dest_lvalues: list[Lvalue]
  dest_type_ids: list[TypeId]
  merge_bb: BlockId
  scope_depth: int = 0
  temp_depth: int = 0
  reached: bool = False


class _FunctionBuilder:
  """Incremental CFG and local-slot builder for one `MirFunction`."""

  def __init__(
    self,
    *,
    func_id: FuncId,
    name: str,
    kind: NormalFunc | TestFunc | DestructorFunc | ClosureFunc | CoroutineFunc,
    return_type: TypeId,
    span: MirSpan,
    self_struct: _StructInfo | None = None,
    param_sema_overrides: dict[str, SemaType] | None = None,
    coroutine_yield_tid: TypeId | None = None,
  ) -> None:
    self.func_id = func_id
    self.name = name
    self.kind = kind
    self.return_type = return_type
    self.span = span
    self.self_struct: _StructInfo | None = self_struct
    self.param_sema_overrides: dict[str, SemaType] = dict(
      param_sema_overrides or {}
    )
    self.coroutine_yield_tid: TypeId | None = coroutine_yield_tid
    # MIR ABI invariant: LocalId(0) is always the dedicated return-value slot
    # (`_0`). Functions assign their result to `_0` before executing `Return`,
    # and the drop-elaboration pass never inserts `EndLocal` for `_0` so return
    # values transfer ownership cleanly to the caller.
    self.locals: list[LocalDecl] = [
      LocalDecl(
        id=0,
        name=None,
        type_id=return_type,
        mutable=True,
        span=span,
      )
    ]
    self.params: list[LocalId] = []
    self.blocks: list[_MutableBlock] = [_MutableBlock(block_id=0)]
    self.current_bb: BlockId = 0
    self.scopes: list[dict[str, LocalId]] = [{}]
    self.scope_owned: list[list[LocalId]] = [[]]
    self.temp_scopes: list[list[LocalId]] = []
    self.type_aliases: set[str] = set()
    # Maps captured outer names inside a `ClosureFunc` to
    # `(field_idx, field_tid, is_borrow)`.
    self.captured_env_fields: dict[str, tuple[int, TypeId, bool]] = {}
    # (continue_bb, break_bb, enclosing_scope_depth, enclosing_temp_depth)
    self.loop_stack: list[tuple[BlockId, BlockId, int, int]] = []
    self.match_stack: list[_MatchYieldTarget] = []

  def alloc_local(
    self,
    type_id: TypeId,
    *,
    name: str | None = None,
    mutable: bool = True,
    is_borrowed_local: bool = False,
    needs_drop: bool = False,
    span: MirSpan | None = None,
  ) -> LocalId:
    lid = len(self.locals)
    self.locals.append(
      LocalDecl(
        id=lid,
        name=name,
        type_id=type_id,
        mutable=mutable,
        is_borrowed_local=is_borrowed_local,
        needs_drop=needs_drop,
        span=span or self.span,
      )
    )
    return lid

  def add_param(
    self,
    name: str,
    type_id: TypeId,
    *,
    mutable: bool,
    needs_drop: bool = False,
    span: MirSpan,
  ) -> LocalId:
    lid = self.alloc_local(
      type_id,
      name=name,
      mutable=mutable,
      needs_drop=needs_drop,
      span=span,
    )
    self.params.append(lid)
    self.scopes[0][name] = lid
    if needs_drop:
      # Parameters start initialized at entry (no StartLocal needed), so
      # appending to scope_owned[0] schedules EndLocal on normal exit and
      # early return.
      self.scope_owned[0].append(lid)
    return lid

  def push_scope(self) -> None:
    self.scopes.append({})
    self.scope_owned.append([])

  def pop_scope(self) -> None:
    self.scopes.pop()
    owned = self.scope_owned.pop()
    if not self.is_terminated():
      for lid in reversed(owned):
        self.emit(EndLocalStmt(local=lid))

  def start_owned_local(self, local_id: LocalId) -> None:
    """Marks *local_id* live in the current lexical scope for LIFO cleanup."""
    # Emit `StartLocal` before initializing an owned slot so drop elaboration
    # initializes its drop flag to false; borrowed locals skip `start_*_local`
    # because they alias caller/owner storage and must never run destructors.
    self.emit(StartLocalStmt(local=local_id))
    self.scope_owned[-1].append(local_id)

  def start_temp_local(self, local_id: LocalId) -> None:
    """Marks a temp live until the enclosing `temp_scope` exits."""
    # Attach expression temporaries to the innermost `temp_scope` so drops fire
    # at statement/branch boundaries rather than lingering until block exit;
    # fall back to `scope_owned` when lowering outside an explicit `temp_scope`.
    self.emit(StartLocalStmt(local=local_id))
    if self.temp_scopes:
      self.temp_scopes[-1].append(local_id)
    else:
      self.scope_owned[-1].append(local_id)

  @contextmanager
  def temp_scope(self) -> Iterator[None]:
    """Bounds `needs_drop` expression temporaries to a statement or branch."""
    self.temp_scopes.append([])
    try:
      yield
    finally:
      temps = self.temp_scopes.pop()
      if not self.is_terminated():
        for lid in reversed(temps):
          self.emit(EndLocalStmt(local=lid))

  def emit_end_locals_for_scopes(self, from_depth: int) -> None:
    """Emits LIFO `EndLocal` markers for lexical scopes >= *from_depth*."""
    for owned in reversed(self.scope_owned[from_depth:]):
      for lid in reversed(owned):
        self.emit(EndLocalStmt(local=lid))

  def emit_end_locals_for_temps(self, from_depth: int = 0) -> None:
    """Emits LIFO `EndLocal` markers for active temp scopes >= *from_depth*."""
    for temps in reversed(self.temp_scopes[from_depth:]):
      for lid in reversed(temps):
        self.emit(EndLocalStmt(local=lid))

  def bind_local(self, name: str, local_id: LocalId) -> None:
    self.scopes[-1][name] = local_id

  def lookup_local(self, name: str) -> LocalId | None:
    for scope in reversed(self.scopes):
      if name in scope:
        return scope[name]
    return None

  def new_block(self) -> BlockId:
    bid = len(self.blocks)
    self.blocks.append(_MutableBlock(block_id=bid))
    return bid

  def switch_to(self, bid: BlockId) -> None:
    self.current_bb = bid

  def is_terminated(self) -> bool:
    return self.blocks[self.current_bb].terminator is not None

  def emit(self, stmt: Statement) -> None:
    if not self.is_terminated():
      self.blocks[self.current_bb].statements.append(stmt)

  def terminate(self, term: Terminator) -> None:
    if not self.is_terminated():
      self.blocks[self.current_bb].terminator = term

  def build(self) -> MirFunction:
    built_blocks = tuple(
      BasicBlock(
        id=b.block_id,
        statements=tuple(b.statements),
        terminator=(
          b.terminator if b.terminator is not None else UnreachableTerm()
        ),
      )
      for b in self.blocks
    )
    return MirFunction(
      id=self.func_id,
      name=self.name,
      kind=self.kind,
      params=tuple(self.params),
      return_type=self.return_type,
      locals=tuple(self.locals),
      blocks=built_blocks,
      span=self.span,
    )


def _collect_ast_names(node: Any, out: set[str]) -> None:
  """Collects identifier, type, struct, and impl names under *node*."""
  if node is None:
    return
  if isinstance(node, IdentifierNode):
    out.add(node.name)
    return
  if isinstance(node, BasicTypeNode):
    out.add(node.name)
  elif isinstance(node, StructInitializerNode):
    out.add(node.struct_name)
  elif isinstance(node, StructDeclNode):
    out.add(node.name)
    out.update(node.parent_names)
  elif isinstance(node, ImplBlockNode):
    out.add(node.struct_name)
  if isinstance(node, ASTNode):
    for _fname, val in node.iter_fields():
      _collect_ast_names(val, out)
  elif isinstance(node, (list, tuple)):
    for item in node:
      _collect_ast_names(item, out)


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


def _register_extern_global(
  globals_table: list[MirGlobal],
  global_by_key: dict[tuple[str, str], tuple[GlobalId, TypeId, bool]],
  extern_globals: dict[str, tuple[GlobalId, TypeId, bool]],
  *,
  global_name: str,
  extern_name: str,
  type_id: TypeId,
  decl: VarDeclNode,
  module_key: str,
  span: MirSpan,
) -> None:
  """Deduplicates `@extern` globals across modules onto one `MirGlobal`."""
  existing = extern_globals.get(extern_name)
  if existing is not None:
    existing_gid, existing_type_id, existing_mutable = existing
    if existing_type_id != type_id:
      loc = (
        f"{span.file}:{span.start_line}:{span.start_column}: "
        if span.start_line
        else ""
      )
      raise MirLoweringError(
        f"{loc}Conflicting '@extern' global '{extern_name}' types "
        "across modules"
      )
    merged_mutable = existing_mutable or decl.is_mutable
    if merged_mutable and not existing_mutable:
      globals_table[existing_gid] = replace(
        globals_table[existing_gid], mutable=True
      )
      extern_globals[extern_name] = (existing_gid, existing_type_id, True)
    global_by_key[(module_key, global_name)] = (
      existing_gid,
      existing_type_id,
      merged_mutable,
    )
    return

  gid = len(globals_table)
  # `@extern` globals have no Sapphire initializer and map to a single shared
  # process-wide symbol (e.g. `love` in Love2D test suites).
  globals_table.append(
    MirGlobal(
      id=gid,
      name=extern_name,
      type_id=type_id,
      mutable=decl.is_mutable,
      initializer=None,
      span=span,
    )
  )
  extern_globals[extern_name] = (gid, type_id, decl.is_mutable)
  global_by_key[(module_key, global_name)] = (gid, type_id, decl.is_mutable)
