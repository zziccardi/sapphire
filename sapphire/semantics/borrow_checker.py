"""Stack-borrow, heap-box, container-mutation, and aliasing checks.

Composes `BorrowStackMixin` with lvalue-path and call-site aliasing checks.
"""

from __future__ import annotations

from typing import Any

from sapphire.parser.ast import (
  ArrayLiteralNode,
  AssignmentNode,
  ASTNode,
  BinaryOpNode,
  BlockNode,
  CallNode,
  CastExprNode,
  CloneNode,
  CopyNode,
  ForNode,
  GuardStmtNode,
  IdentifierNode,
  IfNode,
  IndexExprNode,
  LambdaNode,
  LiteralNode,
  MapLiteralNode,
  MatchExprNode,
  MemberAccessNode,
  MoveNode,
  StructInitializerNode,
  TernaryExprNode,
  TraitMemberNode,
  UnaryOpNode,
  VarDeclNode,
  WhileNode,
  YieldNode,
)
from sapphire.semantics.arena_checker import (
  ArenaChecker,
)
from sapphire.semantics.borrow_stack import BorrowStackMixin
from sapphire.semantics.symbol_table import (
  CoroutineType,
  EnumType,
  FunctionType,
  ModuleSymbol,
  NoneType,
  OptionalType,
  PrimitiveType,
  RefType,
  SharedRefType,
  StructType,
  SymbolTable,
  TraitType,
  Type,
  VariableSymbol,
)


class BorrowChecker(BorrowStackMixin):
  """Validates stack borrows, container mutations, and aliasing."""

  @staticmethod
  def _const_index_segment(
    symbol_table: SymbolTable, index_node: ASTNode
  ) -> str:
    """Returns a constant index token for provably constant indices, or '[]'."""
    from sapphire.parser.ast import LiteralNode

    cur = index_node
    if isinstance(cur, UnaryOpNode) and cur.op == "+":
      cur = cur.expr
    if isinstance(cur, LiteralNode):
      if (
        cur.lit_type == "int"
        and isinstance(cur.value, int)
        and not isinstance(cur.value, bool)
        and cur.value >= 0
      ):
        return f"[#int:{cur.value}]"
      if cur.lit_type == "string" and isinstance(cur.value, str):
        from sapphire.common.string_escapes import decode_sapphire_string

        decoded = decode_sapphire_string(cur.value)
        return f"[#str:{decoded!r}]"
      return "[]"
    if isinstance(cur, MemberAccessNode) and isinstance(
      cur.receiver, IdentifierNode
    ):
      t_obj = symbol_table.lookup_type(cur.receiver.name)
      if isinstance(t_obj, EnumType) and cur.member in t_obj.variants:
        return f"[#enum:{t_obj.name}.{cur.member}]"
      return "[]"
    if isinstance(cur, IdentifierNode):
      sym = symbol_table.lookup(cur.name)
      if (
        isinstance(sym, VariableSymbol)
        and sym.is_constant_expr
        and not sym.is_mutable
        and sym.ast_decl is not None
      ):
        decl = sym.ast_decl
        exprs = getattr(decl, "exprs", None)
        names = getattr(decl, "names", None)
        if (
          isinstance(exprs, list)
          and isinstance(names, list)
          and cur.name in names
        ):
          idx = names.index(cur.name)
          init_expr = (
            exprs[0]
            if len(exprs) == 1
            else (exprs[idx] if idx < len(exprs) else None)
          )
          if init_expr is not None and init_expr is not index_node:
            return BorrowChecker._const_index_segment(symbol_table, init_expr)
    return "[]"

  @staticmethod
  def paths_overlap(p1: list[str], p2: list[str]) -> bool:
    """Returns True if two lvalue paths may refer to overlapping memory."""
    for s1, s2 in zip(p1, p2, strict=False):
      if s1 == s2:
        continue
      if (s1 == "[]" and s2.startswith("[")) or (
        s2 == "[]" and s1.startswith("[")
      ):
        continue
      return False
    return True

  @staticmethod
  def lookup_lvalue_root_symbol(
    symbol_table: SymbolTable, root: str
  ) -> VariableSymbol | None:
    """Resolves an lvalue root name (local or `module.export`) to its symbol."""
    if "." in root:
      mod_name, exp_name = root.split(".", 1)
      mod_sym = symbol_table.lookup(mod_name)
      if isinstance(mod_sym, ModuleSymbol):
        exp_sym = mod_sym.lookup_export(exp_name)
        if isinstance(exp_sym, VariableSymbol):
          return exp_sym
      return None
    sym = symbol_table.lookup(root)
    return sym if isinstance(sym, VariableSymbol) else None

  @staticmethod
  def find_immutable_target_in_chain(
    checker: Any,
    expr: ASTNode,
    skip_outermost: bool = False,
  ) -> tuple[str, str] | None:
    """Walks an lvalue chain and returns `(member_name, owner_label)` if any
    segment accesses an immutable field, `static let` field, non-mutable
    imported module export, or read-only `__proto__`.
    """
    curr: Any = expr
    first = True
    while curr is not None:
      if isinstance(curr, MemberAccessNode):
        if not (first and skip_outermost):
          if isinstance(curr.receiver, IdentifierNode):
            recv_sym = checker.symbol_table.lookup(curr.receiver.name)
            if isinstance(recv_sym, ModuleSymbol):
              exp_sym = recv_sym.lookup_export(curr.member)
              if isinstance(exp_sym, VariableSymbol) and not exp_sym.is_mutable:
                return (curr.member, f"module '{recv_sym.name}'")
          if curr.member == "__proto__":
            return ("__proto__", "prototype")
          recv_type = checker.node_types.get(curr.receiver)
          if isinstance(recv_type, OptionalType):
            recv_type = recv_type.base_type
          if isinstance(recv_type, RefType):
            recv_type = recv_type.inner_type
          if isinstance(recv_type, StructType):
            field = recv_type.fields.get(curr.member)
            if field and not field.is_mutable:
              return (curr.member, recv_type.name)
            s_field = recv_type.get_static_field(
              curr.member, checker.symbol_table
            )
            if s_field and not s_field.is_mutable:
              return (curr.member, recv_type.name)
        curr = curr.receiver
      elif isinstance(curr, IndexExprNode):
        curr = curr.array
      else:
        break
      first = False
    return None

  @staticmethod
  def get_lvalue_path(
    symbol_table: SymbolTable, node: ASTNode
  ) -> tuple[str, list[str]] | None:
    """Resolves an AST node to its root variable name and field path if it is an
    lvalue (including module-qualified exported variables).
    """
    if isinstance(node, IdentifierNode):
      sym = symbol_table.lookup(node.name)
      if isinstance(sym, VariableSymbol):
        return (node.name, [])
    elif isinstance(node, MemberAccessNode):
      if isinstance(node.receiver, IdentifierNode):
        recv_sym = symbol_table.lookup(node.receiver.name)
        if isinstance(recv_sym, ModuleSymbol):
          exp_sym = recv_sym.lookup_export(node.member)
          if isinstance(exp_sym, VariableSymbol):
            return (f"{node.receiver.name}.{node.member}", [])
      res = BorrowChecker.get_lvalue_path(symbol_table, node.receiver)
      if res is not None:
        root, path = res
        return (root, [*path, node.member])
    elif isinstance(node, IndexExprNode):
      res = BorrowChecker.get_lvalue_path(symbol_table, node.array)
      if res is not None:
        root, path = res
        seg = BorrowChecker._const_index_segment(symbol_table, node.index)
        return (root, [*path, seg])
    return None

  @staticmethod
  def is_reference_type(type_obj: Type) -> bool:
    """Returns True if the type is passed by reference (non-primitive)."""
    if isinstance(type_obj, OptionalType):
      return BorrowChecker.is_reference_type(type_obj.base_type)
    if isinstance(type_obj, PrimitiveType):
      return False
    return not isinstance(type_obj, NoneType)

  @staticmethod
  def _error_temp_borrow(checker: Any, action: str, node: ASTNode) -> None:
    """Reports mutating a temporary value with an actionable hint."""
    checker.error(
      f"Cannot {action} a temporary value.",
      node=node,
      code="E_IMMUTABLE_ASSIGN",
      hint="Assign the value to a 'var' variable before mutating it.",
    )

  @staticmethod
  def _collect_receiver_borrow(
    checker: Any,
    node: CallNode,
    is_constructor: bool,
    borrows: list[tuple[str, list[str], bool]],
  ) -> None:
    """Records and validates the implicit `self` borrow for non-static method
    calls (including `Coroutine.step()` and `Coroutine.reset()`).
    """
    callee_res = (
      checker.context.get_member(node.callee)
      if isinstance(node.callee, MemberAccessNode)
      else None
    )
    if (
      is_constructor
      or not isinstance(node.callee, MemberAccessNode)
      or (callee_res is not None and callee_res.is_qualified_ancestor_call)
    ):
      return

    receiver_node = node.callee.receiver
    receiver_type = checker.node_types.get(receiver_node)
    if receiver_type is None:
      receiver_type = checker.visit(receiver_node)
    if isinstance(receiver_type, OptionalType):
      receiver_type = receiver_type.base_type
    is_shared_ref = False
    if isinstance(receiver_type, SharedRefType):
      is_shared_ref = True
      receiver_type = receiver_type.inner_type
    elif isinstance(receiver_type, RefType):
      receiver_type = receiver_type.inner_type
    if checker.has_shared_ref_base(receiver_node):
      is_shared_ref = True

    modifier: str | None = None
    has_method = False
    if isinstance(receiver_type, StructType):
      method = receiver_type.get_method(
        node.callee.member, checker.symbol_table
      )
      if method:
        has_method = True
        modifier = method.modifier
    elif isinstance(receiver_type, TraitType):
      trait_fn = receiver_type.methods.get(node.callee.member)
      if trait_fn:
        has_method = True
        modifier = (
          trait_fn.ast_decl.modifier
          if isinstance(trait_fn.ast_decl, TraitMemberNode)
          else None
        )
    elif isinstance(receiver_type, CoroutineType):
      if node.callee.member in ("step", "reset", "is_done"):
        has_method = True
        modifier = "var" if node.callee.member in ("step", "reset") else None
    else:
      return

    if not (has_method and modifier != "static"):
      return

    is_mutable = modifier == "var"
    if is_mutable and is_shared_ref:
      checker.error(
        f"Cannot invoke mutating method '{node.callee.member}' "
        "through deeply immutable 'SharedRef'.",
        node=node,
      )
    res = checker._get_lvalue_path(receiver_node)
    if not res:
      if is_mutable:
        immut = BorrowChecker.find_immutable_target_in_chain(
          checker, receiver_node
        )
        if immut is not None:
          field_name, owner_name = immut
          checker.error(
            f"Cannot invoke mutating method '{node.callee.member}' "
            f"through constant field '{field_name}' of '{owner_name}'.",
            node=node,
          )
        elif not is_shared_ref:
          BorrowChecker._error_temp_borrow(
            checker, f"invoke mutating method '{node.callee.member}' on", node
          )
      return

    root, path = res
    canon_root, canon_path = checker.canonicalize_lvalue_path(root, path)
    method_fields = (
      checker._method_self_field_accesses.get(
        (receiver_type.defining_module, receiver_type.name, node.callee.member)
      )
      if isinstance(receiver_type, StructType)
      else None
    )
    if method_fields is not None and len(method_fields) > 0:
      borrows.extend(
        (canon_root, [*canon_path, field_name], is_mutable)
        for field_name in sorted(method_fields)
      )
    else:
      borrows.append((canon_root, canon_path, is_mutable))
    if not is_mutable:
      return

    # If the method only touches a known subset of `self` fields, check those
    # specific projections against active `if var` / `guard var` freezes.
    frozen = None
    if method_fields is not None and len(method_fields) > 0:
      for field_name in sorted(method_fields):
        frozen = checker.get_frozen_lvalue(root, [*path, field_name])
        if frozen is not None:
          break
    else:
      frozen = checker.get_frozen_lvalue(root, path)
    if frozen is not None:
      checker.error(
        f"Cannot invoke mutating method '{node.callee.member}' "
        f"on '{root}' while it is frozen ({frozen.reason}).",
        node=node,
        code="E_FROZEN_LVALUE",
        hint=checker.format_frozen_lvalue_hint(frozen),
        related=checker.build_frozen_lvalue_related(frozen),
      )
    root_sym = BorrowChecker.lookup_lvalue_root_symbol(
      checker.symbol_table, root
    )
    if isinstance(root_sym, VariableSymbol) and not root_sym.is_mutable:
      checker.error(
        f"Cannot invoke mutating method '{node.callee.member}' "
        f"on constant variable '{root}'.",
        node=node,
      )
    else:
      immut = BorrowChecker.find_immutable_target_in_chain(
        checker, receiver_node
      )
      if immut is not None:
        field_name, struct_name = immut
        checker.error(
          f"Cannot invoke mutating method '{node.callee.member}' "
          f"through constant field '{field_name}' of '{struct_name}'.",
          node=node,
        )

  @staticmethod
  def _collect_argument_borrows(
    checker: Any,
    node: CallNode,
    signature: FunctionType,
    is_constructor: bool,
    borrows: list[tuple[str, list[str], bool]],
  ) -> None:
    """Records and validates borrows for call arguments (references and `var`
    params).
    """
    expected_param_types = signature.param_types
    expected_param_names = signature.param_names or []
    expected_mutabilities = signature.param_mutabilities
    if (
      not is_constructor
      and signature.has_self
      and isinstance(node.callee, MemberAccessNode)
    ):
      expected_param_types = signature.param_types[1:]
      expected_param_names = (
        signature.param_names[1:] if signature.param_names else []
      )
      muts = signature.param_mutabilities
      expected_mutabilities = muts[1:] if muts else []

    for idx, arg in enumerate(node.arguments):
      param_idx = idx
      if arg.name and expected_param_names and arg.name in expected_param_names:
        param_idx = expected_param_names.index(arg.name)
      if param_idx >= len(expected_param_types):
        continue

      param_type = expected_param_types[param_idx]
      is_mutable = (
        expected_mutabilities[param_idx]
        if param_idx < len(expected_mutabilities)
        else False
      )
      if not is_mutable and not checker._is_reference_type(param_type):
        continue

      has_shared = is_mutable and checker.has_shared_ref_base(arg.expr)
      if has_shared:
        checker.error(
          "Cannot pass field of deeply immutable 'SharedRef' "
          "to mutable 'var' parameter.",
          node=node,
        )
      res = checker._get_lvalue_path(arg.expr)
      if not res:
        if is_mutable:
          immut = BorrowChecker.find_immutable_target_in_chain(
            checker, arg.expr
          )
          if immut is not None:
            field_name, owner_name = immut
            checker.error(
              f"Cannot pass constant field '{field_name}' of '{owner_name}' "
              "to mutable 'var' parameter.",
              node=node,
            )
          elif not has_shared and not isinstance(
            arg.expr,
            (
              LiteralNode,
              StructInitializerNode,
              ArrayLiteralNode,
              MapLiteralNode,
              CopyNode,
              CloneNode,
            ),
          ):
            checker.error(
              "Cannot pass a temporary value to mutable 'var' parameter.",
              node=node, code="E_IMMUTABLE_ASSIGN",
              hint="Assign the value to a 'var' variable first.",
            )
        continue

      root, path = res
      canon_root, canon_path = checker.canonicalize_lvalue_path(root, path)
      borrows.append((canon_root, canon_path, is_mutable))
      if is_mutable:
        frozen = checker.get_frozen_lvalue(root, path)
        if frozen is not None:
          checker.error(
            f"Cannot pass '{root}' to 'var' parameter while it is "
            f"frozen ({frozen.reason}).",
            node=node,
            code="E_FROZEN_LVALUE",
            hint=checker.format_frozen_lvalue_hint(frozen),
            related=checker.build_frozen_lvalue_related(frozen),
          )
        root_sym = BorrowChecker.lookup_lvalue_root_symbol(
          checker.symbol_table, root
        )
        if isinstance(root_sym, VariableSymbol) and not root_sym.is_mutable:
          checker.error(
            f"Cannot pass constant variable '{root}' to mutable 'var' "
            "parameter.",
            node=node,
          )
        else:
          immut = BorrowChecker.find_immutable_target_in_chain(
            checker, arg.expr
          )
          if immut is not None:
            field_name, struct_name = immut
            checker.error(
              f"Cannot pass constant field '{field_name}' of '{struct_name}' "
              "to mutable 'var' parameter.",
              node=node,
            )

  @staticmethod
  def collect_expr_closure_captures(
    checker: Any, expr: ASTNode | None
  ) -> tuple[set[str], set[str], dict[str, Type]]:
    """Recursively collects `(mutated, read, captured_types)` for closures
    referenced directly or stored inside structs, arrays, maps, or conditionals.
    """
    mut_caps: set[str] = set()
    read_caps: set[str] = set()
    cap_types: dict[str, Type] = {}
    if expr is None:
      return (mut_caps, read_caps, cap_types)
    if isinstance(expr, LambdaNode):
      caps = checker.context.get_closure_captures(expr)
      if caps is not None:
        mut_caps.update(caps.mutated)
        read_caps.update(caps.read)
        cap_types.update(caps.captured_types)
      return (mut_caps, read_caps, cap_types)
    if isinstance(expr, (IdentifierNode, MoveNode)):
      sym = checker.symbol_table.lookup(expr.name)
      if isinstance(sym, VariableSymbol):
        mut_caps.update(sym.closure_mutated_captures)
        read_caps.update(sym.closure_read_captures)
        if sym.closure_captured_types is not None:
          cap_types.update(sym.closure_captured_types)
      return (mut_caps, read_caps, cap_types)
    if isinstance(expr, MemberAccessNode):
      return BorrowChecker.collect_expr_closure_captures(checker, expr.receiver)
    if isinstance(expr, IndexExprNode):
      return BorrowChecker.collect_expr_closure_captures(checker, expr.array)
    if isinstance(expr, (UnaryOpNode, CastExprNode, CopyNode, CloneNode)):
      return BorrowChecker.collect_expr_closure_captures(checker, expr.expr)
    if isinstance(expr, StructInitializerNode):
      for f in expr.fields:
        m, r, t = BorrowChecker.collect_expr_closure_captures(checker, f.expr)
        mut_caps.update(m)
        read_caps.update(r)
        cap_types.update(t)
      return (mut_caps, read_caps, cap_types)
    if isinstance(expr, ArrayLiteralNode):
      for elem in expr.elements:
        m, r, t = BorrowChecker.collect_expr_closure_captures(checker, elem)
        mut_caps.update(m)
        read_caps.update(r)
        cap_types.update(t)
      return (mut_caps, read_caps, cap_types)
    if isinstance(expr, MapLiteralNode):
      for entry in expr.entries:
        m1, r1, t1 = BorrowChecker.collect_expr_closure_captures(
          checker, entry.key
        )
        m2, r2, t2 = BorrowChecker.collect_expr_closure_captures(
          checker, entry.value
        )
        mut_caps.update(m1 | m2)
        read_caps.update(r1 | r2)
        cap_types.update(t1)
        cap_types.update(t2)
      return (mut_caps, read_caps, cap_types)
    if isinstance(expr, TernaryExprNode):
      m1, r1, t1 = BorrowChecker.collect_expr_closure_captures(
        checker, expr.true_expr
      )
      m2, r2, t2 = BorrowChecker.collect_expr_closure_captures(
        checker, expr.false_expr
      )
      mut_caps.update(m1 | m2)
      read_caps.update(r1 | r2)
      cap_types.update(t1)
      cap_types.update(t2)
      return (mut_caps, read_caps, cap_types)
    if isinstance(expr, BinaryOpNode) and expr.op == "??":
      m1, r1, t1 = BorrowChecker.collect_expr_closure_captures(
        checker, expr.left
      )
      m2, r2, t2 = BorrowChecker.collect_expr_closure_captures(
        checker, expr.right
      )
      mut_caps.update(m1 | m2)
      read_caps.update(r1 | r2)
      cap_types.update(t1)
      cap_types.update(t2)
      return (mut_caps, read_caps, cap_types)
    if isinstance(expr, MatchExprNode):

      def _walk_match_closures(
        stmt: Any,
        loc_caps: dict[str, tuple[set[str], set[str], dict[str, Type]]],
      ) -> None:
        if stmt is None:
          return
        if isinstance(stmt, BlockNode):
          blk_loc = {
            k: (set(v[0]), set(v[1]), dict(v[2])) for k, v in loc_caps.items()
          }
          for s in stmt.statements:
            _walk_match_closures(s, blk_loc)
          return
        if isinstance(stmt, VarDeclNode):
          for i, name in enumerate(stmt.names):
            init_e = (
              stmt.exprs[0]
              if len(stmt.exprs) == 1
              else (stmt.exprs[i] if i < len(stmt.exprs) else None)
            )
            loc_caps[name] = (
              _eval_with_locals(init_e, loc_caps)
              if init_e is not None
              else (set(), set(), {})
            )
          return
        if isinstance(stmt, AssignmentNode):
          for i, target in enumerate(stmt.targets):
            rhs = (
              stmt.exprs[0]
              if len(stmt.exprs) == 1
              else (stmt.exprs[i] if i < len(stmt.exprs) else None)
            )
            if rhs is None:
              continue
            rm, rr, rt = _eval_with_locals(rhs, loc_caps)
            if isinstance(target, IdentifierNode) and target.name in loc_caps:
              loc_caps[target.name] = (rm, rr, rt)
          return
        if isinstance(stmt, IfNode):
          _walk_match_closures(stmt.then_block, loc_caps)
          _walk_match_closures(stmt.else_block, loc_caps)
          return
        if isinstance(stmt, GuardStmtNode):
          _walk_match_closures(stmt.else_block, loc_caps)
          return
        if isinstance(stmt, (WhileNode, ForNode)):
          _walk_match_closures(stmt.block, loc_caps)
          return
        if isinstance(stmt, MatchExprNode):
          m, r, t = BorrowChecker.collect_expr_closure_captures(checker, stmt)
          mut_caps.update(m)
          read_caps.update(r)
          cap_types.update(t)
          return
        if isinstance(stmt, YieldNode):
          for yexpr in stmt.expressions:
            m, r, t = _eval_with_locals(yexpr, loc_caps)
            mut_caps.update(m)
            read_caps.update(r)
            cap_types.update(t)

      def _eval_with_locals(
        sub: ASTNode | None,
        loc_caps: dict[str, tuple[set[str], set[str], dict[str, Type]]],
      ) -> tuple[set[str], set[str], dict[str, Type]]:
        if isinstance(sub, (IdentifierNode, MoveNode)) and sub.name in loc_caps:
          m0, r0, t0 = loc_caps[sub.name]
          return (set(m0), set(r0), dict(t0))
        return BorrowChecker.collect_expr_closure_captures(checker, sub)

      for case in expr.cases:
        if isinstance(case.body, BlockNode):
          _walk_match_closures(case.body, {})
        else:
          m, r, t = BorrowChecker.collect_expr_closure_captures(
            checker, case.body
          )
          mut_caps.update(m)
          read_caps.update(r)
          cap_types.update(t)
      return (mut_caps, read_caps, cap_types)
    if isinstance(expr, CallNode):
      ret_t = checker.node_types.get(expr)
      if BorrowChecker.type_can_hold_stack_borrow(
        ret_t, symbol_table=checker.symbol_table, checker=checker
      ):
        if isinstance(expr.callee, MemberAccessNode):
          m, r, t = BorrowChecker.collect_expr_closure_captures(
            checker, expr.callee.receiver
          )
          mut_caps.update(m)
          read_caps.update(r)
          cap_types.update(t)
        else:
          m, r, t = BorrowChecker.collect_expr_closure_captures(
            checker, expr.callee
          )
          mut_caps.update(m)
          read_caps.update(r)
          cap_types.update(t)
        for arg in expr.arguments:
          m, r, t = BorrowChecker.collect_expr_closure_captures(
            checker, arg.expr
          )
          mut_caps.update(m)
          read_caps.update(r)
          cap_types.update(t)
      return (mut_caps, read_caps, cap_types)
    return (mut_caps, read_caps, cap_types)

  @staticmethod
  def collect_expr_proto_ancestors(
    symbol_table: SymbolTable, expr: ASTNode | None
  ) -> set[str]:
    """Recursively collects prototype ancestor names carried by *expr* (incl.
    structs, arrays, maps, member/index projections, match, and conditionals).
    """
    if expr is None:
      return set()
    if isinstance(expr, CloneNode):
      out = BorrowChecker.collect_expr_proto_ancestors(symbol_table, expr.expr)
      src_id = ArenaChecker.get_root_identifier(expr.expr)
      if src_id is not None:
        src_sym = symbol_table.lookup(src_id.name)
        if isinstance(src_sym, VariableSymbol):
          out.add(src_sym.name)
          out.update(src_sym.proto_ancestors)
      return out
    if isinstance(expr, (IdentifierNode, MoveNode)):
      src_sym = symbol_table.lookup(expr.name)
      if isinstance(src_sym, VariableSymbol):
        return set(src_sym.proto_ancestors)
      return set()
    if isinstance(expr, MemberAccessNode):
      return BorrowChecker.collect_expr_proto_ancestors(
        symbol_table, expr.receiver
      )
    if isinstance(expr, IndexExprNode):
      return BorrowChecker.collect_expr_proto_ancestors(
        symbol_table, expr.array
      )
    if isinstance(expr, (UnaryOpNode, CastExprNode, CopyNode)):
      return BorrowChecker.collect_expr_proto_ancestors(symbol_table, expr.expr)
    if isinstance(expr, StructInitializerNode):
      out = set()
      for f in expr.fields:
        out.update(
          BorrowChecker.collect_expr_proto_ancestors(symbol_table, f.expr)
        )
      return out
    if isinstance(expr, ArrayLiteralNode):
      out = set()
      for elem in expr.elements:
        out.update(
          BorrowChecker.collect_expr_proto_ancestors(symbol_table, elem)
        )
      return out
    if isinstance(expr, MapLiteralNode):
      out = set()
      for entry in expr.entries:
        out.update(
          BorrowChecker.collect_expr_proto_ancestors(symbol_table, entry.key)
        )
        out.update(
          BorrowChecker.collect_expr_proto_ancestors(symbol_table, entry.value)
        )
      return out
    if isinstance(expr, TernaryExprNode):
      return BorrowChecker.collect_expr_proto_ancestors(
        symbol_table, expr.true_expr
      ) | BorrowChecker.collect_expr_proto_ancestors(
        symbol_table, expr.false_expr
      )
    if isinstance(expr, BinaryOpNode) and expr.op == "??":
      return BorrowChecker.collect_expr_proto_ancestors(
        symbol_table, expr.left
      ) | BorrowChecker.collect_expr_proto_ancestors(symbol_table, expr.right)
    if isinstance(expr, MatchExprNode):
      out: set[str] = set()

      def _eval_proto(
        sub: ASTNode | None, loc: dict[str, set[str]]
      ) -> set[str]:
        if isinstance(sub, (IdentifierNode, MoveNode)) and sub.name in loc:
          return set(loc[sub.name])
        return BorrowChecker.collect_expr_proto_ancestors(symbol_table, sub)

      def _walk_match_proto(stmt: Any, loc: dict[str, set[str]]) -> None:
        if stmt is None:
          return
        if isinstance(stmt, BlockNode):
          blk_loc = {k: set(v) for k, v in loc.items()}
          for s in stmt.statements:
            _walk_match_proto(s, blk_loc)
          return
        if isinstance(stmt, VarDeclNode):
          for i, name in enumerate(stmt.names):
            init_e = (
              stmt.exprs[0]
              if len(stmt.exprs) == 1
              else (stmt.exprs[i] if i < len(stmt.exprs) else None)
            )
            loc[name] = (
              _eval_proto(init_e, loc) if init_e is not None else set()
            )
          return
        if isinstance(stmt, AssignmentNode):
          for i, target in enumerate(stmt.targets):
            rhs = (
              stmt.exprs[0]
              if len(stmt.exprs) == 1
              else (stmt.exprs[i] if i < len(stmt.exprs) else None)
            )
            if rhs is None:
              continue
            if isinstance(target, IdentifierNode) and target.name in loc:
              loc[target.name] = _eval_proto(rhs, loc)
          return
        if isinstance(stmt, IfNode):
          _walk_match_proto(stmt.then_block, loc)
          _walk_match_proto(stmt.else_block, loc)
          return
        if isinstance(stmt, GuardStmtNode):
          _walk_match_proto(stmt.else_block, loc)
          return
        if isinstance(stmt, (WhileNode, ForNode)):
          _walk_match_proto(stmt.block, loc)
          return
        if isinstance(stmt, MatchExprNode):
          out.update(
            BorrowChecker.collect_expr_proto_ancestors(symbol_table, stmt)
          )
          return
        if isinstance(stmt, YieldNode):
          for yexpr in stmt.expressions:
            out.update(_eval_proto(yexpr, loc))

      for case in expr.cases:
        if isinstance(case.body, BlockNode):
          _walk_match_proto(case.body, {})
        else:
          out.update(
            BorrowChecker.collect_expr_proto_ancestors(symbol_table, case.body)
          )
      return out
    return set()

  @staticmethod
  def _collect_closure_capture_borrows(
    checker: Any,
    expr: ASTNode,
    borrows: list[tuple[str, list[str], bool]],
  ) -> None:
    """Appends borrows for outer variables captured by a closure callee or
    argument (including closures stored in struct fields or collections).
    """
    mut_caps, read_caps, _ = BorrowChecker.collect_expr_closure_captures(
      checker, expr
    )
    for name in sorted(mut_caps):
      c_root, c_path = checker.canonicalize_lvalue_path(name, [])
      borrows.append((c_root, c_path, True))
    for name in sorted(read_caps - mut_caps):
      c_root, c_path = checker.canonicalize_lvalue_path(name, [])
      borrows.append((c_root, c_path, False))

  @staticmethod
  def _format_field_alias_hint(
    r1: str, field_path: str, *, is_method: bool
  ) -> str:
    """Formats the aliasing hint when a parent and its field overlap."""
    lead = (
      f"Invoking a mutating method on '{r1}' conflicts with borrowing its "
      f"field '{r1}.{field_path}'."
      if is_method
      else (
        f"Mutably borrowing '{r1}' conflicts with also borrowing its field "
        f"'{r1}.{field_path}' in the same call."
      )
    )
    return (
      f"{lead} Snapshot the field first with "
      f"'let tmp = copy {r1}.{field_path};' (or 'let tmp = {r1}.{field_path};' "
      "for primitives), or pass disjoint fields directly."
    )

  @staticmethod
  def _check_borrow_conflicts(
    checker: Any,
    node: CallNode,
    borrows: list[tuple[str, list[str], bool]],
    receiver_count: int = 0,
  ) -> None:
    """Checks pairwise exclusivity and prototype-ancestor conflicts among
    borrows.
    """
    reported_recv_targets: set[int] = set()
    for i in range(len(borrows)):
      for j in range(i + 1, len(borrows)):
        if i < receiver_count and j < receiver_count:
          continue
        if i < receiver_count and j in reported_recv_targets:
          continue
        r1, p1, m1 = borrows[i]
        r2, p2, m2 = borrows[j]
        if r1 == r2:
          # Prefix/index overlap means one borrow may alias the other.
          overlap = BorrowChecker.paths_overlap(p1, p2)
          if overlap and (m1 or m2):
            if i < receiver_count:
              reported_recv_targets.add(j)
            has_idx1 = any(s.startswith("[") for s in p1)
            has_idx2 = any(s.startswith("[") for s in p2)
            if has_idx1 and has_idx2:
              msg = (
                f"Aliasing conflict: cannot mutably borrow an element of "
                f"'{r1}' while borrowing another element of '{r1}' in the same "
                "call (the compiler cannot prove the indices are distinct)."
              )
              hint = (
                f"To swap two elements in a collection, use "
                f"'{r1}.swap(i, j)'. For distinct constant positions, use "
                "literal indices; otherwise bind a local snapshot with 'copy' "
                "or pass the collection and indices."
              )
            elif (
              (not p1 and p2)
              or (not p2 and p1)
              or (i < receiver_count and bool(p2) and not has_idx2)
            ):
              sub_parts = p2 or p1
              msg = (
                f"Aliasing conflict: variable '{r1}' (or a sub-field) "
                "is mutably borrowed and cannot be borrowed again in the "
                "same call."
              )
              if any(s.startswith("[") for s in sub_parts):
                hint = (
                  f"Mutating '{r1}' (such as pushing or resizing) conflicts "
                  f"with borrowing one of its elements in the same call. "
                  f"Pass disjoint fields of '{r1}', accept the index and "
                  "mutable container as separate parameters (e.g. "
                  "'func f(idx: int, var items: ...)'), or bind a local "
                  "'copy' if a read-only snapshot suffices."
                )
              else:
                hint = BorrowChecker._format_field_alias_hint(
                  r1, ".".join(sub_parts), is_method=i < receiver_count
                )
            else:
              msg = (
                f"Aliasing conflict: variable '{r1}' (or a sub-field) "
                "is mutably borrowed and cannot be borrowed again in the same "
                "call."
              )
              hint = (
                f"Pass distinct variables, pass a local 'copy' snapshot for "
                f"the read-only argument, or combine the update into a single "
                f"method on '{r1}'."
              )
            checker.error(msg, node=node, code="E_BORROW_ALIAS", hint=hint)
        else:
          # Mutably borrowing a prototype while borrowing its clone can corrupt
          # live delegated state.
          sym1 = BorrowChecker.lookup_lvalue_root_symbol(
            checker.symbol_table, r1
          )
          sym2 = BorrowChecker.lookup_lvalue_root_symbol(
            checker.symbol_table, r2
          )
          if isinstance(sym1, VariableSymbol) and isinstance(
            sym2, VariableSymbol
          ):
            if m1 and (r1 in sym2.proto_ancestors):
              if i < receiver_count:
                reported_recv_targets.add(j)
              checker.error(
                f"Aliasing conflict: prototype '{r1}' is mutably borrowed "
                f"while its cloned descendant '{r2}' is borrowed in the same "
                "call.",
                node=node,
                code="E_BORROW_ALIAS",
                hint=(
                  f"Because '{r2}' delegates unshadowed fields live to "
                  f"'{r1}', mutating '{r1}' mid-call can change '{r2}' while "
                  f"it is borrowed. Separate reading '{r2}' from mutating "
                  f"'{r1}'."
                ),
              )
            elif m2 and (r2 in sym1.proto_ancestors):
              if i < receiver_count:
                reported_recv_targets.add(j)
              checker.error(
                f"Aliasing conflict: prototype '{r2}' is mutably borrowed "
                f"while its cloned descendant '{r1}' is borrowed in the same "
                "call.",
                node=node,
                code="E_BORROW_ALIAS",
                hint=(
                  f"Because '{r1}' delegates unshadowed fields live to "
                  f"'{r2}', mutating '{r2}' mid-call can change '{r1}' while "
                  f"it is borrowed. Separate reading '{r1}' from mutating "
                  f"'{r2}'."
                ),
              )

  @staticmethod
  def _check_inline_rvalue_proto_conflicts(
    checker: Any,
    node: CallNode,
    borrows: list[tuple[str, list[str], bool]],
  ) -> None:
    """Rejects passing an inline container/struct/clone carrying a cloned
    prototype alongside a mutable borrow of its prototype ancestor (SEM-13).
    """
    mut_roots = {r for r, _p, is_mut in borrows if is_mut}
    if not mut_roots:
      return
    exprs: list[ASTNode] = [a.expr for a in node.arguments]
    if isinstance(node.callee, MemberAccessNode):
      exprs.append(node.callee.receiver)
    for expr in exprs:
      if checker._get_lvalue_path(expr) is not None:
        continue
      ancestors = BorrowChecker.collect_expr_proto_ancestors(
        checker.symbol_table, expr
      )
      for anc in sorted(ancestors & mut_roots):
        checker.error(
          f"Aliasing conflict: prototype '{anc}' is mutably borrowed while "
          "its cloned descendant is borrowed in the same call.",
          node=node,
          code="E_BORROW_ALIAS",
          hint=(
            f"Because the cloned prototype delegates unshadowed fields live "
            f"to '{anc}', mutating '{anc}' mid-call can corrupt it while it "
            "is borrowed."
          ),
        )

  @staticmethod
  def check_aliasing(
    checker: Any,
    node: CallNode,
    signature: FunctionType,
    is_constructor: bool = False,
  ) -> None:
    """Verifies that call receiver, arguments, and closure captures do not alias
    mutably.
    """
    borrows: list[tuple[str, list[str], bool]] = []
    BorrowChecker._collect_receiver_borrow(
      checker, node, is_constructor, borrows
    )
    receiver_count = len(borrows)
    BorrowChecker._collect_argument_borrows(
      checker, node, signature, is_constructor, borrows
    )
    BorrowChecker._collect_closure_capture_borrows(
      checker, node.callee, borrows
    )
    for arg in node.arguments:
      BorrowChecker._collect_closure_capture_borrows(checker, arg.expr, borrows)
    BorrowChecker._check_borrow_conflicts(
      checker, node, borrows, receiver_count=receiver_count
    )
    BorrowChecker._check_inline_rvalue_proto_conflicts(checker, node, borrows)
