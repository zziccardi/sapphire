"""Lambda, collection literal, indexing, and struct initializer visitors.

Extracted from `sapphire/semantics/expr_visitor.py`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sapphire.common.diagnostics import format_did_you_mean_hint
from sapphire.parser.ast import (
  ArrayLiteralNode,
  ASTNode,
  BinaryOpNode,
  BlockNode,
  CallNode,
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
from sapphire.semantics.borrow_checker import BorrowChecker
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


class LambdaAndInitMixin(_TypeCheckerBase):
  """Visits lambdas, array/map literals, index exprs, and struct inits."""

  def _infer_lambda_param_type(
    self, param_name: str, body: ASTNode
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

    def references_param(node: ASTNode) -> bool:
      return isinstance(node, IdentifierNode) and node.name == param_name

    def scan(node: ASTNode) -> Type | None:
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

  def _apply_explicit_capture_mode(
    self,
    cap: ASTNode,
    sym: VariableSymbol,
    cap_type: Type,
    explicit_moves: list[str],
    explicit_copies: list[str],
  ) -> bool:
    """Applies `move` invalidation or `copy` freeze validation for *cap*."""
    from sapphire.parser.ast import LambdaCaptureNode

    assert isinstance(cap, LambdaCaptureNode)
    if cap.mode == "move":
      if cap_type.is_implicitly_copyable_type(self.symbol_table):
        self.error(
          f"Cannot capture trivially copyable type '{cap_type}' by 'move' "
          f"in closure capture list.",
          node=cap,
          code="E_OWNERSHIP_TRANSFER",
          hint=(
            f"Use '[copy {cap.name}]' to snapshot a 'var' binding, or capture "
            "an immutable 'let' value directly."
          ),
        )
        return False
      block_reason = self._why_cannot_move_local(IdentifierNode(cap.name))
      if block_reason is not None:
        self.error(
          f"Cannot move {block_reason} '{cap.name}' into closure capture list.",
          node=cap,
          code="E_OWNERSHIP_TRANSFER",
          hint=f"Use '[copy {cap.name}]' to capture an owned snapshot instead.",
        )
        return False
      sym.is_moved = True
      sym.move_line = cap.start_line
      sym.move_node = cap
      self.moved_symbols.add(sym)
      explicit_moves.append(cap.name)
      return True
    freeze = self.get_frozen_lvalue(cap.name, [], require_write=False)
    if freeze is not None:
      self.error(
        f"Cannot copy '{cap.name}' into closure while it is mutably "
        f"borrowed ({freeze.reason}).",
        node=cap,
        code="E_FROZEN_LVALUE",
        hint=self.format_frozen_lvalue_hint(freeze),
        related=self.build_frozen_lvalue_related(freeze),
      )
      return False
    explicit_copies.append(cap.name)
    return True

  def _validate_single_explicit_capture(
    self,
    cap: ASTNode,
    seen: set[str],
    explicit_moves: list[str],
    explicit_copies: list[str],
    explicit_cap_types: dict[str, Type],
  ) -> None:
    """Validates one `[move x]` / `[copy x]` capture item in enclosing scope."""
    from sapphire.parser.ast import LambdaCaptureNode

    assert isinstance(cap, LambdaCaptureNode)
    if cap.name in seen:
      self.error(
        f"Duplicate capture '{cap.name}' in closure capture list.", node=cap
      )
      return
    seen.add(cap.name)
    sym = self.symbol_table.lookup(cap.name)
    if not isinstance(sym, VariableSymbol):
      self.error(
        f"Undefined variable '{cap.name}' in closure capture list.", node=cap
      )
      return
    if sym.scope_defined is None or sym.scope_defined.parent is None:
      self.error(
        f"Cannot explicitly capture module-level variable '{cap.name}'; "
        "module globals are accessed directly.",
        node=cap,
      )
      return
    if sym in self.uninitialized_symbols:
      self.error(
        f"Cannot capture uninitialized variable '{cap.name}'.", node=cap
      )
      return
    if sym in self.moved_symbols:
      self.error(
        f"Cannot capture moved variable '{cap.name}'.",
        node=cap,
        code="E_USE_AFTER_MOVE",
      )
      return
    cap_type = sym.symbol_type
    if sym.arena_dep_records or ArenaChecker.type_can_hold_arena_ref(
      cap_type, symbol_table=self.symbol_table
    ):
      self.error(
        f"Cannot capture arena-allocated or prototype value '{cap.name}' by "
        f"'{cap.mode}' in a closure; arena references cannot escape.",
        node=cap,
        code="E_ARENA_ESCAPE",
      )
      return
    if cap_type.is_move_only_type(self.symbol_table):
      self.error(
        f"Cannot capture move-only or RAII value '{cap.name}' of type "
        f"'{cap_type}' in a closure capture list.",
        node=cap,
        code="E_OWNERSHIP_TRANSFER",
        hint=(
          "Closures are reference-counted and may be called multiple times; "
          "wrap shared data in 'SharedRef<T>' or pass move-only resources "
          "as parameters."
        ),
      )
      return
    if self._apply_explicit_capture_mode(
      cap, sym, cap_type, explicit_moves, explicit_copies
    ):
      explicit_cap_types[cap.name] = cap_type

  def _validate_explicit_lambda_captures(
    self, node: LambdaNode
  ) -> tuple[list[str], list[str], dict[str, Type]]:
    """Validates all explicit `[move x, copy y]` captures on *node*."""
    explicit_moves: list[str] = []
    explicit_copies: list[str] = []
    explicit_cap_types: dict[str, Type] = {}
    if not node.captures:
      return explicit_moves, explicit_copies, explicit_cap_types
    seen: set[str] = set()
    for cap in node.captures:
      self._validate_single_explicit_capture(
        cap, seen, explicit_moves, explicit_copies, explicit_cap_types
      )
    return explicit_moves, explicit_copies, explicit_cap_types

  def _define_explicit_captures_in_lambda(
    self, explicit_cap_types: dict[str, Type]
  ) -> None:
    """Defines immutable capture bindings inside the lambda body scope."""
    for cap_name, cap_t in explicit_cap_types.items():
      self.symbol_table.define(
        cap_name,
        VariableSymbol(
          cap_name,
          cap_t,
          is_mutable=False,
          is_parameter=True,
          is_closure_capture=True,
        ),
      )

  def _warn_unused_explicit_captures(
    self, node: LambdaNode, explicit_cap_types: dict[str, Type]
  ) -> None:
    """Warns on explicit capture-list items not referenced in the body."""
    if not node.captures or not explicit_cap_types:
      return
    used = self._lambda_body_uses_names(node)
    for cap in node.captures:
      if cap.name in explicit_cap_types and cap.name not in used:
        self.warning(
          f"Unused capture '{cap.name}' in closure capture list.",
          node=cap,
        )

  def _resolve_lambda_params(
    self,
    node: LambdaNode,
    expected_func: Type | None,
    explicit_cap_types: dict[str, Type],
  ) -> list[Type]:
    """Resolves, validates, and defines lambda parameters in lambda scope."""
    seen_param_names: set[str] = set()
    param_types: list[Type] = []
    for idx, p in enumerate(node.parameters):
      can_define = True
      if p.name in seen_param_names:
        self.error(f"Duplicate parameter name '{p.name}' in lambda.", node=node)
        can_define = False
      elif p.name in explicit_cap_types:
        self.error(
          f"Closure parameter '{p.name}' shadows explicit capture '{p.name}'.",
          node=p,
        )
        can_define = False
      else:
        from sapphire.semantics.shadowing_checker import (
          check_binding_not_shadowed,
        )

        can_define = check_binding_not_shadowed(self, p.name, p)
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
      if can_define and p.name != "_":
        self.symbol_table.define(
          p.name,
          VariableSymbol(
            p.name, ptype, is_mutable=False, is_parameter=True, ast_decl=p
          ),
        )
      param_types.append(ptype)
    return param_types

  def visit_LambdaNode(self, node: LambdaNode) -> Type:
    if self.is_in_del and (
      self._ast_references_self(node.body)
      or any(c.name == "self" for c in node.captures)
    ):
      self.error(
        "Cannot capture 'self' in a closure inside destructor '__del__'.",
        node=node,
      )
    pre_lambda_arena = self._snapshot_arena_state()
    explicit_moves, explicit_copies, explicit_cap_types = (
      self._validate_explicit_lambda_captures(node)
    )
    self.symbol_table.enter_scope()
    pre_lambda_moved = set(self.moved_symbols)
    pre_lambda_uninit = set(self.uninitialized_symbols)
    self._define_explicit_captures_in_lambda(explicit_cap_types)

    expected_func = self.expected_type
    from sapphire.semantics.symbol_table import OptionalType

    if isinstance(expected_func, OptionalType):
      expected_func = expected_func.base_type

    param_types = self._resolve_lambda_params(
      node, expected_func, explicit_cap_types
    )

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
            self._check_coroutine_var_params(
              node.parameters, [check_ret], param_types
            )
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
          self._check_return_ownership_transfer(node.body, eff_ret, node=node)
        ArenaChecker.validate_return_escape(
          self.symbol_table,
          self.current_function_scope,
          node.body,
          lambda msg, n: self.error(msg, node=n),
          checker=self,
        )
        BorrowChecker.validate_stack_borrow_return_escape(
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

    self._warn_unused_explicit_captures(node, explicit_cap_types)
    self._restore_moved_symbols(pre_lambda_moved)
    self.uninitialized_symbols = pre_lambda_uninit
    self.symbol_table.exit_scope()
    post_lambda_arena = self._snapshot_arena_state()
    self._merge_arena_states([pre_lambda_arena, post_lambda_arena])
    self._record_lambda_closure_captures(
      node, explicit_moves, explicit_copies, explicit_cap_types
    )
    return FunctionType(
      resolved_param_types,
      ret_type,
      param_names=[p.name for p in node.parameters],
    )

  def _record_lambda_closure_captures(
    self,
    node: LambdaNode,
    explicit_moves: list[str] | None = None,
    explicit_copies: list[str] | None = None,
    explicit_cap_types: dict[str, Type] | None = None,
  ) -> None:
    """Scans and records closure captures and field paths for *node*."""
    self.context.stack_borrow_symbols[node] = self._scan_lambda_stack_borrows(
      node
    )
    (
      mut_caps,
      read_caps,
      value_read_caps,
      mut_paths,
      read_paths,
    ) = self._scan_lambda_capture_modes(node)
    cap_types: dict[str, Type] = dict(explicit_cap_types or {})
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
        read_paths=read_paths,
        mutated_paths=mut_paths,
        value_reads=value_read_caps,
        captured_types=cap_types,
        shared_ref_captures=sref_caps,
        explicit_moves=list(explicit_moves or []),
        explicit_copies=list(explicit_copies or []),
      ),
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
        self.error(
          f"Array index must be 'int', got '{index_type}'.", node=node.index
        )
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
      self.error(
        f"Cannot index into value of type '{container_type}'; only arrays and "
        "maps support indexing.",
        node=node,
      )
      return PrimitiveType("none")

  def _validate_struct_init_arena(
    self, node: StructInitializerNode, struct_type: StructType
  ) -> None:
    """Validates `in <arena>` requirements for struct and proto initializers."""
    if struct_type.is_prototype and not node.arena_expr:
      self.error(
        f"Proto instantiation of '{node.struct_name}' requires an explicit "
        "arena via 'in <arena>'.",
        node=node,
        code="E_INVALID_PROTO",
      )
    if not node.arena_expr:
      return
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

  def _resolve_struct_init_type(
    self, node: StructInitializerNode, struct_type: StructType, raw_name: str
  ) -> StructType | None:
    """Validates generic type args and monomorphizes a struct initializer."""
    if struct_type.type_params:
      if not node.type_args:
        self.error(
          f"Generic struct '{node.struct_name}' requires explicit type "
          "arguments."
        )
        return None
      resolved_type_args = [
        self._resolve_type_node(t) for t in node.type_args
      ]
      struct_type = self._monomorphize_struct(
        struct_type, node.type_args, resolved_type_args
      )
      # Preserve the source name before mangling so unused-lint analysis
      # still credits type aliases such as `let MyBox = models.Box;`.
      self.context.original_monomorphized_names.setdefault(node, raw_name)
      if "." in raw_name:
        mod_prefix = raw_name.rsplit(".", 1)[0]
        node.struct_name = f"{mod_prefix}.{struct_type.name}"
      else:
        node.struct_name = struct_type.name
      return struct_type
    if node.type_args:
      self.error(
        f"Struct '{node.struct_name}' is not generic and does not accept "
        "type arguments.",
        node=node,
      )
    return struct_type

  def visit_StructInitializerNode(self, node: StructInitializerNode) -> Type:
    struct_type = self.symbol_table.lookup_type(node.struct_name)
    if not struct_type or not isinstance(struct_type, StructType):
      self.error(f"Cannot instantiate undefined struct '{node.struct_name}'.")
      return PrimitiveType("none")

    raw_name = node.struct_name
    resolved_struct = self._resolve_struct_init_type(
      node, struct_type, raw_name
    )
    if resolved_struct is None:
      return PrimitiveType("none")
    struct_type = resolved_struct

    if self._struct_has_init(struct_type):
      self.error(
        f"Cannot use literal initializer for struct '{raw_name}' because it "
        "defines an '__init__' constructor. Use constructor call syntax "
        f"'{raw_name}(...)' instead."
      )
      return struct_type

    self._validate_struct_init_arena(node, struct_type)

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
        hint = format_did_you_mean_hint(field_name, struct_type.fields)
        self.error(
          f"Struct '{node.struct_name}' has no field '{field_name}'.",
          node=field_arg, hint=hint,
        )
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
