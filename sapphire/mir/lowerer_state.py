"""Shared state, type interner, and CFG builder for Sapphire MIR lowering.

Extracted from `sapphire/mir/lowerer.py` so statement and expression lowering
mixins can share `_FunctionBuilder`, `_TypeInterner`, and `MirLoweringError`
without circular imports.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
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
)
from sapphire.semantics.semantic_context import SemanticContext
from sapphire.semantics.types import FunctionType as SemaFunctionType
from sapphire.semantics.types import StructType as SemaStructType
from sapphire.semantics.types import TraitType as SemaTraitType
from sapphire.semantics.types import Type as SemaType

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
  IntType,
  LocalDecl,
  LocalId,
  Lvalue,
  MirFunction,
  MirSpan,
  MirType,
  NormalFunc,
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
    tid = len(self.types)
    self.types.append(typ)
    self._index[typ] = tid
    return tid

  def string_id(self) -> TypeId:
    """Lazily interns `StringType` to preserve non-string type tables."""
    return self.intern(StringType())

  def get(self, type_id: TypeId) -> MirType:
    return self.types[type_id]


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
    self, name: str, type_id: TypeId, *, mutable: bool, span: MirSpan
  ) -> LocalId:
    lid = self.alloc_local(type_id, name=name, mutable=mutable, span=span)
    self.params.append(lid)
    self.scopes[0][name] = lid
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
    self.emit(StartLocalStmt(local=local_id))
    self.scope_owned[-1].append(local_id)

  def start_temp_local(self, local_id: LocalId) -> None:
    """Marks a temp live until the enclosing `temp_scope` exits."""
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
