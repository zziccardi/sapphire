"""Expression, literal, and initializer AST visitor methods for TypeChecker."""

from typing import TYPE_CHECKING

from sapphire.parser.ast import (
  ArrayLiteralNode,
  ASTNode,
  BinaryOpNode,
  BlockNode,
  CallNode,
  CastExprNode,
  CloneNode,
  CopyNode,
  ExprStmtNode,
  IdentifierNode,
  IndexExprNode,
  InterpolatedStringNode,
  LambdaNode,
  LiteralNode,
  MapLiteralNode,
  MemberAccessNode,
  MoveNode,
  ReturnNode,
  StructInitializerNode,
  TernaryExprNode,
  UnaryOpNode,
  VarDeclNode,
)
from sapphire.semantics.arena_checker import ArenaChecker
from sapphire.semantics.semantic_context import (
  ClosureCaptures,
  StructInitializerPlan,
)
from sapphire.semantics.symbol_table import (
  VOID_TYPE,
  ArenaType,
  ArrayType,
  EnumType,
  ErrorType,
  FunctionSymbol,
  FunctionType,
  InferredType,
  MapType,
  MultiReturnType,
  NoneType,
  OptionalType,
  PrimitiveType,
  RefType,
  SharedRefType,
  StringType,
  StructType,
  Type,
  VariableSymbol,
  is_void_or_none_return,
  is_void_type,
)

if TYPE_CHECKING:
  from sapphire.semantics.type_checker import TypeChecker as _TypeCheckerBase
else:
  _TypeCheckerBase = object


class ExprVisitorMixin(_TypeCheckerBase):
  """Provides AST visitor methods for expressions, literals, and initializers.
  """

  def visit_LiteralNode(self, node: LiteralNode) -> Type:
    if node.lit_type == "int":
      return PrimitiveType("int")
    if node.lit_type == "float":
      return PrimitiveType("float")
    if node.lit_type == "bool":
      return PrimitiveType("bool")
    if node.lit_type == "string":
      return StringType()
    return NoneType()

  def visit_InterpolatedStringNode(self, node: InterpolatedStringNode) -> Type:
    from sapphire.semantics.symbol_table import (
      ArenaType,
      CoroutineType,
      ModuleType,
      OptionalType,
      RefType,
      SharedRefType,
      WeakRefType,
    )

    for part in node.parts:
      t = self.visit(part)
      if self._is_type_expression(part):
        self.error(
          f"Cannot interpolate type '{t}' as a runtime value into string.",
          node=part,
        )
      elif is_void_type(t):
        self.error(
          "Cannot interpolate 'void' expression into string.",
          node=part,
        )
      else:
        unwrapped = t
        while isinstance(unwrapped, (OptionalType, RefType, SharedRefType)):
          unwrapped = (
            unwrapped.base_type
            if isinstance(unwrapped, OptionalType)
            else unwrapped.inner_type
          )
        if isinstance(unwrapped, StructType):
          self.error(
            f"Cannot interpolate struct type '{unwrapped.name}' directly into "
            "string. Call a string conversion method explicitly.",
            node=part,
          )
        elif isinstance(
          unwrapped,
          (ArenaType, CoroutineType, WeakRefType, FunctionType, ModuleType),
        ):
          self.error(
            f"Cannot interpolate value of type '{t}' directly into string.",
            node=part,
          )
    return StringType()

  def visit_IdentifierNode(self, node: IdentifierNode) -> Type:
    sym = self.symbol_table.lookup(node.name)
    if not sym:
      type_sym = self.symbol_table.lookup_type(node.name)
      if type_sym:
        return type_sym
      matching_mods = self._find_imported_modules_with_prefix(node.name)
      if len(matching_mods) == 1:
        mod = matching_mods[0]
        self.error(
          f"Undefined identifier '{node.name}'. Module '{mod.module_path}' "
          f"was imported as '{mod.name}'. Did you mean '{mod.name}'?",
          node=node,
        )
      elif len(matching_mods) > 1:
        names = ", ".join(f"'{m.name}'" for m in matching_mods)
        self.error(
          f"Undefined identifier '{node.name}'. Modules under '{node.name}' "
          f"are imported by their module name directly (e.g. {names}).",
          node=node,
        )
      elif node.name in ("null", "nil", "None"):
        self.error(
          f"Undefined identifier '{node.name}'. Did you mean 'none'?",
          node=node,
          hint="Sapphire uses 'none' for empty optional values.",
        )
      else:
        self.error(f"Undefined identifier '{node.name}'.", node=node)
      return ErrorType()
    if isinstance(sym, VariableSymbol):
      if (
        node.name == "self"
        and self.is_in_init
        and not self._allow_uninit_self_receiver
      ):
        missing = self._get_uninitialized_init_fields()
        if missing:
          self.error(
            "Cannot use 'self' in '__init__' before initializing required "
            f"field(s): {', '.join(missing)}.",
            node=node,
          )
      if sym in self.uninitialized_symbols:
        self.error(f"Use of uninitialized variable '{node.name}'.", node=node)
      if sym in self.moved_symbols:
        imp_line = sym.implicit_move_line
        exp_line = sym.move_line
        if imp_line is not None:
          hint = (
            f"Value '{node.name}' was implicitly moved at line {imp_line}. "
            f"Use it before the move, borrow it from its new owner, or use "
            f"'copy {node.name}' at line {imp_line} if you need an independent "
            "duplicate."
          )
        elif exp_line is not None:
          hint = (
            f"Value '{node.name}' was moved at line {exp_line}. Use it before "
            f"the move, or use 'copy {node.name}' at line {exp_line} if the "
            "type is copyable."
          )
        else:
          hint = None
        rel_span = self.make_related_span(
          f"value '{node.name}' moved here", sym.move_node
        )
        self.error(
          f"Use of moved variable '{node.name}'.",
          node=node,
          hint=hint,
          related=[rel_span] if rel_span is not None else None,
        )
      ArenaChecker.check_use_validity(
        self.symbol_table, sym, lambda msg: self.error(msg, node=node)
      )
    return sym.symbol_type

  def _is_orderable_pair(self, left: Type, right: Type) -> bool:
    """Returns True if *left* and *right* support ordering operators (<, <=, >,
    >=).
    """
    if isinstance(left, (InferredType, ErrorType)) or isinstance(
      right, (InferredType, ErrorType)
    ):
      return True
    if (
      isinstance(left, PrimitiveType)
      and left.name in ("int", "float")
      and isinstance(right, PrimitiveType)
      and right.name in ("int", "float")
    ):
      return True
    if isinstance(left, StringType) and isinstance(right, StringType):
      return True
    return bool(
      isinstance(left, EnumType)
      and isinstance(right, EnumType)
      and left == right
    )

  def visit_BinaryOpNode(self, node: BinaryOpNode) -> Type:
    left = self.visit(node.left)
    right = self.visit(node.right)
    if isinstance(left, ErrorType) or isinstance(right, ErrorType):
      return ErrorType()
    if self._is_type_expression(node.left):
      self.error(
        f"Cannot use type '{left}' as a runtime value in '{node.op}'.",
        node=node.left,
      )
      return ErrorType()
    if self._is_type_expression(node.right):
      self.error(
        f"Cannot use type '{right}' as a runtime value in '{node.op}'.",
        node=node.right,
      )
      return ErrorType()

    # Coalescing operator
    if node.op == "??":
      if not isinstance(left, OptionalType):
        self.error(
          f"Left operand of '??' must be an optional type, got '{left}'."
        )
        return left
      base_type = left.base_type
      if is_void_type(right):
        self.error(
          "Fallback operand of '??' cannot have type 'void'.",
          node=node.right,
        )
        return base_type
      if isinstance(right, NoneType) or (
        isinstance(right, PrimitiveType) and right.name == "none"
      ):
        return left
      if isinstance(right, OptionalType):
        widened = self._widen_types(base_type, right.base_type)
        if widened is None:
          self.error(
            f"Fallback type '{right}' is not compatible with the optional's "
            f"base type '{base_type}'."
          )
          return left
        return OptionalType(widened)
      if (
        isinstance(base_type, PrimitiveType)
        and base_type.name == "int"
        and isinstance(right, PrimitiveType)
        and right.name == "float"
      ):
        self.error(
          f"Fallback type '{right}' is not compatible with the optional's "
          f"base type '{base_type}'."
        )
        return base_type
      widened = self._widen_types(base_type, right)
      if widened is None:
        self.error(
          f"Fallback type '{right}' is not compatible with the optional's "
          f"base type '{base_type}'."
        )
        return base_type
      return widened

    # Boolean operators
    if node.op in ("&&", "||"):
      if left != PrimitiveType("bool") or right != PrimitiveType("bool"):
        self.error(f"Operator '{node.op}' requires boolean operands.")
      return PrimitiveType("bool")

    # Comparison operators
    if node.op in ("==", "!="):
      if is_void_type(left) or is_void_type(right):
        self.error(
          f"Cannot compare 'void' expressions using '{node.op}'.",
          node=node,
        )
        return PrimitiveType("bool")
      # Sapphire allows comparing compatible types
      if not left.is_compatible(right) and not right.is_compatible(left):
        self.error(
          f"Cannot compare type '{left}' with type '{right}' using '{node.op}'."
        )
      return PrimitiveType("bool")

    if node.op in ("<", "<=", ">", ">="):
      if not self._is_orderable_pair(left, right):
        self.error(
          f"Cannot compare type '{left}' with type '{right}' using '{node.op}'."
        )
      return PrimitiveType("bool")

    # Arithmetic operators
    if node.op in ("+", "-", "*", "/", "%"):
      if node.op == "+" and (
        isinstance(left, StringType) or isinstance(right, StringType)
      ):
        if isinstance(left, StringType) and isinstance(right, StringType):
          self.context.string_concats.add(node)
          return StringType()
        other = right if isinstance(left, StringType) else left
        self.error(
          f"Operator '+' cannot concatenate 'String' with '{other}'; "
          "use f-strings or String.from(...).",
          node=node,
        )
        return ErrorType()
      # Supports int and float operations; InferredType is a permitted
      # placeholder during lambda body analysis — treat it as numeric.
      is_numeric_left = (
        isinstance(left, PrimitiveType) and left.name in ("int", "float")
      ) or isinstance(left, InferredType)
      is_numeric_right = (
        isinstance(right, PrimitiveType) and right.name in ("int", "float")
      ) or isinstance(right, InferredType)
      if not (is_numeric_left and is_numeric_right):
        self.error(
          f"Arithmetic operator '{node.op}' requires numeric types, "
          f"got '{left}' and '{right}'.",
          node=node,
        )
        return ErrorType()

      # If one side is a concrete float, propagate float; otherwise int.
      left_is_float = isinstance(left, PrimitiveType) and left.name == "float"
      right_is_float = (
        isinstance(right, PrimitiveType) and right.name == "float"
      )
      if left_is_float or right_is_float:
        return PrimitiveType("float")
      return PrimitiveType("int")

    return PrimitiveType("none")

  def visit_TernaryExprNode(self, node: TernaryExprNode) -> Type:
    # Enforce mandatory parentheses on nested ternary expressions
    for branch_node in (node.condition, node.true_expr, node.false_expr):
      if isinstance(branch_node, TernaryExprNode) and not (
        branch_node.is_parenthesized
      ):
        self.error(
          "Nested ternary expressions must be explicitly enclosed in "
          "parentheses."
        )

    old_expected = self.expected_type
    self.expected_type = None
    try:
      cond_type = self.visit(node.condition)
    finally:
      self.expected_type = old_expected
    if self._is_type_expression(node.condition):
      self.error(
        f"Cannot use type '{cond_type}' as a ternary condition.",
        node=node.condition,
      )
    elif cond_type != PrimitiveType("bool"):
      self.error(
        f"Ternary condition must be of type 'bool', got '{cond_type}'."
      )

    pre_branch_moved = set(self.moved_symbols)
    true_type = self.visit(node.true_expr)
    true_moved = set(self.moved_symbols)
    self._restore_moved_symbols(pre_branch_moved)
    false_type = self.visit(node.false_expr)
    false_moved = set(self.moved_symbols)
    self._restore_moved_symbols(true_moved | false_moved)

    if self._is_type_expression(node.true_expr):
      self.error(
        f"Cannot use type '{true_type}' as a runtime value in ternary branch.",
        node=node.true_expr,
      )
      return ErrorType()
    if self._is_type_expression(node.false_expr):
      self.error(
        f"Cannot use type '{false_type}' as a runtime value in ternary branch.",
        node=node.false_expr,
      )
      return ErrorType()

    if is_void_type(true_type) or is_void_type(false_type):
      self.error(
        "Ternary expression branches cannot have type 'void'.",
        node=node,
      )
      return VOID_TYPE

    widened = self._widen_types(true_type, false_type)
    if widened is not None:
      return widened

    self.error(
      f"Incompatible types in ternary branches: '{true_type}' and "
      f"'{false_type}'."
    )
    return true_type

  def visit_UnaryOpNode(self, node: UnaryOpNode) -> Type:
    expr_type = self.visit(node.expr)
    if self._is_type_expression(node.expr):
      self.error(
        f"Cannot apply unary operator '{node.op}' to type '{expr_type}'.",
        node=node.expr,
      )
      return ErrorType()
    if is_void_type(expr_type):
      self.error(
        f"Cannot apply unary operator '{node.op}' to 'void' expression.",
        node=node,
      )
      return ErrorType()
    if node.op in ("-", "+"):
      if isinstance(expr_type, PrimitiveType) and expr_type.name in (
        "int",
        "float",
      ):
        return expr_type
      self.error(
        f"Unary operator '{node.op}' requires a numeric type, got "
        f"'{expr_type}'."
      )
      return expr_type
    elif node.op == "!":
      if isinstance(expr_type, PrimitiveType) and expr_type.name == "bool":
        return expr_type
      self.error(
        f"Unary operator '!' requires a boolean type, got '{expr_type}'."
      )
      return PrimitiveType("bool")
    return PrimitiveType("none")

  def visit_CastExprNode(self, node: CastExprNode) -> Type:
    expr_type = self.visit(node.expr)
    target_type = self._resolve_type_node(node.target_type)

    if self._is_type_expression(node.expr):
      self.error(
        f"Cannot cast type '{expr_type}' as a runtime value.",
        node=node.expr,
        code="E_INVALID_CAST",
      )
      return target_type

    if is_void_type(expr_type) or is_void_type(target_type):
      self.error(
        f"Cannot cast type '{expr_type}' to '{target_type}'.",
        node=node,
        code="E_INVALID_CAST",
      )
      return ErrorType()

    if expr_type.is_compatible(target_type):
      return target_type

    is_expr_num = isinstance(expr_type, PrimitiveType) and expr_type.name in (
      "int",
      "float",
      "bool",
    )
    is_target_num = isinstance(
      target_type, PrimitiveType
    ) and target_type.name in ("int", "float", "bool")
    if is_expr_num and is_target_num:
      return target_type

    if isinstance(expr_type, EnumType):
      if isinstance(target_type, StringType):
        return target_type
      if isinstance(target_type, PrimitiveType) and target_type.name == "int":
        if expr_type.value_type != "int":
          self.error(
            f"Cannot cast string-backed enum '{expr_type.name}' to 'int'.",
            node=node,
            code="E_INVALID_CAST",
          )
        return target_type

    if (
      isinstance(expr_type, StringType)
      and isinstance(target_type, PrimitiveType)
      and target_type.name in ("int", "float", "bool")
    ):
      self.error(
        f"Cannot cast 'String' to '{target_type.name}' using 'as'. Use "
        f"'.to_{target_type.name}()' instance method instead."
      )
      return target_type

    if isinstance(expr_type, StructType) and isinstance(
      target_type, StructType
    ):
      self.error(
        f"Cannot cast struct '{expr_type}' to '{target_type}'.",
        node=node,
        code="E_NO_STRUCT_UPCAST",
        hint=(
          "Struct up-casting is prohibited in Sapphire. Define a "
          "behavioral 'trait' implemented by both structs for polymorphism."
        ),
      )
      return target_type

    self.error(f"Cannot cast type '{expr_type}' to '{target_type}'.", node=node)
    return target_type

  def visit_CloneNode(self, node: CloneNode) -> Type:
    expr_type = self.visit(node.expr)
    if self._is_type_expression(node.expr):
      self.error(
        f"Cannot clone type '{expr_type}'; 'clone' requires a proto instance.",
        node=node,
      )
      return ErrorType()
    if not isinstance(expr_type, StructType):
      self.error("Clone expression target must be a struct instance.")
      return PrimitiveType("none")

    if not expr_type.is_prototype:
      self.error(
        f"Cannot clone instance of non-proto struct '{expr_type.name}'. "
        "Struct must be declared using the 'proto' keyword.",
        node=node,
        code="E_INVALID_PROTO",
      )

    # Validate explicit arena target
    if node.arena_expr:
      arena_type = self.visit(node.arena_expr)
      if not isinstance(arena_type, ArenaType):
        self.error("Explicit arena target must be an instance of Arena.")
      else:
        ArenaChecker.validate_cross_arena_clone(
          self.symbol_table,
          node,
          lambda msg: self.error(msg, node=node),
          checker=self,
        )
        if (
          self.is_in_init
          and isinstance(node.arena_expr, MemberAccessNode)
          and isinstance(node.arena_expr.receiver, IdentifierNode)
          and node.arena_expr.receiver.name == "self"
        ):
          self._init_used_arena_fields.add(node.arena_expr.member)

    # Mark the struct type as cloned
    expr_type.is_cloned = True

    # If immediate shadow block is defined, check statements
    if node.initializer_block:
      self.symbol_table.enter_scope()
      old_clone_init = self.is_in_clone_init
      old_loop_depth = self.loop_depth
      self.is_in_clone_init = True
      self.loop_depth = 0
      # Define self inside block as mutable
      clone_self_sym = VariableSymbol("self", expr_type, is_mutable=True)
      clone_self_deps = list(
        ArenaChecker.collect_arena_dep_entries(
          self.symbol_table, node.expr, self
        )
      )
      clone_own_deps = list(
        ArenaChecker.collect_own_arena_entries(
          self.symbol_table, node.expr, self
        )
      )
      if node.arena_expr:
        resolved_arena = ArenaChecker._resolve_arena_target(
          self.symbol_table, node.arena_expr
        )
        if resolved_arena:
          from sapphire.semantics.symbol_table import ArenaDepEntry

          dep_entry = ArenaDepEntry(
            resolved_arena[0], resolved_arena[2], resolved_arena[1]
          )
          clone_self_deps.append(dep_entry)
          clone_own_deps = [dep_entry]
      ArenaChecker._merge_symbol_deps(
        clone_self_sym,
        clone_self_deps,
        replace=True,
        own_entries=clone_own_deps,
      )
      self.symbol_table.define("self", clone_self_sym)
      for stmt in node.initializer_block:
        self.visit(stmt)
      self.context.clone_self_arena_deps[node] = list(
        clone_self_sym.arena_dep_entries
      )
      self.is_in_clone_init = old_clone_init
      self.loop_depth = old_loop_depth
      self.symbol_table.exit_scope()

    return expr_type

  def visit_MoveNode(self, node: MoveNode) -> Type:
    sym = self.symbol_table.lookup(node.name)
    if not sym:
      self.error(f"Cannot move undefined variable '{node.name}'.", node=node)
      return PrimitiveType("none")
    if not isinstance(sym, VariableSymbol):
      self.error(f"Cannot move non-variable symbol '{node.name}'.", node=node)
      return sym.symbol_type
    reason = self.get_frozen_lvalue_reason(node.name, [])
    if reason:
      self.error(
        f"Cannot move variable '{node.name}' while it is frozen ({reason}).",
        node=node,
        code="E_FROZEN_LVALUE",
      )
      return sym.symbol_type
    if sym.is_parameter:
      self.error(
        f"Cannot move out of borrowed parameter '{node.name}'.", node=node
      )
      return sym.symbol_type
    if sym.is_borrowed_unwrap:
      self.error(
        f"Cannot move out of borrowed unwrap binding '{node.name}'.", node=node
      )
      return sym.symbol_type
    if (
      self.current_function is not None
      and sym.scope_defined is not None
      and sym.scope_defined.parent is None
    ):
      self.error(
        f"Cannot move out of module-level global variable '{node.name}'.",
        node=node,
      )
      return sym.symbol_type
    if (
      isinstance(self.current_function, FunctionSymbol)
      and self.current_function.name == "<lambda>"
      and sym.scope_defined is not None
      and not ArenaChecker.is_descendant_scope(
        sym.scope_defined, self.current_function_scope
      )
    ):
      self.error(
        f"Cannot move captured outer variable '{node.name}' inside a closure.",
        node=node,
      )
      return sym.symbol_type
    if sym in self.uninitialized_symbols:
      self.error(f"Use of uninitialized variable '{node.name}'.", node=node)
      return sym.symbol_type
    if sym in self.moved_symbols:
      imp_line = sym.implicit_move_line
      exp_line = sym.move_line
      if imp_line is not None:
        hint = (
          f"Value '{node.name}' was implicitly moved at line {imp_line}. "
          f"Use it before the move, borrow it from its new owner, or use "
          f"'copy {node.name}' at line {imp_line} if you need an independent "
          "duplicate."
        )
      elif exp_line is not None:
        hint = (
          f"Value '{node.name}' was already moved at line {exp_line}. "
          f"Reassign '{node.name}' before moving it again."
        )
      else:
        hint = None
      self.error(f"Use of moved variable '{node.name}'.", node=node, hint=hint)
      return sym.symbol_type

    sym.is_moved = True
    sym.implicit_move_line = None
    sym.move_line = node.start_line
    sym.move_node = node
    if isinstance(sym.symbol_type, ArenaType):
      sym.arena_generation += 1
    self.moved_symbols.add(sym)
    return sym.symbol_type

  def visit_CopyNode(self, node: CopyNode) -> Type:
    expr_type = self.visit(node.expr)
    if self._is_type_expression(node.expr):
      self.error(
        f"Cannot copy type '{expr_type}'; 'copy' requires a runtime value.",
        node=node,
      )
      return ErrorType()
    if is_void_type(expr_type):
      self.error(
        "Cannot copy 'void' expression.",
        node=node,
      )
      return ErrorType()
    if (
      isinstance(node.expr, IdentifierNode)
      and node.expr.name == "self"
      and self.is_in_del
    ):
      self.error(
        "Cannot copy 'self' inside destructor '__del__'.", node=node
      )
      return expr_type
    ok, err = expr_type.is_explicitly_copyable_type(self.symbol_table)
    if not ok and err:
      self.error(err, node=node)
    return expr_type

  def _infer_lambda_param_type(
    self, param_name: str, body: "ASTNode"
  ) -> Type | None:
    """Infer the type of a lambda parameter from its usage in *body*.

    Performs a lightweight structural scan of the body AST — not a full
    type-check pass — to determine the most specific type for *param_name*
    based on how it is used.  Returns a ``PrimitiveType`` if a clear
    constraint is found, or ``None`` if the usage is unconstrained.

    This is called only when neither an explicit annotation nor an enclosing
    ``expected_type`` FunctionType is available.
    """
    ARITHMETIC_OPS = {"+", "-", "*", "/", "%"}

    def references_param(node: "ASTNode") -> bool:
      return isinstance(node, IdentifierNode) and node.name == param_name

    def scan(node: "ASTNode") -> Type | None:
      if node is None:
        return None

      if isinstance(node, BinaryOpNode):
        left_is_param = references_param(node.left)
        right_is_param = references_param(node.right)

        if node.op in ARITHMETIC_OPS and (left_is_param or right_is_param):
          # The other operand tells us whether this is String, float, or int.
          other = node.right if left_is_param else node.left
          if node.op == "+" and (
            isinstance(other, InterpolatedStringNode)
            or (isinstance(other, LiteralNode) and other.lit_type == "string")
          ):
            return StringType()
          if isinstance(other, LiteralNode) and other.lit_type == "float":
            return PrimitiveType("float")
          return PrimitiveType("int")

        if node.op in ("==", "!=", "<", "<=", ">", ">=") and (
          left_is_param or right_is_param
        ):
          # Comparison with a numeric literal → param is numeric
          other = node.right if left_is_param else node.left
          if isinstance(other, LiteralNode):
            if other.lit_type == "float":
              return PrimitiveType("float")
            if other.lit_type == "int":
              return PrimitiveType("int")
            if other.lit_type == "string":
              return StringType()
          return None

        if node.op in ("&&", "||") and (left_is_param or right_is_param):
          return PrimitiveType("bool")

        # Recurse into both sides
        return scan(node.left) or scan(node.right)

      if isinstance(node, UnaryOpNode):
        if node.op == "!" and references_param(node.expr):
          return PrimitiveType("bool")
        if node.op in ("-", "+") and references_param(node.expr):
          return PrimitiveType("int")
        return scan(node.expr)

      if isinstance(node, BlockNode):
        for stmt in node.statements or []:
          result = scan(stmt)
          if result is not None:
            return result
        return None

      if isinstance(node, ReturnNode):
        return scan(node.expr) if node.expr else None

      if isinstance(node, VarDeclNode):
        for expr in node.exprs or []:
          result = scan(expr)
          if result is not None:
            return result
        return None

      if isinstance(node, ExprStmtNode):
        return scan(node.expr)

      if isinstance(node, CallNode):
        for arg in node.arguments or []:
          result = scan(arg.expr)
          if result is not None:
            return result
        return None

      if isinstance(node, TernaryExprNode):
        return (
          scan(node.condition) or scan(node.true_expr) or scan(node.false_expr)
        )

      return None

    return scan(body)

  def visit_LambdaNode(self, node: LambdaNode) -> Type:
    if self.is_in_del and self._ast_references_self(node.body):
      self.error(
        "Cannot capture 'self' in a closure inside destructor '__del__'.",
        node=node,
      )
    pre_lambda_arena = self._snapshot_arena_state()
    self.symbol_table.enter_scope()
    pre_lambda_moved = set(self.moved_symbols)
    pre_lambda_uninit = set(self.uninitialized_symbols)

    expected_func = self.expected_type
    from sapphire.semantics.symbol_table import OptionalType

    if isinstance(expected_func, OptionalType):
      expected_func = expected_func.base_type

    seen_param_names: set[str] = set()
    param_types = []
    for idx, p in enumerate(node.parameters):
      if p.name in seen_param_names:
        self.error(f"Duplicate parameter name '{p.name}' in lambda.", node=node)
      seen_param_names.add(p.name)
      if p.param_type:
        ptype = self._resolve_type_node(p.param_type)
        if is_void_type(ptype):
          self.error(
            f"Lambda parameter '{p.name}' cannot have type 'void'.",
            node=node,
          )
          ptype = ErrorType()
      elif (
        expected_func
        and isinstance(expected_func, FunctionType)
        and idx < len(expected_func.param_types)
      ):
        ptype = expected_func.param_types[idx]
      else:
        # No annotation and no expected type: infer from usage in the body.
        # Fall back to InferredType (compatible with all ops) when the usage
        # is ambiguous so that no false errors are emitted.
        inferred = self._infer_lambda_param_type(p.name, node.body)
        ptype = inferred if inferred is not None else InferredType()
      self.symbol_table.define(
        p.name,
        VariableSymbol(p.name, ptype, is_mutable=False, is_parameter=True),
      )
      param_types.append(ptype)

    old_func = self.current_function
    old_func_scope = self.current_function_scope
    old_expected = self.expected_type
    old_is_in_init = self.is_in_init
    old_is_in_clone_init = self.is_in_clone_init
    old_loop_depth = self.loop_depth
    old_match_stack = self._match_stack
    declared_ret = (
      self._resolve_type_node(node.return_type) if node.return_type else None
    )
    expected_ret = declared_ret
    if expected_ret is not None and is_void_or_none_return(expected_ret):
      expected_ret = None
    if (
      expected_ret is None
      and declared_ret is None
      and isinstance(expected_func, FunctionType)
    ):
      cand_ret = expected_func.return_type
      if not isinstance(cand_ret, InferredType) and not is_void_or_none_return(
        cand_ret
      ):
        expected_ret = cand_ret

    lambda_sym = FunctionSymbol("<lambda>", None)
    if isinstance(expected_ret, MultiReturnType):
      lambda_sym.return_types = list(expected_ret.types)
    else:
      lambda_sym.return_types = [expected_ret] if expected_ret else []
    if isinstance(node.body, BlockNode) and not node.body.statements:
      ret_exp = declared_ret or expected_ret
      if isinstance(ret_exp, OptionalType):
        ret_exp = ret_exp.base_type
      if isinstance(ret_exp, MapType):
        empty_map = MapLiteralNode([])
        empty_map.start_line = node.body.start_line
        empty_map.start_column = node.body.start_column
        empty_map.end_line = node.body.end_line
        empty_map.end_column = node.body.end_column
        empty_map.length = node.body.length
        node.body = empty_map

    self.current_function = lambda_sym
    self.current_function_scope = self.symbol_table.current_scope
    self.expected_type = (
      None if isinstance(node.body, BlockNode) else expected_ret
    )
    self.is_in_init = False
    self.is_in_clone_init = False
    self.loop_depth = 0
    self._match_stack = []

    try:
      body_type = self.visit(node.body)
      if isinstance(node.body, BlockNode):
        check_ret = declared_ret or expected_ret
        if (
          check_ret is not None
          and not isinstance(check_ret, InferredType)
          and not is_void_or_none_return(check_ret)
        ):
          from sapphire.semantics.symbol_table import CoroutineType

          if isinstance(check_ret, CoroutineType):
            self._check_coroutine_var_params(node.parameters, [check_ret])
          else:
            if not self._block_always_returns(node.body):
              self.error(
                f"Lambda expects return value of type '{check_ret}', "
                "but not all control paths return a value.",
                node=node,
              )
      else:
        eff_ret = declared_ret if declared_ret is not None else body_type
        if self._is_type_expression(node.body):
          self.error(
            f"Cannot return type '{body_type}' as a runtime value from lambda.",
            node=node.body,
          )
        elif declared_ret is not None and not body_type.is_compatible(
          declared_ret
        ):
          self.error(
            f"Lambda body type '{body_type}' is incompatible with declared "
            f"return type '{declared_ret}'.",
            node=node,
          )
        if not isinstance(eff_ret, InferredType) and not is_void_or_none_return(
          eff_ret
        ):
          self._check_return_ownership_transfer(
            node.body, eff_ret, node=node
          )
        ArenaChecker.validate_return_escape(
          self.symbol_table,
          self.current_function_scope,
          node.body,
          lambda msg, n: self.error(msg, node=n),
          checker=self,
        )
        ArenaChecker.validate_stack_borrow_return_escape(
          self.symbol_table,
          self.current_function_scope,
          node.body,
          lambda msg, n: self.error(msg, node=n),
          checker=self,
        )
    finally:
      self.expected_type = old_expected
      self.current_function = old_func
      self.current_function_scope = old_func_scope
      self.is_in_init = old_is_in_init
      self.is_in_clone_init = old_is_in_clone_init
      self.loop_depth = old_loop_depth
      self._match_stack = old_match_stack

    # Diagnose any lambda parameters that remained unconstrained.
    resolved_param_types: list[Type] = []
    for p, pt in zip(node.parameters, param_types, strict=False):
      if isinstance(pt, InferredType):
        self.error(
          f"Cannot infer type for lambda parameter '{p.name}'; "
          "add an explicit type annotation.",
          node=node,
        )
        resolved_param_types.append(PrimitiveType("none"))
      else:
        resolved_param_types.append(pt)

    # Lambda expression implicit return
    ret_type = (
      body_type
      if not isinstance(node.body, BlockNode)
      else (expected_ret or VOID_TYPE)
    )
    if node.return_type:
      ret_type = declared_ret or self._resolve_type_node(node.return_type)

    self._restore_moved_symbols(pre_lambda_moved)
    self.uninitialized_symbols = pre_lambda_uninit
    self.symbol_table.exit_scope()
    post_lambda_arena = self._snapshot_arena_state()
    self._merge_arena_states([pre_lambda_arena, post_lambda_arena])
    self.context.stack_borrow_symbols[node] = self._scan_lambda_stack_borrows(
      node
    )
    mut_caps, read_caps, value_read_caps = self._scan_lambda_capture_modes(node)
    cap_types: dict[str, Type] = {}
    sref_caps: set[str] = set()
    for cap_name in read_caps | mut_caps | value_read_caps:
      cap_sym = self.symbol_table.lookup(cap_name)
      if isinstance(cap_sym, VariableSymbol):
        cap_types[cap_name] = cap_sym.symbol_type
        if (
          not cap_sym.is_mutable
          and cap_sym.scope_defined is not None
          and cap_sym.scope_defined.parent is not None
          and cap_sym.symbol_type.is_shared_ref_lvalue_type()
        ):
          sref_caps.add(cap_name)
    self.context.record_closure_captures(
      node,
      ClosureCaptures(
        read=read_caps,
        mutated=mut_caps,
        value_reads=value_read_caps,
        captured_types=cap_types,
        shared_ref_captures=sref_caps,
      ),
    )
    return FunctionType(
      resolved_param_types,
      ret_type,
      param_names=[p.name for p in node.parameters],
    )

  def visit_ArrayLiteralNode(self, node: ArrayLiteralNode) -> Type:
    expected_arr = (
      self.expected_type if isinstance(self.expected_type, ArrayType) else None
    )
    if not node.elements:
      if expected_arr is not None:
        if expected_arr.is_fixed_size and expected_arr.size != 0:
          self.error(
            f"Fixed-size array '[{expected_arr.element_type}; "
            f"{expected_arr.size}]' requires exactly {expected_arr.size} "
            "element(s), got 0.",
            node=node,
          )
        return ArrayType(
          expected_arr.element_type,
          size=0,
          is_fixed_size=expected_arr.is_fixed_size,
        )
      return ArrayType(NoneType(), size=0)

    old_expected = self.expected_type
    elem_types: list[Type] = []
    try:
      for e in node.elements:
        self.expected_type = (
          expected_arr.element_type if expected_arr is not None else None
        )
        elem_types.append(self.visit(e))
    finally:
      self.expected_type = old_expected

    for elem_node, etype in zip(node.elements, elem_types, strict=False):
      if self._is_type_expression(elem_node):
        self.error(
          f"Cannot store type '{etype}' as a runtime value in array literal.",
          node=elem_node,
        )
      elif is_void_type(etype):
        self.error(
          "Cannot store 'void' expression in array literal.",
          node=elem_node,
        )
      self._check_value_ownership_transfer(elem_node, etype, node=elem_node)
    if expected_arr is not None:
      target_elem = expected_arr.element_type
      for etype in elem_types:
        if not etype.is_compatible(target_elem):
          self.error(
            f"Array element of type '{etype}' is not compatible with expected "
            f"element type '{target_elem}'."
          )
          break
      if expected_arr.is_fixed_size:
        if len(node.elements) != expected_arr.size:
          self.error(
            f"Fixed-size array '[{target_elem}; {expected_arr.size}]' "
            f"requires exactly {expected_arr.size} element(s), "
            f"got {len(node.elements)}.",
            node=node,
          )
        return ArrayType(
          target_elem, size=len(node.elements), is_fixed_size=True
        )
      return ArrayType(
        target_elem, size=len(node.elements), is_fixed_size=False
      )

    inferred_elem = elem_types[0]
    for etype in elem_types[1:]:
      widened = self._widen_types(inferred_elem, etype)
      if widened is None:
        self.error("Inconsistent element types in array literal.")
        break
      inferred_elem = widened
    return ArrayType(
      inferred_elem, size=len(node.elements), is_fixed_size=False
    )

  def visit_MapLiteralNode(self, node: MapLiteralNode) -> Type:
    expected_map = (
      self.expected_type if isinstance(self.expected_type, MapType) else None
    )
    if not node.entries:
      if expected_map is not None:
        return MapType(expected_map.key_type, expected_map.value_type)
      return MapType(NoneType(), NoneType())

    def is_valid_key_type(ktype: Type) -> bool:
      return (
        isinstance(ktype, StringType)
        or (isinstance(ktype, PrimitiveType) and ktype.name == "int")
        or isinstance(ktype, EnumType)
      )

    old_expected = self.expected_type
    key_types: list[Type] = []
    val_types: list[Type] = []
    try:
      for entry in node.entries:
        self.expected_type = (
          expected_map.key_type if expected_map is not None else None
        )
        key_types.append(self.visit(entry.key))
        self.expected_type = (
          expected_map.value_type if expected_map is not None else None
        )
        val_types.append(self.visit(entry.value))
    finally:
      self.expected_type = old_expected

    for entry, ktype, vtype in zip(
      node.entries, key_types, val_types, strict=False
    ):
      self._check_value_ownership_transfer(entry.key, ktype, node=entry.key)
      self._check_value_ownership_transfer(entry.value, vtype, node=entry.value)
      if self._is_type_expression(entry.key):
        self.error(
          f"Cannot use type '{ktype}' as a map key.",
          node=entry.key,
        )
      elif not is_valid_key_type(ktype):
        self.error("Map key must be a string, int, or enum.")
      if self._is_type_expression(entry.value):
        self.error(
          f"Cannot store type '{vtype}' as a runtime value in map literal.",
          node=entry.value,
        )
      elif is_void_type(vtype):
        self.error(
          "Cannot store 'void' expression as a map value.",
          node=entry.value,
        )

    if expected_map is not None:
      for ktype, vtype in zip(key_types, val_types, strict=False):
        if not ktype.is_compatible(expected_map.key_type):
          self.error("Inconsistent key types in map literal.")
        if not vtype.is_compatible(expected_map.value_type):
          self.error("Inconsistent value types in map literal.")
      return MapType(expected_map.key_type, expected_map.value_type)

    inferred_key = key_types[0]
    inferred_val = val_types[0]
    for ktype, vtype in zip(key_types[1:], val_types[1:], strict=False):
      widened_k = self._widen_types(inferred_key, ktype)
      if widened_k is None:
        self.error("Inconsistent key types in map literal.")
      else:
        inferred_key = widened_k

      widened_v = self._widen_types(inferred_val, vtype)
      if widened_v is None:
        self.error("Inconsistent value types in map literal.")
      else:
        inferred_val = widened_v

    return MapType(inferred_key, inferred_val)

  def _get_const_int_value(self, expr: ASTNode) -> int | None:
    if isinstance(expr, LiteralNode) and expr.lit_type == "int":
      return int(expr.value)
    if (
      isinstance(expr, UnaryOpNode)
      and expr.op == "-"
      and isinstance(expr.expr, LiteralNode)
      and expr.expr.lit_type == "int"
    ):
      return -int(expr.expr.value)
    return None

  def _check_array_bounds(
    self, node: IndexExprNode, array_type: ArrayType
  ) -> None:
    const_idx = self._get_const_int_value(node.index)
    if const_idx is not None:
      if const_idx < 0:
        self.error(
          f"Negative array index {const_idx} is not allowed; array indices "
          "must be non-negative (use '.last()' to access the final element).",
          node=node,
        )
        return
      size = array_type.size
      if size is not None and const_idx >= size:
        self.error(
          f"Array index out of bounds: index {const_idx} is out of bounds "
          f"for array of size {size}.",
          node=node,
        )

  def _check_map_literal_key(self, node: IndexExprNode) -> None:
    if isinstance(node.array, MapLiteralNode) and isinstance(
      node.index, LiteralNode
    ):
      if any(not isinstance(e.key, LiteralNode) for e in node.array.entries):
        return
      key_val = str(node.index.value)
      for entry in node.array.entries:
        if (
          isinstance(entry.key, LiteralNode) and str(entry.key.value) == key_val
        ):
          return
      self.error(f"Key '{key_val}' not found in map literal.")

  def visit_IndexExprNode(self, node: IndexExprNode) -> Type:
    if isinstance(node.array, MoveNode):
      self.error(
        f"Cannot index into moved variable '{node.array.name}'.", node=node
      )
      return PrimitiveType("none")
    container_type = self.visit(node.array)
    if self._is_type_expression(node.array):
      self.error(
        f"Cannot index into type '{container_type}'.",
        node=node.array,
      )
      return ErrorType()
    if isinstance(container_type, (RefType, SharedRefType)):
      container_type = container_type.inner_type
    index_type = self.visit(node.index)
    if self._is_type_expression(node.index):
      self.error(
        f"Cannot use type '{index_type}' as an index expression.",
        node=node.index,
      )
      return ErrorType()

    if isinstance(container_type, ArrayType):
      if index_type != PrimitiveType("int"):
        self.error("Array index must be an 'int'.")
      const_idx = self._get_const_int_value(node.index)
      if const_idx is not None:
        self._check_array_bounds(node, container_type)
      return container_type.element_type
    elif isinstance(container_type, MapType):
      if not index_type.is_compatible(container_type.key_type):
        self.error(
          f"Map index type '{index_type}' is not compatible with key type "
          f"'{container_type.key_type}'."
        )
      if isinstance(node.array, MapLiteralNode):
        self._check_map_literal_key(node)
      return container_type.value_type
    else:
      self.error("Cannot index non-array type.", node=node)
      return PrimitiveType("none")

  def visit_StructInitializerNode(self, node: StructInitializerNode) -> Type:
    struct_type = self.symbol_table.lookup_type(node.struct_name)
    if not struct_type or not isinstance(struct_type, StructType):
      self.error(f"Cannot instantiate undefined struct '{node.struct_name}'.")
      return PrimitiveType("none")

    raw_name = node.struct_name

    if struct_type.type_params:
      if node.type_args:
        resolved_type_args = [
          self._resolve_type_node(t) for t in node.type_args
        ]
        struct_type = self._monomorphize_struct(
          struct_type, node.type_args, resolved_type_args
        )
        if "." in raw_name:
          mod_prefix = raw_name.rsplit(".", 1)[0]
          node.struct_name = f"{mod_prefix}.{struct_type.name}"
        else:
          node.struct_name = struct_type.name
      else:
        self.error(
          f"Generic struct '{node.struct_name}' requires explicit type "
          "arguments."
        )
        return PrimitiveType("none")
    elif node.type_args:
      self.error(
        f"Struct '{node.struct_name}' is not generic and does not accept "
        "type arguments.",
        node=node,
      )

    if self._struct_has_init(struct_type):
      self.error(
        f"Cannot use literal initializer for struct '{raw_name}' because it "
        "defines an '__init__' constructor. Use constructor call syntax "
        f"'{raw_name}(...)' instead."
      )
      return struct_type

    # Validate explicit arena target
    if struct_type.is_prototype and not node.arena_expr:
      self.error(
        f"Proto instantiation of '{node.struct_name}' requires an explicit "
        "arena via 'in <arena>'.",
        node=node,
        code="E_INVALID_PROTO",
      )
    if node.arena_expr:
      if not struct_type.is_prototype:
        self.error(
          f"Standard struct '{node.struct_name}' cannot be allocated with "
          "'in <arena>'; 'in <arena>' is only permitted for 'proto' types.",
          node=node,
          code="E_INVALID_PROTO",
          hint=(
            "Remove 'in <arena>' to allocate on the stack, wrap in 'Ref(...)' "
            "or 'SharedRef(...)' for heap allocation, or declare the type "
            "with 'proto'."
          ),
        )
      arena_type = self.visit(node.arena_expr)
      if not isinstance(arena_type, ArenaType):
        self.error("Explicit arena target must be an instance of Arena.")
      elif struct_type.is_prototype:
        ArenaChecker.validate_arena_mutability(
          self.symbol_table,
          node.arena_expr,
          lambda msg: self.error(msg, node=node),
          checker=self,
        )
        if (
          self.is_in_init
          and isinstance(node.arena_expr, MemberAccessNode)
          and isinstance(node.arena_expr.receiver, IdentifierNode)
          and node.arena_expr.receiver.name == "self"
        ):
          self._init_used_arena_fields.add(node.arena_expr.member)

    initialized: dict[str, ASTNode] = {}
    has_binding_error = False
    canonical_fields = list(struct_type.fields.items())
    field_index_map = {
      f_name: idx for idx, (f_name, _f_obj) in enumerate(canonical_fields)
    }
    eval_order_slots: list[int] = []
    for field_arg in node.fields:
      field_name = field_arg.name
      if not field_name:
        self.error(
          "Positional arguments are not allowed in struct initializer of "
          f"'{node.struct_name}'. Use named initializers instead."
        )
        has_binding_error = True
        continue

      if field_name not in struct_type.fields:
        self.error(f"Struct '{node.struct_name}' has no field '{field_name}'.")
        has_binding_error = True
        continue

      if field_name in initialized:
        self.error(
          f"Field '{field_name}' is initialized multiple times in struct "
          "initializer."
        )
        has_binding_error = True
        continue

      expected_type = struct_type.fields[field_name].field_type
      old_expected = self.expected_type
      self.expected_type = expected_type
      try:
        expr_type = self.visit(field_arg.expr)
      finally:
        self.expected_type = old_expected
      self._check_value_ownership_transfer(
        field_arg.expr, expr_type, node=field_arg.expr
      )

      if self._is_type_expression(field_arg.expr):
        self.error(
          f"Cannot initialize field '{field_name}' with type '{expr_type}' as "
          "a runtime value.",
          node=field_arg.expr,
        )
      elif not expr_type.is_compatible(expected_type):
        self.error(
          f"Field '{field_name}' in struct '{node.struct_name}' initializer "
          f"has type '{expr_type}', but expected '{expected_type}'."
        )

      initialized[field_name] = field_arg.expr
      eval_order_slots.append(field_index_map[field_name])

    # Verify all non-optional and non-default fields are initialized
    for f_name, f_obj in canonical_fields:
      if (
        f_name not in initialized
        and not isinstance(f_obj.field_type, OptionalType)
        and not f_obj.has_default
      ):
        self.error(
          f"Struct initializer for '{node.struct_name}' is missing required "
          f"field '{f_name}'."
        )

    if not has_binding_error:
      is_reordered = any(
        eval_order_slots[k] > eval_order_slots[k + 1]
        for k in range(len(eval_order_slots) - 1)
      )
      has_side_effects = any(
        not self._is_expr_pure(fa.expr) for fa in node.fields
      )
      self.context.struct_init_plans[node] = StructInitializerPlan(
        resolved_field_names=[f_name for f_name, _ in canonical_fields],
        resolved_field_exprs=[
          initialized.get(f_name) for f_name, _ in canonical_fields
        ],
        omitted_field_slots={
          idx
          for idx, (f_name, _f_obj) in enumerate(canonical_fields)
          if f_name not in initialized
        },
        optional_explicit_default_slots={
          idx
          for idx, (_f_name, f_obj) in enumerate(canonical_fields)
          if isinstance(f_obj.field_type, OptionalType)
          and f_obj.has_explicit_default
        },
        requires_eval_order_temps=bool(is_reordered and has_side_effects),
        eval_order_slots=eval_order_slots,
      )

    return struct_type
