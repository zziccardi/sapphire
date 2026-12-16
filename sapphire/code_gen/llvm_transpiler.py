"""Experimental LLVM IR placeholder backend for Sapphire ASTs.

Status:
  This module is an experimental proof-of-concept placeholder using `llvmlite`.
  It is intentionally NOT maintained to track new Sapphire language features;
  production native compilation will be implemented in the planned Rust-based
  compiler targeting LLVM IR directly.

  Current minimal scope covers top-level declarations, functions, primitive
  types (`int` -> `i64`, `float` -> `double`, `bool` -> `i1`, `void`),
  stack-allocated local variables (`alloca` / `load` / `store`), integer/float
  arithmetic with implicit type promotion, basic block termination safeguards,
  and simple struct aggregate types. Unimplemented features raise
  `NotImplementedError`.

Key benefits of outputting to LLVM IR:
  1. Ahead-of-time (AOT) native compilation:
    Allows compiling Sapphire programs directly into optimized machine code and
    native standalone executables (via `clang` or `llc`), bypassing interpreter
    overhead.
  2. Just-in-time (JIT) execution:
    Enables high-performance in-memory execution via `llvmlite.binding` or
    LLVM's MCJIT/ORCJIT engine.
  3. Production-grade LLVM optimization passes:
    Unlocks LLVM's optimizer suite (e.g. `mem2reg` for promoting stack allocas
    to SSA registers, auto-vectorization, dead-code elimination, and loop
    unrolling).
  4. Hardware portability & C interop:
    Targets any architecture supported by LLVM (x86_64, ARM64/Apple Silicon,
    RISC-V, WebAssembly) and enables low-overhead C ABI interoperability.

Sample generated LLVM IR:
  Given Sapphire source code:
    ```
    func add(a: int, b: int): int {
      return a + b;
    }
    ```

  Generated LLVM IR output:
    ```
    ; ModuleID = "sapphire_module"
    target triple = "arm64-apple-macosx14.0.0"

    define i64 @"add"(i64 %"a", i64 %"b") {
    entry:
      %"a.1" = alloca i64
      store i64 %"a", i64* %"a.1"
      %"b.1" = alloca i64
      store i64 %"b", i64* %"b.1"
      %"a_val" = load i64, i64* %"a.1"
      %"b_val" = load i64, i64* %"b.1"
      %"addtmp" = add i64 %"a_val", %"b_val"
      ret i64 %"addtmp"
    }
    ```
"""
from typing import Any, override

from sapphire.code_gen.base_transpiler import BaseTranspiler
from sapphire.code_gen.transpiler_registry import TranspilerRegistry
from sapphire.parser.ast import (
  AssignmentNode,
  ASTNode,
  BasicTypeNode,
  BinaryOpNode,
  BlockNode,
  ExprStmtNode,
  FuncDeclNode,
  IdentifierNode,
  LiteralNode,
  ProgramNode,
  ReturnNode,
  StructDeclNode,
  VarDeclNode,
)

ir: Any
try:
  from llvmlite import ir
except ImportError:  # pragma: no cover
  ir = None

try:
  import llvmlite.binding as llvm

  llvm.initialize_native_target()
  llvm.initialize_native_asmprinter()
  DEFAULT_TRIPLE = llvm.get_default_triple()
except Exception:  # pragma: no cover
  DEFAULT_TRIPLE = "x86_64-pc-linux-gnu"


@TranspilerRegistry.register(
  aliases=["llvm", "llvmir", "ir"],
  display_name="LLVM IR",
  default_extension=".ll",
)
class LLVMTranspiler(BaseTranspiler):
  """Transpiles a type-checked Sapphire AST into LLVM IR."""

  def __init__(
    self,
    module_name="sapphire_module",
    target_triple=None,
    semantic_context: Any = None,
  ):
    if ir is None:  # pragma: no cover
      raise ImportError(
        "The experimental LLVM backend requires 'llvmlite'. "
        "Install it with: pip install 'sapphire-lang[llvm]'"
      )
    super().__init__(semantic_context=semantic_context)
    # 1. Initialize an isolated LLVM context and module per transpiler instance
    self.context = ir.Context()
    self.module = ir.Module(name=module_name, context=self.context)
    self.module.triple = target_triple or DEFAULT_TRIPLE

    # 2. Type-mapping & symbol table cache
    self.struct_types: dict[str, Any] = {}
    self.struct_field_types: dict[str, list] = {}
    self.named_values: dict[str, Any] = {}
    self.builder: Any = None
    self.current_function: Any | None = None

    # Primitive type mapping
    self.int_type = ir.IntType(64)
    self.float_type = ir.DoubleType()
    self.bool_type = ir.IntType(1)
    self.void_type = ir.VoidType()

  # -------------------------------------------------------------------------
  # Core BaseTranspiler interface implementation
  # -------------------------------------------------------------------------

  @override
  def transpile(self, program: ProgramNode) -> str:
    """Transpiles a Sapphire ProgramNode into LLVM IR string representation."""
    if self.semantic_context is None and program.semantic_context is not None:
      self.semantic_context = program.semantic_context
    return self.visit(program)

  @override
  def emit(self, text: str) -> None:
    pass

  @override
  def newline(self) -> None:
    pass

  @override
  def indent(self) -> None:
    pass

  @override
  def dedent(self) -> None:
    pass

  @override
  def get_output(self) -> str:
    return str(self.module)

  # -------------------------------------------------------------------------
  # AST visitor dispatcher
  # -------------------------------------------------------------------------

  @override
  def visit(self, node: ASTNode | None) -> Any:
    if node is None:
      return None
    method_name = f"visit_{type(node).__name__}"
    visitor = getattr(self, method_name, self.generic_visit)
    return visitor(node)

  @override
  def generic_visit(self, node: ASTNode) -> Any:
    raise NotImplementedError(
      f"AST node '{type(node).__name__}' is not supported by the experimental "
      "LLVM transpiler backend yet."
    )

  # -------------------------------------------------------------------------
  # Helper utilities
  # -------------------------------------------------------------------------

  def get_llvm_type(self, type_node: Any) -> Any:
    """Maps Sapphire AST type nodes or semantic Type objects to LLVM IR types.
    """
    if type_node is None:
      return self.void_type

    if isinstance(type_node, BasicTypeNode):
      if type_node.type_args:
        raise NotImplementedError(
          f"Generic type '{type_node.name}<...>' is not supported by the "
          "experimental LLVM backend yet."
        )
      type_name = type_node.name
    else:
      type_name = str(type_node)

    if type_name == "int":
      return self.int_type
    elif type_name == "float":
      return self.float_type
    elif type_name == "bool":
      return self.bool_type
    elif type_name == "void":
      return self.void_type
    elif type_name in self.struct_types:
      return self.struct_types[type_name].as_pointer()

    raise NotImplementedError(f"Unsupported type: {type_name}")

  def _infer_expr_llvm_type(self, expr: Any) -> Any:
    """Infers an LLVM IR type from an expression's semantic type or literal
    kind.
    """
    if expr is None:
      return None
    inferred = self.get_inferred_type(expr)
    if inferred is not None:
      return self.get_llvm_type(inferred)
    if isinstance(expr, LiteralNode):
      if expr.lit_type == "bool" or isinstance(expr.value, bool):
        return self.bool_type
      if expr.lit_type == "int" or isinstance(expr.value, int):
        return self.int_type
      if expr.lit_type == "float" or isinstance(expr.value, float):
        return self.float_type
    return None

  def _zero_constant(self, llvm_type: Any) -> Any:
    """Returns the Sapphire default zero constant for *llvm_type*."""
    if llvm_type == self.int_type:
      return ir.Constant(self.int_type, 0)
    if llvm_type == self.float_type:
      return ir.Constant(self.float_type, 0.0)
    if llvm_type == self.bool_type:
      return ir.Constant(self.bool_type, 0)
    if isinstance(llvm_type, ir.PointerType):
      return ir.Constant(llvm_type, None)
    return ir.Constant(llvm_type, None)

  def _match_type(self, val: Any, target_type: Any) -> Any:
    """Helper to convert values when types differ (e.g. sitofp for int->float).
    """
    if val.type == target_type:
      return val
    if val.type == self.int_type and target_type == self.float_type:
      return self.builder.sitofp(val, self.float_type, name="sitofp_tmp")
    raise NotImplementedError(
      f"Unsupported implicit LLVM type conversion from '{val.type}' "
      f"to '{target_type}'."
    )

  def _emit_binary_op(self, op: str, lhs: Any, rhs: Any) -> Any:
    """Emits an LLVM arithmetic or comparison instruction for *op*."""
    # Type promotion if operating on mixed int and float
    if lhs.type == self.float_type and rhs.type == self.int_type:
      rhs = self.builder.sitofp(rhs, self.float_type, name="conv_rhs")
    elif lhs.type == self.int_type and rhs.type == self.float_type:
      lhs = self.builder.sitofp(lhs, self.float_type, name="conv_lhs")

    is_float = lhs.type == self.float_type or rhs.type == self.float_type

    if op == "+":
      return (
        self.builder.fadd(lhs, rhs, name="faddtmp")
        if is_float
        else self.builder.add(lhs, rhs, name="addtmp")
      )
    elif op == "-":
      return (
        self.builder.fsub(lhs, rhs, name="fsubtmp")
        if is_float
        else self.builder.sub(lhs, rhs, name="subtmp")
      )
    elif op == "*":
      return (
        self.builder.fmul(lhs, rhs, name="fmultmp")
        if is_float
        else self.builder.mul(lhs, rhs, name="multmp")
      )
    elif op == "/":
      return (
        self.builder.fdiv(lhs, rhs, name="fdivtmp")
        if is_float
        else self.builder.sdiv(lhs, rhs, name="sdivtmp")
      )
    elif op == "%":
      return (
        self.builder.frem(lhs, rhs, name="fremtmp")
        if is_float
        else self.builder.srem(lhs, rhs, name="sremtmp")
      )
    elif op in ("==", "!=", "<", "<=", ">", ">="):
      if is_float:
        if op == "!=":
          return self.builder.fcmp_unordered("!=", lhs, rhs, name="cmptmp")
        return self.builder.fcmp_ordered(op, lhs, rhs, name="cmptmp")
      return self.builder.icmp_signed(op, lhs, rhs, name="cmptmp")

    raise NotImplementedError(f"Unsupported binary operator: {op}")

  # -------------------------------------------------------------------------
  # Top-level declarations
  # -------------------------------------------------------------------------

  def visit_ProgramNode(self, node: ProgramNode) -> str:
    if node.imports:
      raise NotImplementedError(
        "Module imports are not supported by the experimental LLVM backend yet."
      )
    if node.export_block is not None:
      raise NotImplementedError(
        "Module export blocks are not supported by the experimental LLVM "
        "backend yet."
      )
    for declaration in node.declarations:
      self.visit(declaration)
    return str(self.module)

  @override
  def visit_StructDeclNode(self, node: StructDeclNode) -> Any:
    """Lowers a Sapphire struct (including parent fields) into a flat LLVM
    aggregate type.
    """
    if node.is_prototype:
      raise NotImplementedError(
        f"Prototype struct '{node.name}' is not supported by the experimental "
        "LLVM backend yet."
      )
    if node.type_params:
      raise NotImplementedError(
        f"Generic struct '{node.name}' is not supported by the experimental "
        "LLVM backend yet."
      )
    struct_name = node.name
    llvm_struct = self.module.context.get_identified_type(
      f"struct.{struct_name}"
    )

    field_types = []
    for parent_name in node.parent_names or []:
      if parent_name not in self.struct_field_types:
        raise NotImplementedError(
          f"Parent struct '{parent_name}' must be declared before child "
          f"struct '{struct_name}' in LLVM backend."
        )
      field_types.extend(self.struct_field_types[parent_name])

    for field in node.fields:
      if field.is_static:
        continue
      f_type = field.field_type
      if f_type is not None:
        field_types.append(self.get_llvm_type(f_type))
      else:
        inferred_llvm = self._infer_expr_llvm_type(field.default_expr)
        if inferred_llvm is None:
          raise NotImplementedError(
            "Cannot infer LLVM type for struct field "
            f"'{struct_name}.{field.name}'."
          )
        field_types.append(inferred_llvm)

    llvm_struct.set_body(*field_types)
    self.struct_types[struct_name] = llvm_struct
    self.struct_field_types[struct_name] = list(field_types)
    return llvm_struct

  @override
  def visit_FuncDeclNode(self, node: FuncDeclNode) -> Any:
    """Lowers a Sapphire function declaration or `@extern` prototype into LLVM
    IR.
    """
    if node.type_params:
      raise NotImplementedError(
        f"Generic function '{node.name}' is not supported by the experimental "
        "LLVM backend yet."
      )
    if node.base_initializers:
      raise NotImplementedError(
        f"Base initializers on '{node.name}' are not supported by the "
        "experimental LLVM backend yet."
      )
    return_types = node.return_types
    if len(return_types) > 1:
      raise NotImplementedError(
        "Multiple return values are not supported by the experimental LLVM "
        "backend yet."
      )
    ret_type_node = return_types[0] if return_types else node.return_type
    return_type = self.get_llvm_type(ret_type_node)
    params = node.parameters
    for p in params:
      if p.is_mutable:
        raise NotImplementedError(
          f"Mutable 'var' parameter '{p.name}' is not supported by the "
          "experimental LLVM backend yet."
        )
      if p.default_expr is not None:
        raise NotImplementedError(
          f"Default value for parameter '{p.name}' is not supported by the "
          "experimental LLVM backend yet."
        )
    param_types = [self.get_llvm_type(p.param_type) for p in params]

    extern_ann = next((a for a in node.annotations if a.name == "extern"), None)
    llvm_name = (
      extern_ann.arg if extern_ann and extern_ann.arg else node.name
    )

    func_type = ir.FunctionType(return_type, param_types)
    func = ir.Function(self.module, func_type, name=llvm_name)
    for i, param in enumerate(params):
      func.args[i].name = param.name

    # External declarations emit `declare ...` prototypes without a body.
    if extern_ann is not None or node.body is None:
      return func

    self.current_function = func

    # Clear symbol table for local function scope
    self.named_values.clear()

    # Create the entry basic block and IRBuilder
    entry_block = func.append_basic_block(name="entry")
    self.builder = ir.IRBuilder(entry_block)

    # Allocate stack slots (`alloca`) for parameters and store arguments
    for i, param in enumerate(params):
      alloca = self.builder.alloca(param_types[i], name=param.name)
      self.builder.store(func.args[i], alloca)
      self.named_values[param.name] = alloca

    # Visit function body block
    if node.body:
      self.visit(node.body)

    # Guarantee basic block termination if not already terminated
    if not self.builder.block.is_terminated:
      if return_type == self.void_type:
        self.builder.ret_void()
      elif return_type == self.int_type:
        self.builder.ret(ir.Constant(self.int_type, 0))
      elif return_type == self.float_type:
        self.builder.ret(ir.Constant(self.float_type, 0.0))
      elif return_type == self.bool_type:
        self.builder.ret(ir.Constant(self.bool_type, 0))
      elif isinstance(return_type, ir.PointerType):
        self.builder.ret(ir.Constant(return_type, None))
      else:
        self.builder.ret_void()

    self.builder = None
    self.current_function = None
    return func

  # -------------------------------------------------------------------------
  # Statements
  # -------------------------------------------------------------------------

  @override
  def visit_BlockNode(self, node: BlockNode) -> Any:
    prev_named = self.named_values.copy()
    last_val = None
    try:
      for stmt in node.statements:
        if self.builder and self.builder.block.is_terminated:
          break
        last_val = self.visit(stmt)
    finally:
      self.named_values = prev_named
    return last_val

  @override
  def visit_ExprStmtNode(self, node: ExprStmtNode) -> Any:
    return self.visit(node.expr)

  @override
  def visit_VarDeclNode(self, node: VarDeclNode) -> Any:
    """Allocates a stack slot for a local variable, inferring type and
    zero-initializing.
    """
    if self.builder is None:
      raise NotImplementedError(
        "Top-level module variables are not supported by the "
        "experimental LLVM backend yet."
      )
    names = node.names
    if len(names) > 1:
      raise NotImplementedError(
        "Multi-variable declarations are not supported by the experimental "
        "LLVM backend yet."
      )
    name = names[0] if names else ""

    val_type = node.val_type
    init_expr = node.expr
    init_val = self.visit(init_expr) if init_expr is not None else None

    if val_type is not None:
      var_type = self.get_llvm_type(val_type)
    elif init_val is not None:
      var_type = init_val.type
    else:
      var_type = self.int_type

    alloca = self.builder.alloca(var_type, name=name)

    if init_val is not None:
      init_val = self._match_type(init_val, var_type)
      self.builder.store(init_val, alloca)
    else:
      self.builder.store(self._zero_constant(var_type), alloca)

    self.named_values[name] = alloca
    return alloca

  @override
  def visit_AssignmentNode(self, node: AssignmentNode) -> Any:
    """Updates the value stored in a variable's stack slot (`alloca`),
    supporting
    compound ops.
    """
    targets = node.targets
    if len(targets) > 1:
      raise NotImplementedError(
        "Multi-target assignments are not supported by the experimental LLVM "
        "backend yet."
      )
    target = targets[0] if targets else None
    val_expr = node.expr

    if isinstance(target, IdentifierNode):
      if target.name not in self.named_values:
        raise NameError(f"Undefined variable: {target.name}")
      ptr = self.named_values[target.name]
      rhs = self.visit(val_expr)
      op = node.op
      if op == "=":
        val = self._match_type(rhs, ptr.type.pointee)
      elif op in ("+=", "-=", "*=", "/=", "%="):
        cur = self.builder.load(ptr, name=f"{target.name}_cur")
        val = self._emit_binary_op(op[:-1], cur, rhs)
        val = self._match_type(val, ptr.type.pointee)
      else:
        raise NotImplementedError(f"Unsupported assignment operator: {op}")
      self.builder.store(val, ptr)
      return val

    raise NotImplementedError(
      f"Assignment to {type(target).__name__} is not supported yet."
    )

  @override
  def visit_ReturnNode(self, node: ReturnNode) -> Any:
    exprs = node.expressions
    if len(exprs) > 1:
      raise NotImplementedError(
        "Multiple return values are not supported by the experimental LLVM "
        "backend yet."
      )
    ret_expr = exprs[0] if exprs else None
    if ret_expr is None:
      return self.builder.ret_void()

    ret_val = self.visit(ret_expr)
    if (
      self.current_function
      and self.current_function.type.pointee.return_type != self.void_type
    ):
      ret_val = self._match_type(
        ret_val, self.current_function.type.pointee.return_type
      )
    return self.builder.ret(ret_val)

  # -------------------------------------------------------------------------
  # Expressions
  # -------------------------------------------------------------------------

  @override
  def visit_LiteralNode(self, node: LiteralNode) -> Any:
    if isinstance(node.value, bool):
      return ir.Constant(self.bool_type, int(node.value))
    elif isinstance(node.value, int):
      return ir.Constant(self.int_type, node.value)
    elif isinstance(node.value, float):
      return ir.Constant(self.float_type, node.value)

    raise NotImplementedError(f"Unsupported literal type: {type(node.value)}")

  @override
  def visit_IdentifierNode(self, node: IdentifierNode) -> Any:
    """Loads and returns the value stored in an identifier's stack location."""
    if node.name in self.named_values:
      val_or_ptr = self.named_values[node.name]
      if isinstance(val_or_ptr, ir.Value) and isinstance(
        val_or_ptr.type, ir.PointerType
      ):
        return self.builder.load(val_or_ptr, name=f"{node.name}_val")
      return val_or_ptr

    raise NameError(f"Unknown symbol: {node.name}")

  @override
  def visit_BinaryOpNode(self, node: BinaryOpNode) -> Any:
    """Lowers binary arithmetic and comparison operations to LLVM IR
    instructions.
    """
    lhs = self.visit(node.left)
    rhs = self.visit(node.right)
    return self._emit_binary_op(node.op, lhs, rhs)

  # -------------------------------------------------------------------------
  # Remaining BaseTranspiler visitor stubs (route to generic_visit)
  # -------------------------------------------------------------------------

  @override
  def visit_EnumDeclNode(self, node: Any) -> Any:
    return self.generic_visit(node)

  @override
  def visit_ImportStmtNode(self, node: Any) -> Any:
    return self.generic_visit(node)

  @override
  def visit_ExportStmtNode(self, node: Any) -> Any:
    return self.generic_visit(node)

  @override
  def visit_StructFieldNode(self, node: Any) -> Any:
    return self.generic_visit(node)

  @override
  def visit_ImplMemberNode(self, node: Any) -> Any:
    return self.generic_visit(node)

  @override
  def visit_TraitDeclNode(self, node: Any) -> Any:
    return self.generic_visit(node)

  @override
  def visit_YieldNode(self, node: Any) -> Any:
    return self.generic_visit(node)

  @override
  def visit_MatchExprNode(self, node: Any) -> Any:
    return self.generic_visit(node)

  @override
  def visit_EllipsisPatternNode(self, node: Any) -> Any:
    return self.generic_visit(node)

  @override
  def visit_IfNode(self, node: Any) -> Any:
    return self.generic_visit(node)

  @override
  def visit_WhileNode(self, node: Any) -> Any:
    return self.generic_visit(node)

  @override
  def visit_ForNode(self, node: Any) -> Any:
    return self.generic_visit(node)

  @override
  def visit_BreakNode(self, node: Any) -> Any:
    return self.generic_visit(node)

  @override
  def visit_ContinueNode(self, node: Any) -> Any:
    return self.generic_visit(node)

  @override
  def visit_InterpolatedStringNode(self, node: Any) -> Any:
    return self.generic_visit(node)

  @override
  def visit_TernaryExprNode(self, node: Any) -> Any:
    return self.generic_visit(node)

  @override
  def visit_UnaryOpNode(self, node: Any) -> Any:
    return self.generic_visit(node)

  @override
  def visit_CastExprNode(self, node: Any) -> Any:
    return self.generic_visit(node)

  @override
  def visit_CallNode(self, node: Any) -> Any:
    return self.generic_visit(node)

  @override
  def visit_MemberAccessNode(self, node: Any) -> Any:
    return self.generic_visit(node)

  @override
  def visit_CloneNode(self, node: Any) -> Any:
    return self.generic_visit(node)

  @override
  def visit_MoveNode(self, node: Any) -> Any:
    return self.generic_visit(node)

  @override
  def visit_CopyNode(self, node: Any) -> Any:
    return self.generic_visit(node)

  @override
  def visit_LambdaNode(self, node: Any) -> Any:
    return self.generic_visit(node)

  @override
  def visit_ArrayLiteralNode(self, node: Any) -> Any:
    return self.generic_visit(node)

  @override
  def visit_MapLiteralNode(self, node: Any) -> Any:
    return self.generic_visit(node)

  @override
  def visit_IndexExprNode(self, node: Any) -> Any:
    return self.generic_visit(node)

  @override
  def visit_StructInitializerNode(self, node: Any) -> Any:
    return self.generic_visit(node)

  @override
  def visit_GuardClauseNode(self, node: Any) -> Any:
    return self.generic_visit(node)

  @override
  def visit_GuardStmtNode(self, node: Any) -> Any:
    return self.generic_visit(node)
