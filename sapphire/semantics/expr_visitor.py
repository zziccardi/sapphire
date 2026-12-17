"""Expression, literal, and initializer AST visitor methods for TypeChecker."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sapphire.parser.ast import (
  BinaryOpNode,
  CastExprNode,
  CloneNode,
  CopyNode,
  IdentifierNode,
  InterpolatedStringNode,
  LiteralNode,
  MemberAccessNode,
  MoveNode,
  TernaryExprNode,
  UnaryOpNode,
)
from sapphire.semantics.arena_checker import ArenaChecker
from sapphire.semantics.symbol_table import (
  VOID_TYPE,
  ArenaType,
  EnumType,
  ErrorType,
  FunctionSymbol,
  FunctionType,
  InferredType,
  NoneType,
  OptionalType,
  PrimitiveType,
  RefType,
  SharedRefType,
  StringType,
  StructType,
  Type,
  VariableSymbol,
  is_void_type,
)

if TYPE_CHECKING:
  from sapphire.semantics.type_checker import TypeChecker as _TypeCheckerBase
else:
  _TypeCheckerBase = object


from sapphire.semantics.lambda_and_init_visitor import LambdaAndInitMixin


class ExprVisitorMixin(LambdaAndInitMixin):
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

  def _check_nil_coalesce_op(
    self, node: BinaryOpNode, left: Type, right: Type
  ) -> Type:
    """Type-checks `left ?? right` and preserves single-level unboxing depth."""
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
      # Codegen always unboxes one optional layer of `left`; if `base_type`
      # is already optional (e.g., `int?? ?? none`), `none` inhabits
      # `base_type` directly without re-wrapping an extra optional layer.
      return base_type if isinstance(base_type, OptionalType) else left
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
      return self._check_nil_coalesce_op(node, left, right)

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
      self.error("Cannot copy 'self' inside destructor '__del__'.", node=node)
      return expr_type
    ok, err = expr_type.is_explicitly_copyable_type(self.symbol_table)
    if not ok and err:
      self.error(err, node=node)
    return expr_type
