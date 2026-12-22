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

from pathlib import Path
from typing import override

from antlr4 import CommonTokenStream, InputStream

from sapphire.common.errors import SapphireSyntaxError
from sapphire.parser.ast import (
  ASTNode,
  EnumDeclNode,
  FuncDeclNode,
  IdentifierNode,
  LiteralNode,
  MemberAccessNode,
  ProgramNode,
  UnaryOpNode,
  VarDeclNode,
)
from sapphire.parser.ast_builder import ASTBuilder
from sapphire.parser.error_listener import CustomErrorListener
from sapphire.parser.gen.SapphireLexer import SapphireLexer
from sapphire.parser.gen.SapphireParser import SapphireParser
from sapphire.semantics.semantic_context import SemanticContext
from sapphire.semantics.type_checker import SemanticError, TypeChecker
from sapphire.semantics.types import EnumType as SemaEnumType
from sapphire.semantics.types import FunctionType as SemaFunctionType
from sapphire.semantics.types import MultiReturnType as SemaMultiReturnType
from sapphire.semantics.types import NoneType as SemaNoneType
from sapphire.semantics.types import PrimitiveType as SemaPrimitiveType
from sapphire.semantics.types import Type as SemaType

from .lowerer_expr import _MirExprLoweringMixin
from .lowerer_state import (
  MirLoweringError,
  _collect_ast_names,
  _FunctionBuilder,
  _make_span,
  _TypeInterner,
)
from .lowerer_stmt import _MirStmtLoweringMixin
from .schema import (
  AssignStmt,
  BoolConst,
  CastRvalue,
  ConstOperand,
  ConstValue,
  CopyOperand,
  EnumDef,
  EnumType,
  EnumVariantConst,
  EnumVariantDef,
  FloatConst,
  FloatType,
  FuncId,
  FunctionType,
  GlobalId,
  IntConst,
  IntType,
  Lvalue,
  MirFunction,
  MirGlobal,
  MirProgram,
  MirSpan,
  MirTypeDef,
  MultiReturnType,
  NormalFunc,
  Operand,
  ReturnTerm,
  TestFunc,
  TypeDefId,
  TypeId,
  UnreachableTerm,
  VoidType,
)


class _MirLowerer(_MirStmtLoweringMixin, _MirExprLoweringMixin):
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
      worklist.extend(ref for ref in refs if ref not in reachable)
    return reachable

  @override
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

  def _eval_const_expr(self, expr: ASTNode, expected_tid: TypeId) -> ConstValue:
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
        return EnumVariantConst(def_id=enum_entry[0], variant=expr.member)
    raise self._error(
      "Module global initializer must be a scalar or int-enum constant in "
      "Phase 1",
      expr,
    )

  def _register_enum_decl(
    self, decl: EnumDeclNode, reachable: set[str] | None
  ) -> None:
    if reachable is not None and decl.name not in reachable:
      return
    sema_sym = self._ctx.symbol_table.lookup(decl.name)
    sema_enum = sema_sym.symbol_type if sema_sym is not None else None
    if isinstance(sema_enum, SemaEnumType) and sema_enum.value_type != "int":
      if reachable is not None:
        return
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

  def _register_global_decl(
    self, decl: VarDeclNode, reachable: set[str] | None
  ) -> None:
    for idx, gname in enumerate(decl.names):
      if reachable is not None and gname not in reachable:
        continue
      sym = self._ctx.symbol_table.lookup(gname)
      sema_t = sym.symbol_type if sym is not None else None
      tid = self._intern_sema_type(sema_t, decl)
      init_expr = decl.exprs[idx] if idx < len(decl.exprs) else None
      init_const = (
        self._eval_const_expr(init_expr, tid) if init_expr is not None else None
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

  def _register_func_decl(
    self, decl: FuncDeclNode, reachable: set[str] | None
  ) -> None:
    if reachable is not None and decl.name not in reachable:
      return
    if decl.type_params:
      raise self._error(
        f"Generic function '{decl.name}' is scheduled for Phase 2A", decl
      )
    for ann in decl.annotations:
      if ann.name != "test":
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

  def _register_declarations(self, reachable: set[str] | None) -> None:
    if self._program.imports and reachable is None:
      raise self._error(
        "Cross-module imports are scheduled for Phase 2A",
        self._program.imports[0],
      )

    # Pass 1a: integer-backed enums (must precede globals/functions using them).
    for decl in self._program.declarations:
      if isinstance(decl, EnumDeclNode):
        self._register_enum_decl(decl, reachable)

    # Pass 1b: module-level scalar/enum globals & top-level functions.
    for decl in self._program.declarations:
      if isinstance(decl, EnumDeclNode):
        continue
      if isinstance(decl, VarDeclNode):
        self._register_global_decl(decl, reachable)
      elif isinstance(decl, FuncDeclNode):
        self._register_func_decl(decl, reachable)
      elif reachable is None:
        raise self._error(
          f"Declaration '{type(decl).__name__}' is not supported in Phase 1",
          decl,
        )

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
  source = Path(source_file).read_text(encoding="utf-8")
  return lower_source(
    source, source_file=source_file, only_functions=only_functions
  )
