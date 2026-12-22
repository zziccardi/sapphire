"""Shared state, type interner, and CFG builder for Sapphire MIR lowering.

Extracted from `sapphire/mir/lowerer.py` so statement and expression lowering
mixins can share `_FunctionBuilder`, `_TypeInterner`, and `MirLoweringError`
without circular imports.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sapphire.parser.ast import ASTNode, BasicTypeNode, IdentifierNode

from .schema import (
  BasicBlock,
  BlockId,
  BoolType,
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
  Statement,
  Terminator,
  TestFunc,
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

  def get(self, type_id: TypeId) -> MirType:
    return self.types[type_id]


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
  reached: bool = False


class _FunctionBuilder:
  """Incremental CFG and local-slot builder for one `MirFunction`."""

  def __init__(
    self,
    *,
    func_id: FuncId,
    name: str,
    kind: NormalFunc | TestFunc,
    return_type: TypeId,
    span: MirSpan,
  ) -> None:
    self.func_id = func_id
    self.name = name
    self.kind = kind
    self.return_type = return_type
    self.span = span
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
    self.loop_stack: list[tuple[BlockId, BlockId]] = []
    self.match_stack: list[_MatchYieldTarget] = []

  def alloc_local(
    self,
    type_id: TypeId,
    *,
    name: str | None = None,
    mutable: bool = True,
    span: MirSpan | None = None,
  ) -> LocalId:
    lid = len(self.locals)
    self.locals.append(
      LocalDecl(
        id=lid,
        name=name,
        type_id=type_id,
        mutable=mutable,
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

  def pop_scope(self) -> None:
    self.scopes.pop()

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
  """Collects identifier, member-receiver, and basic-type names under *node*."""
  if node is None:
    return
  if isinstance(node, IdentifierNode):
    out.add(node.name)
    return
  if isinstance(node, BasicTypeNode):
    out.add(node.name)
  if isinstance(node, ASTNode):
    for _fname, val in node.iter_fields():
      _collect_ast_names(val, out)
  elif isinstance(node, (list, tuple)):
    for item in node:
      _collect_ast_names(item, out)
