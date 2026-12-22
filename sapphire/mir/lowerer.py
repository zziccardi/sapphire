"""AST-to-MIR lowerer for Sapphire (Phase 1A: scalars, enums & control flow).

Lowers type-checked Sapphire `ProgramNode` + `SemanticContext` into a verified
`MirProgram`. Phase 1A covers:

- Module-level scalar / integer-enum `let` and `var` globals (`@name` lvalues)
- Free functions (including direct/mutual recursion) and `@test` functions
- Primitive types (`int`, `float`, `bool`, `void`), integer-backed `enum`s,
  and `MultiReturn` return values
- Arithmetic, comparison, unary, short-circuit `&&`/`||`, ternary `?:`,
  primitive/enum `as` casts, and automatic `int -> float` widening
- `if`/`else`, `while`, `for i in range(...)`, `break`, `continue`, `match`
  statements & expressions (multi-pattern arms, block arms with single or
  multi-value `yield`, nested `match`), and `assert(cond[, msg])`
- Named and default function arguments honoring
  `CallResolution.eval_order_slots`
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from antlr4 import CommonTokenStream, InputStream

from sapphire.common.errors import SapphireSyntaxError
from sapphire.parser.ast import (
  AssignmentNode,
  ASTNode,
  BasicTypeNode,
  BinaryOpNode,
  BlockNode,
  BreakNode,
  CallNode,
  CastExprNode,
  ContinueNode,
  EllipsisPatternNode,
  EnumDeclNode,
  ExprStmtNode,
  ForNode,
  FuncDeclNode,
  IdentifierNode,
  IfNode,
  LiteralNode,
  MatchCaseNode,
  MatchExprNode,
  MemberAccessNode,
  ProgramNode,
  ReturnNode,
  TernaryExprNode,
  UnaryOpNode,
  VarDeclNode,
  WhileNode,
  YieldNode,
)
from sapphire.parser.ast_builder import ASTBuilder
from sapphire.parser.error_listener import CustomErrorListener
from sapphire.parser.gen.SapphireLexer import SapphireLexer
from sapphire.parser.gen.SapphireParser import SapphireParser
from sapphire.semantics.semantic_context import SemanticContext
from sapphire.semantics.type_checker import SemanticError, TypeChecker
from sapphire.semantics.types import (
  EnumType as SemaEnumType,
)
from sapphire.semantics.types import (
  FunctionType as SemaFunctionType,
)
from sapphire.semantics.types import (
  MultiReturnType as SemaMultiReturnType,
)
from sapphire.semantics.types import (
  NoneType as SemaNoneType,
)
from sapphire.semantics.types import (
  PrimitiveType as SemaPrimitiveType,
)
from sapphire.semantics.types import (
  Type as SemaType,
)

from .schema import (
  AggregateRvalue,
  AssignStmt,
  BasicBlock,
  BinaryOpRvalue,
  BinOp,
  BlockId,
  BoolConst,
  BoolType,
  CallTerm,
  CastRvalue,
  ConstOperand,
  ConstValue,
  CopyOperand,
  DirectCallee,
  EnumDef,
  EnumType,
  EnumVariantConst,
  EnumVariantDef,
  FieldProj,
  FloatConst,
  FloatType,
  FuncId,
  FunctionType,
  GlobalId,
  GotoTerm,
  IntConst,
  IntType,
  LocalDecl,
  LocalId,
  Lvalue,
  MirFunction,
  MirGlobal,
  MirProgram,
  MirSpan,
  MirType,
  MirTypeDef,
  MultiReturnAggregate,
  MultiReturnType,
  NormalFunc,
  Operand,
  PanicTerm,
  ReturnTerm,
  Statement,
  SwitchTarget,
  SwitchTerm,
  Terminator,
  TestFunc,
  TypeDefId,
  TypeId,
  UnaryOpRvalue,
  UnOp,
  UnreachableTerm,
  UseRvalue,
  VoidConst,
  VoidType,
)

_BINOP_MAP: dict[str, BinOp] = {
  "+": BinOp.ADD,
  "-": BinOp.SUB,
  "*": BinOp.MUL,
  "/": BinOp.DIV,
  "%": BinOp.REM,
  "==": BinOp.EQ,
  "!=": BinOp.NE,
  "<": BinOp.LT,
  "<=": BinOp.LE,
  ">": BinOp.GT,
  ">=": BinOp.GE,
}

_COMPOUND_OP_MAP: dict[str, BinOp] = {
  "+=": BinOp.ADD,
  "-=": BinOp.SUB,
  "*=": BinOp.MUL,
  "/=": BinOp.DIV,
  "%=": BinOp.REM,
}


class MirLoweringError(Exception):
  """Raised when AST-to-MIR lowering encounters an unsupported construct."""


def _make_span(node: ASTNode | None, source_file: str) -> MirSpan:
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
  block_id: BlockId
  statements: list[Statement] = field(default_factory=list)
  terminator: Terminator | None = None


@dataclass(slots=True)
class _MatchYieldTarget:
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


class _MirLowerer:
  """Lowers a type-checked Sapphire `ProgramNode` into a `MirProgram`."""

  def __init__(
    self,
    program: ProgramNode,
    ctx: SemanticContext,
    *,
    source_file: str,
    only_functions: set[str] | None = None,
  ) -> None:
    self._program = program
    self._ctx = ctx
    self._source_file = source_file
    self._only_functions = only_functions

    self._interner = _TypeInterner()
    self._type_defs: list[MirTypeDef] = []
    self._enum_defs: dict[str, tuple[TypeDefId, dict[str, int]]] = {}
    self._globals: list[MirGlobal] = []
    self._global_by_name: dict[str, tuple[GlobalId, TypeId, bool]] = {}
    self._func_entries: list[tuple[FuncId, FuncDeclNode, SemaFunctionType]] = []
    self._func_by_name: dict[
      str, tuple[FuncId, FuncDeclNode, SemaFunctionType]
    ] = {}

  def _span(self, node: ASTNode | None) -> MirSpan:
    return _make_span(node, self._source_file)

  def _error(
    self, message: str, node: ASTNode | None = None
  ) -> MirLoweringError:
    loc = ""
    if node is not None and node.start_line is not None:
      loc = f"{self._source_file}:{node.start_line}:{node.start_column or 0}: "
    return MirLoweringError(f"{loc}{message}")

  def _compute_reachable_names(self) -> set[str] | None:
    if self._only_functions is None:
      return None
    decl_funcs: dict[str, FuncDeclNode] = {}
    for decl in self._program.declarations:
      if isinstance(decl, FuncDeclNode):
        decl_funcs[decl.name] = decl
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
      fn_decl = decl_funcs.get(name)
      if fn_decl is None:
        continue
      refs: set[str] = set()
      _collect_ast_names(fn_decl, refs)
      for ref in refs:
        if ref not in reachable:
          worklist.append(ref)
    return reachable

  def _intern_sema_type(
    self, sema_type: SemaType | None, node: ASTNode | None = None
  ) -> TypeId:
    if sema_type is None or isinstance(sema_type, SemaNoneType):
      return self._interner.void_id
    if isinstance(sema_type, SemaPrimitiveType):
      if sema_type.name == "int":
        return self._interner.int_id
      if sema_type.name == "float":
        return self._interner.float_id
      if sema_type.name == "bool":
        return self._interner.bool_id
      if sema_type.name in ("void", "none"):
        return self._interner.void_id
    if isinstance(sema_type, SemaEnumType):
      if sema_type.value_type != "int":
        raise self._error(
          f"String-backed enum '{sema_type.name}' is not supported in Phase 1",
          node,
        )
      entry = self._enum_defs.get(sema_type.name)
      if entry is None:
        raise self._error(f"Unregistered enum type '{sema_type.name}'", node)
      return self._interner.intern(EnumType(def_id=entry[0]))
    if isinstance(sema_type, SemaMultiReturnType):
      sub_ids = tuple(
        self._intern_sema_type(sub, node) for sub in sema_type.types
      )
      return self._interner.intern(MultiReturnType(types=sub_ids))
    if isinstance(sema_type, SemaFunctionType):
      param_ids = tuple(
        self._intern_sema_type(p, node) for p in sema_type.param_types
      )
      ret_id = self._intern_sema_type(sema_type.return_type, node)
      return self._interner.intern(
        FunctionType(params=param_ids, return_type=ret_id)
      )
    raise self._error(
      f"Type '{sema_type}' is not supported in Phase 1 MIR lowering", node
    )

  def _eval_const_expr(
    self, expr: ASTNode, expected_tid: TypeId
  ) -> ConstValue:
    expected = self._interner.get(expected_tid)
    if isinstance(expr, LiteralNode):
      if expr.lit_type == "int":
        val = int(expr.value)
        if isinstance(expected, FloatType):
          return FloatConst(float(val))
        return IntConst(val)
      if expr.lit_type == "float":
        return FloatConst(float(expr.value))
      if expr.lit_type == "bool":
        return BoolConst(bool(expr.value))
    if isinstance(expr, UnaryOpNode) and expr.op == "-":
      inner = self._eval_const_expr(expr.expr, expected_tid)
      if isinstance(inner, IntConst):
        return IntConst(-inner.value)
      if isinstance(inner, FloatConst):
        return FloatConst(-inner.value)
    if isinstance(expr, UnaryOpNode) and expr.op == "!":
      inner = self._eval_const_expr(expr.expr, self._interner.bool_id)
      if isinstance(inner, BoolConst):
        return BoolConst(not inner.value)
    if isinstance(expr, MemberAccessNode) and isinstance(
      expr.receiver, IdentifierNode
    ):
      enum_entry = self._enum_defs.get(expr.receiver.name)
      if enum_entry is not None and expr.member in enum_entry[1]:
        return EnumVariantConst(
          def_id=enum_entry[0],
          variant=expr.member,
        )
    raise self._error(
      "Module global initializer must be a scalar or int-enum constant in "
      "Phase 1",
      expr,
    )

  def _register_declarations(self, reachable: set[str] | None) -> None:
    if self._program.imports and reachable is None:
      raise self._error(
        "Cross-module imports are scheduled for Phase 2A",
        self._program.imports[0],
      )

    # Pass 1a: integer-backed enums.
    for decl in self._program.declarations:
      if not isinstance(decl, EnumDeclNode):
        continue
      if reachable is not None and decl.name not in reachable:
        continue
      sema_sym = self._ctx.symbol_table.lookup(decl.name)
      sema_enum = sema_sym.symbol_type if sema_sym is not None else None
      if isinstance(sema_enum, SemaEnumType) and sema_enum.value_type != "int":
        if reachable is not None:
          continue
        raise self._error(
          f"String-backed enum '{decl.name}' is scheduled for Phase 4A", decl
        )
      variants: list[EnumVariantDef] = []
      variant_idx_map: dict[str, int] = {}
      next_int = 0
      for idx, member in enumerate(decl.members):
        if isinstance(member.value, str):
          raise self._error(
            f"String-backed enum '{decl.name}' is scheduled for Phase 4A", decl
          )
        val = member.value if member.value is not None else next_int
        next_int = val + 1
        variants.append(EnumVariantDef(name=member.name, value=IntConst(val)))
        variant_idx_map[member.name] = idx
      def_id = len(self._type_defs)
      self._type_defs.append(
        MirTypeDef(
          id=def_id,
          name=decl.name,
          kind=EnumDef(is_string_backed=False, variants=tuple(variants)),
        )
      )
      self._enum_defs[decl.name] = (def_id, variant_idx_map)

    # Pass 1b: module-level scalar/enum globals & top-level functions.
    for decl in self._program.declarations:
      if isinstance(decl, EnumDeclNode):
        continue
      if isinstance(decl, VarDeclNode):
        for idx, gname in enumerate(decl.names):
          if reachable is not None and gname not in reachable:
            continue
          sym = self._ctx.symbol_table.lookup(gname)
          sema_t = sym.symbol_type if sym is not None else None
          tid = self._intern_sema_type(sema_t, decl)
          init_expr = decl.exprs[idx] if idx < len(decl.exprs) else None
          init_const = (
            self._eval_const_expr(init_expr, tid)
            if init_expr is not None
            else None
          )
          gid = len(self._globals)
          self._globals.append(
            MirGlobal(
              id=gid,
              name=gname,
              type_id=tid,
              mutable=decl.is_mutable,
              initializer=init_const,
              span=self._span(decl),
            )
          )
          self._global_by_name[gname] = (gid, tid, decl.is_mutable)
        continue
      if isinstance(decl, FuncDeclNode):
        if reachable is not None and decl.name not in reachable:
          continue
        if decl.type_params:
          raise self._error(
            f"Generic function '{decl.name}' is scheduled for Phase 2A", decl
          )
        for ann in decl.annotations:
          if ann.name not in ("test",):
            raise self._error(
              f"Annotation '@{ann.name}' on '{decl.name}' is not supported "
              "in Phase 1",
              decl,
            )
        sym = self._ctx.symbol_table.lookup(decl.name)
        sema_fn = sym.symbol_type if sym is not None else None
        if not isinstance(sema_fn, SemaFunctionType):
          raise self._error(
            f"Missing resolved signature for function '{decl.name}'", decl
          )
        fid = len(self._func_entries)
        entry = (fid, decl, sema_fn)
        self._func_entries.append(entry)
        self._func_by_name[decl.name] = entry
        continue
      if reachable is not None:
        # Unreferenced Phase 2+ structs/impls/traits skipped in filtered mode.
        continue
      raise self._error(
        f"Declaration '{type(decl).__name__}' is not supported in Phase 1",
        decl,
      )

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
    if isinstance(actual_t, IntType) and isinstance(expected_t, FloatType):
      if isinstance(op, ConstOperand) and isinstance(op.value, IntConst):
        return (
          ConstOperand(FloatConst(float(op.value.value)), expected_tid),
          expected_tid,
        )
      tmp = fb.alloc_local(expected_tid, mutable=False, span=span)
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=tmp),
          rvalue=CastRvalue(operand=op, target_type=expected_tid),
          span=span,
        )
      )
      return CopyOperand(Lvalue(local=tmp)), expected_tid
    return op, actual_tid

  def _lower_function(
    self, fid: FuncId, decl: FuncDeclNode, sema_fn: SemaFunctionType
  ) -> MirFunction:
    is_test = any(ann.name == "test" for ann in decl.annotations)
    ret_tid = self._intern_sema_type(sema_fn.return_type, decl)
    fb = _FunctionBuilder(
      func_id=fid,
      name=decl.name,
      kind=TestFunc() if is_test else NormalFunc(),
      return_type=ret_tid,
      span=self._span(decl),
    )
    for param, p_sema_t in zip(
      decl.parameters, sema_fn.param_types, strict=True
    ):
      p_tid = self._intern_sema_type(p_sema_t, param)
      fb.add_param(
        param.name, p_tid, mutable=param.is_mutable, span=self._span(param)
      )

    if decl.body is not None:
      self._lower_block_stmts(fb, decl.body.statements)

    if not fb.is_terminated():
      if isinstance(self._interner.get(ret_tid), VoidType):
        fb.terminate(ReturnTerm())
      else:
        fb.terminate(UnreachableTerm())

    return fb.build()

  def _lower_block(self, fb: _FunctionBuilder, block: BlockNode) -> None:
    fb.push_scope()
    self._lower_block_stmts(fb, block.statements)
    fb.pop_scope()

  def _lower_block_stmts(
    self, fb: _FunctionBuilder, statements: list[Any]
  ) -> None:
    for stmt in statements:
      if fb.is_terminated():
        break
      self._lower_stmt(fb, stmt)

  def _lower_stmt(self, fb: _FunctionBuilder, stmt: ASTNode) -> None:
    if isinstance(stmt, BlockNode):
      self._lower_block(fb, stmt)
    elif isinstance(stmt, VarDeclNode):
      self._lower_var_decl(fb, stmt)
    elif isinstance(stmt, AssignmentNode):
      self._lower_assignment(fb, stmt)
    elif isinstance(stmt, ExprStmtNode):
      self._lower_expr_stmt(fb, stmt)
    elif isinstance(stmt, ReturnNode):
      self._lower_return(fb, stmt)
    elif isinstance(stmt, YieldNode):
      self._lower_yield(fb, stmt)
    elif isinstance(stmt, IfNode):
      self._lower_if(fb, stmt)
    elif isinstance(stmt, WhileNode):
      self._lower_while(fb, stmt)
    elif isinstance(stmt, ForNode):
      self._lower_for(fb, stmt)
    elif isinstance(stmt, BreakNode):
      if not fb.loop_stack:
        raise self._error("'break' outside of loop", stmt)
      fb.terminate(GotoTerm(target=fb.loop_stack[-1][1]))
    elif isinstance(stmt, ContinueNode):
      if not fb.loop_stack:
        raise self._error("'continue' outside of loop", stmt)
      fb.terminate(GotoTerm(target=fb.loop_stack[-1][0]))
    elif isinstance(stmt, MatchExprNode):
      self._lower_match(fb, stmt, dest_lvalues=None, dest_type_ids=None)
    else:
      raise self._error(
        f"Statement '{type(stmt).__name__}' is not supported in Phase 1", stmt
      )

  def _lower_expr_stmt(self, fb: _FunctionBuilder, stmt: ExprStmtNode) -> None:
    if isinstance(stmt.expr, MatchExprNode):
      self._lower_match(fb, stmt.expr, dest_lvalues=None, dest_type_ids=None)
      return
    self._lower_expr(fb, stmt.expr)

  def _resolve_var_binding_type(
    self, decl: VarDeclNode, idx: int, name: str
  ) -> TypeId:
    if name in decl.binding_types and decl.binding_types[name] is not None:
      return self._intern_sema_type(decl.binding_types[name], decl)
    if len(decl.names) == 1:
      node_t = self._ctx.get_type(decl)
      if node_t is not None:
        return self._intern_sema_type(node_t, decl)
      if decl.exprs:
        expr_t = self._ctx.get_type(decl.exprs[0])
        if expr_t is not None:
          return self._intern_sema_type(expr_t, decl)
    if len(decl.exprs) == 1:
      rhs_t = self._ctx.get_type(decl.exprs[0])
      if isinstance(rhs_t, SemaMultiReturnType) and idx < len(rhs_t.types):
        return self._intern_sema_type(rhs_t.types[idx], decl)
    if idx < len(decl.exprs):
      expr_t = self._ctx.get_type(decl.exprs[idx])
      if expr_t is not None:
        return self._intern_sema_type(expr_t, decl)
    raise self._error(f"Could not resolve type for variable '{name}'", decl)

  def _lower_var_decl(self, fb: _FunctionBuilder, decl: VarDeclNode) -> None:
    span = self._span(decl)
    # Multi-variable destructuring from a single multi-return expression.
    if len(decl.names) > 1 and len(decl.exprs) == 1:
      rhs_expr = decl.exprs[0]
      slot_tids = [
        self._resolve_var_binding_type(decl, i, name)
        for i, name in enumerate(decl.names)
      ]
      dest_lvalues: list[Lvalue] = []
      bound_pairs: list[tuple[str, LocalId]] = []
      for name, tid in zip(decl.names, slot_tids, strict=True):
        lid = fb.alloc_local(
          tid,
          name=None if name == "_" else name,
          mutable=decl.is_mutable,
          span=span,
        )
        dest_lvalues.append(Lvalue(local=lid))
        if name != "_":
          bound_pairs.append((name, lid))
      self._lower_multi_expr_into(fb, rhs_expr, dest_lvalues, slot_tids, span)
      for name, lid in bound_pairs:
        fb.bind_local(name, lid)
      return

    # Single or parallel bindings: evaluate all RHS expressions before binding.
    evaluated: list[tuple[str, TypeId, Operand]] = []
    for idx, name in enumerate(decl.names):
      tid = self._resolve_var_binding_type(decl, idx, name)
      expr = decl.exprs[idx]
      op, actual_tid = self._lower_expr(fb, expr, expected_tid=tid)
      op, _ = self._coerce_operand(fb, op, actual_tid, tid, span)
      evaluated.append((name, tid, op))

    for name, tid, op in evaluated:
      if name == "_":
        continue
      lid = fb.alloc_local(tid, name=name, mutable=decl.is_mutable, span=span)
      fb.emit(
        AssignStmt(lvalue=Lvalue(local=lid), rvalue=UseRvalue(op), span=span)
      )
      fb.bind_local(name, lid)

  def _resolve_target_lvalue(
    self, fb: _FunctionBuilder, target: ASTNode
  ) -> tuple[Lvalue, TypeId]:
    if isinstance(target, IdentifierNode):
      lid = fb.lookup_local(target.name)
      if lid is not None:
        return Lvalue(local=lid), fb.locals[lid].type_id
      glob = self._global_by_name.get(target.name)
      if glob is not None:
        return Lvalue(local=0, global_id=glob[0]), glob[1]
      raise self._error(f"Unknown assignment target '{target.name}'", target)
    raise self._error(
      f"Assignment target '{type(target).__name__}' is not supported "
      "in Phase 1",
      target,
    )

  def _lower_assignment(
    self, fb: _FunctionBuilder, stmt: AssignmentNode
  ) -> None:
    span = self._span(stmt)
    # Multi-target destructuring from a single multi-return expression.
    if len(stmt.targets) > 1 and len(stmt.exprs) == 1:
      targets_resolved = [
        self._resolve_target_lvalue(fb, t) for t in stmt.targets
      ]
      lvalues = [lv for lv, _ in targets_resolved]
      tids = [tid for _, tid in targets_resolved]
      self._lower_multi_expr_into(fb, stmt.exprs[0], lvalues, tids, span)
      return

    # Parallel multi-target assignment (e.g. `a, b = b, a;`).
    if len(stmt.targets) > 1:
      targets_resolved = [
        self._resolve_target_lvalue(fb, t) for t in stmt.targets
      ]
      temps: list[tuple[Lvalue, LocalId]] = []
      for (lv, tid), expr in zip(targets_resolved, stmt.exprs, strict=True):
        op, actual_tid = self._lower_expr(fb, expr, expected_tid=tid)
        op, _ = self._coerce_operand(fb, op, actual_tid, tid, span)
        tmp = fb.alloc_local(tid, mutable=False, span=span)
        fb.emit(
          AssignStmt(lvalue=Lvalue(local=tmp), rvalue=UseRvalue(op), span=span)
        )
        temps.append((lv, tmp))
      for lv, tmp in temps:
        fb.emit(
          AssignStmt(
            lvalue=lv,
            rvalue=UseRvalue(CopyOperand(Lvalue(local=tmp))),
            span=span,
          )
        )
      return

    lv, target_tid = self._resolve_target_lvalue(fb, stmt.targets[0])
    rhs_expr = stmt.exprs[0]
    if stmt.op == "=":
      op, actual_tid = self._lower_expr(fb, rhs_expr, expected_tid=target_tid)
      op, _ = self._coerce_operand(fb, op, actual_tid, target_tid, span)
      fb.emit(AssignStmt(lvalue=lv, rvalue=UseRvalue(op), span=span))
      return

    bin_op = _COMPOUND_OP_MAP.get(stmt.op)
    if bin_op is None:
      raise self._error(
        f"Compound assignment operator '{stmt.op}' is not supported in Phase 1",
        stmt,
      )
    rhs_op, rhs_tid = self._lower_expr(fb, rhs_expr, expected_tid=target_tid)
    rhs_op, _ = self._coerce_operand(fb, rhs_op, rhs_tid, target_tid, span)
    fb.emit(
      AssignStmt(
        lvalue=lv,
        rvalue=BinaryOpRvalue(op=bin_op, lhs=CopyOperand(lv), rhs=rhs_op),
        span=span,
      )
    )

  def _lower_multi_expr_into(
    self,
    fb: _FunctionBuilder,
    expr: ASTNode,
    dest_lvalues: list[Lvalue],
    dest_tids: list[TypeId],
    span: MirSpan,
  ) -> None:
    if isinstance(expr, MatchExprNode):
      self._lower_match(
        fb, expr, dest_lvalues=dest_lvalues, dest_type_ids=dest_tids
      )
      return
    if isinstance(expr, CallNode):
      mr_tid = self._interner.intern(MultiReturnType(types=tuple(dest_tids)))
      call_tmp = fb.alloc_local(mr_tid, mutable=True, span=span)
      self._lower_call(fb, expr, dest_lvalue=Lvalue(local=call_tmp))
      for idx, (dest_lv, expected_tid) in enumerate(
        zip(dest_lvalues, dest_tids, strict=True)
      ):
        slot_lv = Lvalue(local=call_tmp, projections=(FieldProj(index=idx),))
        op, _ = self._coerce_operand(
          fb, CopyOperand(slot_lv), dest_tids[idx], expected_tid, span
        )
        fb.emit(AssignStmt(lvalue=dest_lv, rvalue=UseRvalue(op), span=span))
      return
    raise self._error(
      f"Multi-value destructuring of '{type(expr).__name__}' is not supported "
      "in Phase 1",
      expr,
    )

  def _lower_return(self, fb: _FunctionBuilder, stmt: ReturnNode) -> None:
    span = self._span(stmt)
    ret_t = self._interner.get(fb.return_type)
    if not stmt.expressions:
      fb.terminate(ReturnTerm())
      return

    if isinstance(ret_t, MultiReturnType):
      if len(stmt.expressions) == 1:
        expr = stmt.expressions[0]
        if isinstance(expr, MatchExprNode):
          self._lower_match(
            fb,
            expr,
            dest_lvalues=[Lvalue(local=0)],
            dest_type_ids=[fb.return_type],
          )
          if not fb.is_terminated():
            fb.terminate(ReturnTerm())
          return
        if isinstance(expr, CallNode):
          self._lower_call(fb, expr, dest_lvalue=Lvalue(local=0))
          if not fb.is_terminated():
            fb.terminate(ReturnTerm())
          return
      ops: list[Operand] = []
      for expr, slot_tid in zip(stmt.expressions, ret_t.types, strict=True):
        op, actual_tid = self._lower_expr(fb, expr, expected_tid=slot_tid)
        op, _ = self._coerce_operand(fb, op, actual_tid, slot_tid, span)
        ops.append(op)
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=0),
          rvalue=AggregateRvalue(
            aggregate_kind=MultiReturnAggregate(),
            fields=tuple(ops),
          ),
          span=span,
        )
      )
      fb.terminate(ReturnTerm())
      return

    expr = stmt.expressions[0]
    if isinstance(expr, MatchExprNode):
      self._lower_match(
        fb,
        expr,
        dest_lvalues=[Lvalue(local=0)],
        dest_type_ids=[fb.return_type],
      )
      if not fb.is_terminated():
        fb.terminate(ReturnTerm())
      return
    op, actual_tid = self._lower_expr(fb, expr, expected_tid=fb.return_type)
    op, _ = self._coerce_operand(fb, op, actual_tid, fb.return_type, span)
    fb.emit(
      AssignStmt(lvalue=Lvalue(local=0), rvalue=UseRvalue(op), span=span)
    )
    fb.terminate(ReturnTerm())

  def _lower_yield(self, fb: _FunctionBuilder, stmt: YieldNode) -> None:
    if not fb.match_stack:
      raise self._error(
        "Coroutine 'yield' is scheduled for Phase 6B; only match-block "
        "'yield' is supported in Phase 1",
        stmt,
      )
    span = self._span(stmt)
    target = fb.match_stack[-1]
    if len(target.dest_lvalues) == 1:
      dest_tid = target.dest_type_ids[0]
      dest_t = self._interner.get(dest_tid)
      if isinstance(dest_t, MultiReturnType) and len(stmt.expressions) > 1:
        ops: list[Operand] = []
        for expr, slot_tid in zip(
          stmt.expressions, dest_t.types, strict=True
        ):
          op, actual_tid = self._lower_expr(fb, expr, expected_tid=slot_tid)
          op, _ = self._coerce_operand(fb, op, actual_tid, slot_tid, span)
          ops.append(op)
        fb.emit(
          AssignStmt(
            lvalue=target.dest_lvalues[0],
            rvalue=AggregateRvalue(
              aggregate_kind=MultiReturnAggregate(),
              fields=tuple(ops),
            ),
            span=span,
          )
        )
      elif len(stmt.expressions) == 1:
        op, actual_tid = self._lower_expr(
          fb, stmt.expressions[0], expected_tid=dest_tid
        )
        op, _ = self._coerce_operand(fb, op, actual_tid, dest_tid, span)
        fb.emit(
          AssignStmt(
            lvalue=target.dest_lvalues[0], rvalue=UseRvalue(op), span=span
          )
        )
      else:
        raise self._error("Unsupported match yield arity", stmt)
    else:
      for expr, lv, tid in zip(
        stmt.expressions, target.dest_lvalues, target.dest_type_ids, strict=True
      ):
        op, actual_tid = self._lower_expr(fb, expr, expected_tid=tid)
        op, _ = self._coerce_operand(fb, op, actual_tid, tid, span)
        fb.emit(AssignStmt(lvalue=lv, rvalue=UseRvalue(op), span=span))
    target.reached = True
    fb.terminate(GotoTerm(target=target.merge_bb))

  def _lower_if(self, fb: _FunctionBuilder, stmt: IfNode) -> None:
    if stmt.bindings:
      raise self._error(
        "'if let' / 'if var' unwrap bindings are scheduled for Phase 2B", stmt
      )
    if stmt.condition is None or stmt.then_block is None:
      raise self._error("Malformed 'if' statement", stmt)

    cond_op, _ = self._lower_expr(
      fb, stmt.condition, expected_tid=self._interner.bool_id
    )
    then_bb = fb.new_block()
    else_bb = fb.new_block() if stmt.else_block is not None else None
    merge_bb = fb.new_block()

    fb.terminate(
      SwitchTerm(
        value=cond_op,
        targets=(SwitchTarget(value=1, target=then_bb),),
        otherwise=else_bb if else_bb is not None else merge_bb,
      )
    )

    merge_reached = else_bb is None

    fb.switch_to(then_bb)
    self._lower_block(fb, stmt.then_block)
    if not fb.is_terminated():
      merge_reached = True
      fb.terminate(GotoTerm(target=merge_bb))

    if else_bb is not None and stmt.else_block is not None:
      fb.switch_to(else_bb)
      if isinstance(stmt.else_block, IfNode):
        self._lower_if(fb, stmt.else_block)
      else:
        self._lower_block(fb, stmt.else_block)
      if not fb.is_terminated():
        merge_reached = True
        fb.terminate(GotoTerm(target=merge_bb))

    fb.switch_to(merge_bb)
    if not merge_reached:
      fb.terminate(UnreachableTerm())

  def _lower_while(self, fb: _FunctionBuilder, stmt: WhileNode) -> None:
    cond_bb = fb.new_block()
    body_bb = fb.new_block()
    exit_bb = fb.new_block()

    fb.terminate(GotoTerm(target=cond_bb))

    fb.switch_to(cond_bb)
    cond_op, _ = self._lower_expr(
      fb, stmt.condition, expected_tid=self._interner.bool_id
    )
    fb.terminate(
      SwitchTerm(
        value=cond_op,
        targets=(SwitchTarget(value=1, target=body_bb),),
        otherwise=exit_bb,
      )
    )

    fb.switch_to(body_bb)
    fb.loop_stack.append((cond_bb, exit_bb))
    self._lower_block(fb, stmt.block)
    fb.loop_stack.pop()
    if not fb.is_terminated():
      fb.terminate(GotoTerm(target=cond_bb))

    fb.switch_to(exit_bb)

  def _parse_range_args(
    self, call: CallNode
  ) -> tuple[ASTNode, ASTNode, ASTNode]:
    pos: list[ASTNode] = []
    named: dict[str, ASTNode] = {}
    for arg in call.arguments:
      if arg.name is not None:
        named[arg.name] = arg.expr
      else:
        pos.append(arg.expr)

    zero = LiteralNode(0, "int")
    one = LiteralNode(1, "int")
    start_e: ASTNode = zero
    stop_e: ASTNode = zero
    step_e: ASTNode = one

    if len(pos) == 1 and "start" not in named and "stop" not in named:
      stop_e = pos[0]
    elif len(pos) == 1 and "stop" in named:
      start_e = pos[0]
      stop_e = named["stop"]
    elif len(pos) == 2:
      start_e, stop_e = pos[0], pos[1]
    elif len(pos) == 3:
      start_e, stop_e, step_e = pos[0], pos[1], pos[2]
    elif len(pos) == 0:
      start_e = named.get("start", zero)
      stop_e = named["stop"]
    if "start" in named:
      start_e = named["start"]
    if "stop" in named:
      stop_e = named["stop"]
    if "step" in named:
      step_e = named["step"]
    return start_e, stop_e, step_e

  def _lower_for(self, fb: _FunctionBuilder, stmt: ForNode) -> None:
    if not (
      isinstance(stmt.iterable, CallNode)
      and isinstance(stmt.iterable.callee, IdentifierNode)
      and stmt.iterable.callee.name == "range"
    ):
      raise self._error(
        "Only 'for ... in range(...)' is supported in Phase 1 "
        "(array/map iteration is scheduled for Phase 4B)",
        stmt,
      )
    span = self._span(stmt)
    int_id = self._interner.int_id
    bool_id = self._interner.bool_id

    start_e, stop_e, step_e = self._parse_range_args(stmt.iterable)
    start_op, _ = self._lower_expr(fb, start_e, expected_tid=int_id)
    stop_op, _ = self._lower_expr(fb, stop_e, expected_tid=int_id)
    step_op, _ = self._lower_expr(fb, step_e, expected_tid=int_id)

    cur_loc = fb.alloc_local(int_id, mutable=True, span=span)
    stop_loc = fb.alloc_local(int_id, mutable=False, span=span)
    step_loc = fb.alloc_local(int_id, mutable=False, span=span)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=cur_loc), rvalue=UseRvalue(start_op), span=span
      )
    )
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=stop_loc), rvalue=UseRvalue(stop_op), span=span
      )
    )
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=step_loc), rvalue=UseRvalue(step_op), span=span
      )
    )

    # Guard against step == 0 (fail-fast parity with Python/Lua).
    is_zero = fb.alloc_local(bool_id, mutable=False, span=span)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=is_zero),
        rvalue=BinaryOpRvalue(
          op=BinOp.EQ,
          lhs=CopyOperand(Lvalue(local=step_loc)),
          rhs=ConstOperand(IntConst(0), int_id),
        ),
        span=span,
      )
    )
    zero_panic_bb = fb.new_block()
    check_bb = fb.new_block()
    pos_check_bb = fb.new_block()
    neg_check_bb = fb.new_block()
    body_bb = fb.new_block()
    step_bb = fb.new_block()
    exit_bb = fb.new_block()

    fb.terminate(
      SwitchTerm(
        value=CopyOperand(Lvalue(local=is_zero)),
        targets=(SwitchTarget(value=1, target=zero_panic_bb),),
        otherwise=check_bb,
      )
    )

    fb.switch_to(zero_panic_bb)
    fb.terminate(
      PanicTerm(
        message="range() step argument must not be zero",
        span=span,
      )
    )

    fb.switch_to(check_bb)
    is_pos = fb.alloc_local(bool_id, mutable=False, span=span)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=is_pos),
        rvalue=BinaryOpRvalue(
          op=BinOp.GT,
          lhs=CopyOperand(Lvalue(local=step_loc)),
          rhs=ConstOperand(IntConst(0), int_id),
        ),
        span=span,
      )
    )
    fb.terminate(
      SwitchTerm(
        value=CopyOperand(Lvalue(local=is_pos)),
        targets=(SwitchTarget(value=1, target=pos_check_bb),),
        otherwise=neg_check_bb,
      )
    )

    fb.switch_to(pos_check_bb)
    pos_ok = fb.alloc_local(bool_id, mutable=False, span=span)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=pos_ok),
        rvalue=BinaryOpRvalue(
          op=BinOp.LT,
          lhs=CopyOperand(Lvalue(local=cur_loc)),
          rhs=CopyOperand(Lvalue(local=stop_loc)),
        ),
        span=span,
      )
    )
    fb.terminate(
      SwitchTerm(
        value=CopyOperand(Lvalue(local=pos_ok)),
        targets=(SwitchTarget(value=1, target=body_bb),),
        otherwise=exit_bb,
      )
    )

    fb.switch_to(neg_check_bb)
    neg_ok = fb.alloc_local(bool_id, mutable=False, span=span)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=neg_ok),
        rvalue=BinaryOpRvalue(
          op=BinOp.GT,
          lhs=CopyOperand(Lvalue(local=cur_loc)),
          rhs=CopyOperand(Lvalue(local=stop_loc)),
        ),
        span=span,
      )
    )
    fb.terminate(
      SwitchTerm(
        value=CopyOperand(Lvalue(local=neg_ok)),
        targets=(SwitchTarget(value=1, target=body_bb),),
        otherwise=exit_bb,
      )
    )

    fb.switch_to(body_bb)
    fb.push_scope()
    if stmt.loop_var != "_":
      var_loc = fb.alloc_local(
        int_id, name=stmt.loop_var, mutable=stmt.is_mutable, span=span
      )
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=var_loc),
          rvalue=UseRvalue(CopyOperand(Lvalue(local=cur_loc))),
          span=span,
        )
      )
      fb.bind_local(stmt.loop_var, var_loc)
    fb.loop_stack.append((step_bb, exit_bb))
    self._lower_block_stmts(fb, stmt.block.statements)
    fb.loop_stack.pop()
    fb.pop_scope()
    if not fb.is_terminated():
      fb.terminate(GotoTerm(target=step_bb))

    fb.switch_to(step_bb)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=cur_loc),
        rvalue=BinaryOpRvalue(
          op=BinOp.ADD,
          lhs=CopyOperand(Lvalue(local=cur_loc)),
          rhs=CopyOperand(Lvalue(local=step_loc)),
        ),
        span=span,
      )
    )
    fb.terminate(GotoTerm(target=check_bb))

    fb.switch_to(exit_bb)

  def _eval_switch_pattern_value(self, pat: ASTNode) -> int:
    if isinstance(pat, LiteralNode):
      if pat.lit_type == "int":
        return int(pat.value)
      if pat.lit_type == "bool":
        return 1 if pat.value else 0
    if isinstance(pat, UnaryOpNode) and pat.op == "-":
      return -self._eval_switch_pattern_value(pat.expr)
    if isinstance(pat, MemberAccessNode) and isinstance(
      pat.receiver, IdentifierNode
    ):
      enum_entry = self._enum_defs.get(pat.receiver.name)
      if enum_entry is not None and pat.member in enum_entry[1]:
        td = self._type_defs[enum_entry[0]]
        if isinstance(td.kind, EnumDef):
          variant = td.kind.variants[enum_entry[1][pat.member]]
          if isinstance(variant.value, IntConst):
            return variant.value.value
    raise self._error(
      f"Match pattern '{type(pat).__name__}' is not supported in Phase 1", pat
    )

  def _lower_match(
    self,
    fb: _FunctionBuilder,
    node: MatchExprNode,
    *,
    dest_lvalues: list[Lvalue] | None,
    dest_type_ids: list[TypeId] | None,
  ) -> None:
    span = self._span(node)
    subj_op, subj_tid = self._lower_expr(fb, node.subject)
    subj_t = self._interner.get(subj_tid)
    if not isinstance(subj_t, (IntType, BoolType, EnumType)):
      raise self._error(
        f"Match subject type '{subj_t}' is not supported in Phase 1",
        node.subject,
      )

    merge_bb = fb.new_block()
    arm_blocks: list[tuple[MatchCaseNode, BlockId]] = []
    targets: list[SwitchTarget] = []
    wildcard_bb: BlockId | None = None

    for case in node.cases:
      arm_bb = fb.new_block()
      arm_blocks.append((case, arm_bb))
      is_wild = any(isinstance(p, EllipsisPatternNode) for p in case.patterns)
      if is_wild:
        if wildcard_bb is None:
          wildcard_bb = arm_bb
      else:
        for pat in case.patterns:
          val = self._eval_switch_pattern_value(pat)
          targets.append(SwitchTarget(value=val, target=arm_bb))

    if wildcard_bb is None:
      fallback_bb = fb.new_block()
      otherwise_bb = fallback_bb
    else:
      fallback_bb = None
      otherwise_bb = wildcard_bb

    fb.terminate(
      SwitchTerm(
        value=subj_op,
        targets=tuple(targets),
        otherwise=otherwise_bb,
      )
    )

    if fallback_bb is not None:
      fb.switch_to(fallback_bb)
      if self._ctx.is_exhaustive_match(node):
        fb.terminate(UnreachableTerm())
      else:
        fb.terminate(PanicTerm(message="non-exhaustive match", span=span))

    yield_target = (
      _MatchYieldTarget(
        dest_lvalues=dest_lvalues,
        dest_type_ids=dest_type_ids,
        merge_bb=merge_bb,
      )
      if dest_lvalues is not None and dest_type_ids is not None
      else None
    )
    merge_reached = False

    for case, arm_bb in arm_blocks:
      fb.switch_to(arm_bb)
      if isinstance(case.body, BlockNode):
        if yield_target is not None:
          fb.match_stack.append(yield_target)
          self._lower_block(fb, case.body)
          fb.match_stack.pop()
        else:
          self._lower_block(fb, case.body)
        if not fb.is_terminated():
          merge_reached = True
          fb.terminate(GotoTerm(target=merge_bb))
      else:
        if dest_lvalues is not None and dest_type_ids is not None:
          if len(dest_lvalues) == 1:
            if isinstance(case.body, MatchExprNode):
              self._lower_match(
                fb,
                case.body,
                dest_lvalues=dest_lvalues,
                dest_type_ids=dest_type_ids,
              )
            else:
              arm_op, arm_tid = self._lower_expr(
                fb, case.body, expected_tid=dest_type_ids[0]
              )
              arm_op, _ = self._coerce_operand(
                fb, arm_op, arm_tid, dest_type_ids[0], self._span(case.body)
              )
              fb.emit(
                AssignStmt(
                  lvalue=dest_lvalues[0],
                  rvalue=UseRvalue(arm_op),
                  span=self._span(case.body),
                )
              )
          else:
            self._lower_multi_expr_into(
              fb, case.body, dest_lvalues, dest_type_ids, self._span(case.body)
            )
        else:
          self._lower_expr(fb, case.body)
        if not fb.is_terminated():
          merge_reached = True
          fb.terminate(GotoTerm(target=merge_bb))

    if yield_target is not None and yield_target.reached:
      merge_reached = True

    fb.switch_to(merge_bb)
    if not merge_reached:
      fb.terminate(UnreachableTerm())

  def _lower_expr(
    self,
    fb: _FunctionBuilder,
    expr: ASTNode,
    *,
    expected_tid: TypeId | None = None,
  ) -> tuple[Operand, TypeId]:
    span = self._span(expr)

    if isinstance(expr, LiteralNode):
      if expr.lit_type == "int":
        return ConstOperand(IntConst(int(expr.value)), self._interner.int_id), (
          self._interner.int_id
        )
      if expr.lit_type == "float":
        return (
          ConstOperand(FloatConst(float(expr.value)), self._interner.float_id),
          self._interner.float_id,
        )
      if expr.lit_type == "bool":
        return (
          ConstOperand(BoolConst(bool(expr.value)), self._interner.bool_id),
          self._interner.bool_id,
        )
      raise self._error(
        f"Literal type '{expr.lit_type}' is not supported in Phase 1", expr
      )

    if isinstance(expr, IdentifierNode):
      lid = fb.lookup_local(expr.name)
      if lid is not None:
        return CopyOperand(Lvalue(local=lid)), fb.locals[lid].type_id
      glob = self._global_by_name.get(expr.name)
      if glob is not None:
        return CopyOperand(Lvalue(local=0, global_id=glob[0])), glob[1]
      raise self._error(f"Unknown identifier '{expr.name}'", expr)

    if isinstance(expr, UnaryOpNode):
      inner_op, inner_tid = self._lower_expr(fb, expr.expr)
      if expr.op == "+":
        return inner_op, inner_tid
      if expr.op == "-":
        tmp = fb.alloc_local(inner_tid, mutable=False, span=span)
        fb.emit(
          AssignStmt(
            lvalue=Lvalue(local=tmp),
            rvalue=UnaryOpRvalue(op=UnOp.NEG, operand=inner_op),
            span=span,
          )
        )
        return CopyOperand(Lvalue(local=tmp)), inner_tid
      if expr.op == "!":
        tmp = fb.alloc_local(self._interner.bool_id, mutable=False, span=span)
        fb.emit(
          AssignStmt(
            lvalue=Lvalue(local=tmp),
            rvalue=UnaryOpRvalue(op=UnOp.NOT, operand=inner_op),
            span=span,
          )
        )
        return CopyOperand(Lvalue(local=tmp)), self._interner.bool_id
      raise self._error(
        f"Unary operator '{expr.op}' is not supported in Phase 1", expr
      )

    if isinstance(expr, BinaryOpNode):
      return self._lower_binary_op(fb, expr)

    if isinstance(expr, TernaryExprNode):
      return self._lower_ternary(fb, expr, expected_tid=expected_tid)

    if isinstance(expr, CastExprNode):
      target_sema = self._ctx.get_type(expr)
      target_tid = self._intern_sema_type(target_sema, expr)
      src_op, src_tid = self._lower_expr(fb, expr.expr)
      if src_tid == target_tid:
        return src_op, target_tid
      tmp = fb.alloc_local(target_tid, mutable=False, span=span)
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=tmp),
          rvalue=CastRvalue(operand=src_op, target_type=target_tid),
          span=span,
        )
      )
      return CopyOperand(Lvalue(local=tmp)), target_tid

    if isinstance(expr, MemberAccessNode):
      if isinstance(expr.receiver, IdentifierNode):
        enum_entry = self._enum_defs.get(expr.receiver.name)
        if enum_entry is not None and expr.member in enum_entry[1]:
          enum_tid = self._interner.intern(EnumType(def_id=enum_entry[0]))
          return (
            ConstOperand(
              EnumVariantConst(
                def_id=enum_entry[0],
                variant=expr.member,
              ),
              enum_tid,
            ),
            enum_tid,
          )
      raise self._error(
        f"Member access '.{expr.member}' is not supported in Phase 1", expr
      )

    if isinstance(expr, CallNode):
      return self._lower_call(fb, expr, dest_lvalue=None)

    if isinstance(expr, MatchExprNode):
      res_sema = self._ctx.get_type(expr)
      res_tid = (
        expected_tid
        if expected_tid is not None
        else self._intern_sema_type(res_sema, expr)
      )
      res_loc = fb.alloc_local(res_tid, mutable=True, span=span)
      self._lower_match(
        fb,
        expr,
        dest_lvalues=[Lvalue(local=res_loc)],
        dest_type_ids=[res_tid],
      )
      return CopyOperand(Lvalue(local=res_loc)), res_tid

    raise self._error(
      f"Expression '{type(expr).__name__}' is not supported in Phase 1", expr
    )

  def _lower_binary_op(
    self, fb: _FunctionBuilder, expr: BinaryOpNode
  ) -> tuple[Operand, TypeId]:
    span = self._span(expr)
    bool_id = self._interner.bool_id

    if expr.op in ("&&", "||"):
      res_loc = fb.alloc_local(bool_id, mutable=True, span=span)
      lhs_op, _ = self._lower_expr(fb, expr.left, expected_tid=bool_id)
      rhs_bb = fb.new_block()
      short_bb = fb.new_block()
      merge_bb = fb.new_block()

      if expr.op == "&&":
        fb.terminate(
          SwitchTerm(
            value=lhs_op,
            targets=(SwitchTarget(value=1, target=rhs_bb),),
            otherwise=short_bb,
          )
        )
        short_val = False
      else:
        fb.terminate(
          SwitchTerm(
            value=lhs_op,
            targets=(SwitchTarget(value=1, target=short_bb),),
            otherwise=rhs_bb,
          )
        )
        short_val = True

      fb.switch_to(short_bb)
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=res_loc),
          rvalue=UseRvalue(ConstOperand(BoolConst(short_val), bool_id)),
          span=span,
        )
      )
      fb.terminate(GotoTerm(target=merge_bb))

      fb.switch_to(rhs_bb)
      rhs_op, _ = self._lower_expr(fb, expr.right, expected_tid=bool_id)
      fb.emit(
        AssignStmt(
          lvalue=Lvalue(local=res_loc),
          rvalue=UseRvalue(rhs_op),
          span=span,
        )
      )
      fb.terminate(GotoTerm(target=merge_bb))

      fb.switch_to(merge_bb)
      return CopyOperand(Lvalue(local=res_loc)), bool_id

    bin_op = _BINOP_MAP.get(expr.op)
    if bin_op is None:
      raise self._error(
        f"Binary operator '{expr.op}' is not supported in Phase 1", expr
      )

    lhs_op, lhs_tid = self._lower_expr(fb, expr.left)
    rhs_op, rhs_tid = self._lower_expr(fb, expr.right)
    lhs_t = self._interner.get(lhs_tid)
    rhs_t = self._interner.get(rhs_tid)

    operand_tid = lhs_tid
    if isinstance(lhs_t, FloatType) or isinstance(rhs_t, FloatType):
      operand_tid = self._interner.float_id
      lhs_op, lhs_tid = self._coerce_operand(
        fb, lhs_op, lhs_tid, operand_tid, span
      )
      rhs_op, rhs_tid = self._coerce_operand(
        fb, rhs_op, rhs_tid, operand_tid, span
      )

    is_cmp = bin_op in (
      BinOp.EQ,
      BinOp.NE,
      BinOp.LT,
      BinOp.LE,
      BinOp.GT,
      BinOp.GE,
    )
    res_tid = bool_id if is_cmp else operand_tid
    tmp = fb.alloc_local(res_tid, mutable=False, span=span)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=tmp),
        rvalue=BinaryOpRvalue(op=bin_op, lhs=lhs_op, rhs=rhs_op),
        span=span,
      )
    )
    return CopyOperand(Lvalue(local=tmp)), res_tid

  def _lower_ternary(
    self,
    fb: _FunctionBuilder,
    expr: TernaryExprNode,
    *,
    expected_tid: TypeId | None,
  ) -> tuple[Operand, TypeId]:
    span = self._span(expr)
    res_sema = self._ctx.get_type(expr)
    res_tid = (
      expected_tid
      if expected_tid is not None
      else self._intern_sema_type(res_sema, expr)
    )
    res_loc = fb.alloc_local(res_tid, mutable=True, span=span)

    cond_op, _ = self._lower_expr(
      fb, expr.condition, expected_tid=self._interner.bool_id
    )
    true_bb = fb.new_block()
    false_bb = fb.new_block()
    merge_bb = fb.new_block()

    fb.terminate(
      SwitchTerm(
        value=cond_op,
        targets=(SwitchTarget(value=1, target=true_bb),),
        otherwise=false_bb,
      )
    )

    fb.switch_to(true_bb)
    t_op, t_tid = self._lower_expr(fb, expr.true_expr, expected_tid=res_tid)
    t_op, _ = self._coerce_operand(fb, t_op, t_tid, res_tid, span)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=res_loc), rvalue=UseRvalue(t_op), span=span
      )
    )
    fb.terminate(GotoTerm(target=merge_bb))

    fb.switch_to(false_bb)
    f_op, f_tid = self._lower_expr(fb, expr.false_expr, expected_tid=res_tid)
    f_op, _ = self._coerce_operand(fb, f_op, f_tid, res_tid, span)
    fb.emit(
      AssignStmt(
        lvalue=Lvalue(local=res_loc), rvalue=UseRvalue(f_op), span=span
      )
    )
    fb.terminate(GotoTerm(target=merge_bb))

    fb.switch_to(merge_bb)
    return CopyOperand(Lvalue(local=res_loc)), res_tid

  def _lower_assert(
    self, fb: _FunctionBuilder, call: CallNode
  ) -> tuple[Operand, TypeId]:
    span = self._span(call)
    msg = "assertion failed"
    if len(call.arguments) >= 2:
      msg_expr = call.arguments[1].expr
      if isinstance(msg_expr, LiteralNode) and msg_expr.lit_type == "string":
        msg = str(msg_expr.value)
    cond_expr = call.arguments[0].expr
    if isinstance(cond_expr, LiteralNode) and cond_expr.lit_type == "bool":
      if not cond_expr.value:
        fb.terminate(PanicTerm(message=msg, span=span))
        return (
          ConstOperand(VoidConst(), self._interner.void_id),
          self._interner.void_id,
        )
      return (
        ConstOperand(VoidConst(), self._interner.void_id),
        self._interner.void_id,
      )

    cond_op, _ = self._lower_expr(
      fb, cond_expr, expected_tid=self._interner.bool_id
    )
    ok_bb = fb.new_block()
    fail_bb = fb.new_block()
    fb.terminate(
      SwitchTerm(
        value=cond_op,
        targets=(SwitchTarget(value=1, target=ok_bb),),
        otherwise=fail_bb,
      )
    )
    fb.switch_to(fail_bb)
    fb.terminate(PanicTerm(message=msg, span=span))
    fb.switch_to(ok_bb)
    return (
      ConstOperand(VoidConst(), self._interner.void_id),
      self._interner.void_id,
    )

  def _lower_call(
    self,
    fb: _FunctionBuilder,
    call: CallNode,
    *,
    dest_lvalue: Lvalue | None,
  ) -> tuple[Operand, TypeId]:
    span = self._span(call)
    if not isinstance(call.callee, IdentifierNode):
      raise self._error(
        "Only direct free-function calls and built-in assert() are supported "
        "in Phase 1",
        call,
      )
    callee_name = call.callee.name
    if callee_name == "assert":
      return self._lower_assert(fb, call)

    fn_entry = self._func_by_name.get(callee_name)
    if fn_entry is None:
      raise self._error(
        f"Callee '{callee_name}' is not supported in Phase 1", call
      )
    fid, fn_decl, sema_fn = fn_entry
    param_tids = [
      self._intern_sema_type(pt, fn_decl) for pt in sema_fn.param_types
    ]
    ret_tid = self._intern_sema_type(sema_fn.return_type, fn_decl)

    call_res = self._ctx.get_call(call)
    slot_ops: dict[int, Operand] = {}

    if (
      call_res is not None
      and call_res.resolved_arguments is not None
      and call_res.eval_order_slots
    ):
      for slot in call_res.eval_order_slots:
        arg_expr = call_res.resolved_arguments[slot]
        op, actual_tid = self._lower_expr(
          fb, arg_expr, expected_tid=param_tids[slot]
        )
        op, _ = self._coerce_operand(fb, op, actual_tid, param_tids[slot], span)
        # Materialize into a temporary so subsequent side-effecting args
        # cannot mutate a local/global before the call executes.
        if not isinstance(op, ConstOperand):
          tmp = fb.alloc_local(param_tids[slot], mutable=False, span=span)
          fb.emit(
            AssignStmt(
              lvalue=Lvalue(local=tmp), rvalue=UseRvalue(op), span=span
            )
          )
          op = CopyOperand(Lvalue(local=tmp))
        slot_ops[slot] = op
    else:
      for idx, arg in enumerate(call.arguments):
        op, actual_tid = self._lower_expr(
          fb, arg.expr, expected_tid=param_tids[idx]
        )
        op, _ = self._coerce_operand(fb, op, actual_tid, param_tids[idx], span)
        if not isinstance(op, ConstOperand):
          tmp = fb.alloc_local(param_tids[idx], mutable=False, span=span)
          fb.emit(
            AssignStmt(
              lvalue=Lvalue(local=tmp), rvalue=UseRvalue(op), span=span
            )
          )
          op = CopyOperand(Lvalue(local=tmp))
        slot_ops[idx] = op

    # Fill omitted default parameters in declaration order.
    for slot, param_node in enumerate(fn_decl.parameters):
      if slot in slot_ops:
        continue
      if param_node.default_expr is None:
        raise self._error(
          f"Missing argument for parameter '{param_node.name}' in call to "
          f"'{callee_name}'",
          call,
        )
      op, actual_tid = self._lower_expr(
        fb, param_node.default_expr, expected_tid=param_tids[slot]
      )
      op, _ = self._coerce_operand(fb, op, actual_tid, param_tids[slot], span)
      slot_ops[slot] = op

    ordered_args = tuple(slot_ops[i] for i in range(len(param_tids)))
    dest = dest_lvalue
    if dest is None:
      dest_loc = fb.alloc_local(ret_tid, mutable=True, span=span)
      dest = Lvalue(local=dest_loc)
    next_bb = fb.new_block()
    fb.terminate(
      CallTerm(
        callee=DirectCallee(func_id=fid),
        args=ordered_args,
        dest=dest,
        next_block=next_bb,
        span=span,
      )
    )
    fb.switch_to(next_bb)
    return CopyOperand(dest), ret_tid

  def lower(self) -> MirProgram:
    reachable = self._compute_reachable_names()
    self._register_declarations(reachable)
    functions = tuple(
      self._lower_function(fid, decl, sema_fn)
      for fid, decl, sema_fn in self._func_entries
    )
    entry_point: FuncId | None = None
    for fid, decl, _ in self._func_entries:
      if decl.name == "main":
        entry_point = fid
        break
    return MirProgram(
      types=tuple(self._interner.types),
      type_defs=tuple(self._type_defs),
      globals=tuple(self._globals),
      init_globals=None,
      functions=functions,
      entry_point=entry_point,
    )


def lower_program(
  program: ProgramNode,
  ctx: SemanticContext,
  *,
  source_file: str = "<input>",
  only_functions: set[str] | None = None,
) -> MirProgram:
  """Lowers a type-checked Sapphire `ProgramNode` into a `MirProgram`."""
  return _MirLowerer(
    program, ctx, source_file=source_file, only_functions=only_functions
  ).lower()


def lower_source(
  source: str,
  *,
  source_file: str = "<input>",
  only_functions: set[str] | None = None,
) -> MirProgram:
  """Parses, type-checks, and lowers Sapphire source into a `MirProgram`."""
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

  return lower_program(
    ast,
    checker.context,
    source_file=source_file,
    only_functions=only_functions,
  )


def lower_file(
  source_file: str, *, only_functions: set[str] | None = None
) -> MirProgram:
  """Reads, parses, type-checks, and lowers a `.sp` file into a `MirProgram`."""
  with open(source_file, encoding="utf-8") as fh:
    source = fh.read()
  return lower_source(
    source, source_file=source_file, only_functions=only_functions
  )
