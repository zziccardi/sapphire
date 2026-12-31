"""Stack-borrow, heap-box, container-mutation, and aliasing checks.

Composes `BorrowStackMixin` with lvalue-path and call-site aliasing checks.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, override

from sapphire.common.diagnostics import (
  ImmutableFieldFix,
  ImmutableMethodFix,
  ImmutableVarFix,
)
from sapphire.common.error_codes import ErrorCode
from sapphire.parser.ast import (
  ArrayLiteralNode,
  ASTNode,
  CallNode,
  CloneNode,
  CopyNode,
  IdentifierNode,
  IndexExprNode,
  LambdaNode,
  LiteralNode,
  MapLiteralNode,
  MemberAccessNode,
  StructInitializerNode,
  TraitMemberNode,
)
from sapphire.semantics.borrow_stack import BorrowStackMixin
from sapphire.semantics.expr_dataflow_walker import (
  ExprDataflowWalker,
  get_lvalue_root_identifier,
)
from sapphire.semantics.symbol_table import (
  CoroutineType,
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


@dataclass(slots=True)
class ExprClosureCaptures:
  """Collected closure capture roots, field paths, and types for an expr."""

  mutated: set[str] = field(default_factory=set)
  read: set[str] = field(default_factory=set)
  captured_types: dict[str, Type] = field(default_factory=dict)
  mutated_paths: set[tuple[str, tuple[str, ...]]] = field(default_factory=set)
  read_paths: set[tuple[str, tuple[str, ...]]] = field(default_factory=set)

  def copy(self) -> ExprClosureCaptures:
    """Returns a shallow copy of all capture sets and type mappings."""
    return ExprClosureCaptures(
      mutated=set(self.mutated),
      read=set(self.read),
      captured_types=dict(self.captured_types),
      mutated_paths=set(self.mutated_paths),
      read_paths=set(self.read_paths),
    )

  def update(self, other: ExprClosureCaptures) -> None:
    """Merges another ExprClosureCaptures record into this one."""
    self.mutated.update(other.mutated)
    self.read.update(other.read)
    self.captured_types.update(other.captured_types)
    self.mutated_paths.update(other.mutated_paths)
    self.read_paths.update(other.read_paths)


class _ClosureCapturesWalker(ExprDataflowWalker[ExprClosureCaptures]):
  """Dataflow walker collecting closure capture sets carried by expressions."""

  def __init__(self, checker: Any) -> None:
    self._checker = checker

  @override
  def empty(self) -> ExprClosureCaptures:
    return ExprClosureCaptures()

  @override
  def merge(
    self, acc: ExprClosureCaptures, other: ExprClosureCaptures
  ) -> ExprClosureCaptures:
    acc.update(other)
    return acc

  @override
  def copy_value(self, val: ExprClosureCaptures) -> ExprClosureCaptures:
    return val.copy()

  @override
  def eval_lambda(
    self, node: LambdaNode, env: dict[str, ExprClosureCaptures], extra: Any
  ) -> ExprClosureCaptures:
    out = ExprClosureCaptures()
    caps = self._checker.context.get_closure_captures(node)
    if caps is not None:
      out.mutated.update(caps.mutated)
      out.read.update(caps.read)
      out.mutated_paths.update(caps.mutated_paths)
      out.read_paths.update(caps.read_paths)
      out.captured_types.update(caps.captured_types)
    return out

  @override
  def eval_ident(
    self,
    name: str,
    *,
    is_move: bool,
    node: ASTNode,
    env: dict[str, ExprClosureCaptures],
    extra: Any,
  ) -> ExprClosureCaptures:
    out = ExprClosureCaptures()
    sym = self._checker.symbol_table.lookup(name)
    if isinstance(sym, VariableSymbol):
      out.mutated.update(sym.closure_mutated_captures)
      out.read.update(sym.closure_read_captures)
      out.mutated_paths.update(sym.closure_mutated_paths)
      out.read_paths.update(sym.closure_read_paths)
      if sym.closure_captured_types is not None:
        out.captured_types.update(sym.closure_captured_types)
    return out

  @override
  def eval_call(
    self, node: CallNode, env: dict[str, ExprClosureCaptures], extra: Any
  ) -> ExprClosureCaptures:
    out = ExprClosureCaptures()
    ret_t = self._checker.node_types.get(node)
    if BorrowChecker.type_can_hold_stack_borrow(
      ret_t, symbol_table=self._checker.symbol_table, checker=self._checker
    ):
      if isinstance(node.callee, MemberAccessNode):
        out.update(self.eval_expr(node.callee.receiver, env, extra))
      else:
        out.update(self.eval_expr(node.callee, env, extra))
      for arg in node.arguments:
        out.update(self.eval_expr(arg.expr, env, extra))
    return out


class _ProtoAncestorsWalker(ExprDataflowWalker[set[str]]):
  """Dataflow walker collecting prototype ancestor names carried by exprs."""

  def __init__(self, symbol_table: SymbolTable) -> None:
    self._symbol_table = symbol_table

  @override
  def empty(self) -> set[str]:
    return set()

  @override
  def merge(self, acc: set[str], other: set[str]) -> set[str]:
    acc.update(other)
    return acc

  @override
  def copy_value(self, val: set[str]) -> set[str]:
    return set(val)

  @override
  def eval_clone(
    self, node: CloneNode, env: dict[str, set[str]], extra: Any
  ) -> set[str]:
    out = self.eval_expr(node.expr, env, extra)
    src_id = get_lvalue_root_identifier(node.expr)
    if src_id is not None:
      if src_id.name in env:
        out.update(env[src_id.name])
      src_sym = self._symbol_table.lookup(src_id.name)
      if isinstance(src_sym, VariableSymbol):
        out.add(src_sym.name)
        out.update(src_sym.proto_ancestors)
    return out

  @override
  def eval_ident(
    self,
    name: str,
    *,
    is_move: bool,
    node: ASTNode,
    env: dict[str, set[str]],
    extra: Any,
  ) -> set[str]:
    src_sym = self._symbol_table.lookup(name)
    if isinstance(src_sym, VariableSymbol):
      return set(src_sym.proto_ancestors)
    return set()


class BorrowChecker(BorrowStackMixin):
  """Validates stack borrows, container mutations, and aliasing."""

  @staticmethod
  def _const_index_segment(
    symbol_table: SymbolTable,
    index_node: ASTNode,
    _seen: set[int] | None = None,
  ) -> str:
    """Returns a constant index token for provably constant indices, or '[]'."""
    from sapphire.semantics.const_eval import const_index_segment

    return const_index_segment(symbol_table, index_node, _seen)

  @staticmethod
  def eval_const_index_token(
    symbol_table: SymbolTable, expr: ASTNode
  ) -> str | None:
    """Evaluates *expr* to a constant index token at declaration time."""
    seg = BorrowChecker._const_index_segment(symbol_table, expr)
    return seg if seg != "[]" else None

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
  def _resolve_receiver_method_modifier(
    checker: Any,
    receiver_node: ASTNode,
    member_name: str,
  ) -> tuple[Type | None, bool, bool, str | None]:
    """Unwraps *receiver_node*'s type and returns
    `(receiver_type, is_shared_ref, has_method, modifier)`.
    """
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

    if isinstance(receiver_type, StructType):
      method = receiver_type.get_method(member_name, checker.symbol_table)
      if method:
        return receiver_type, is_shared_ref, True, method.modifier
      return receiver_type, is_shared_ref, False, None
    if isinstance(receiver_type, TraitType):
      trait_fn = receiver_type.methods.get(member_name)
      if trait_fn:
        mod = (
          trait_fn.ast_decl.modifier
          if isinstance(trait_fn.ast_decl, TraitMemberNode)
          else None
        )
        return receiver_type, is_shared_ref, True, mod
      return receiver_type, is_shared_ref, False, None
    if isinstance(receiver_type, CoroutineType) and member_name in (
      "step",
      "reset",
      "is_done",
    ):
      mod = "var" if member_name in ("step", "reset") else None
      return receiver_type, is_shared_ref, True, mod
    return receiver_type, is_shared_ref, False, None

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
    receiver_type, is_shared_ref, has_method, modifier = (
      BorrowChecker._resolve_receiver_method_modifier(
        checker, receiver_node, node.callee.member
      )
    )
    if not (has_method and modifier != "static"):
      return

    is_mutable = modifier == "var"
    if is_mutable and is_shared_ref:
      checker.error(
        f"Cannot invoke mutating method '{node.callee.member}' "
        "through deeply immutable 'SharedRef'.",
        node=node, code=ErrorCode.E_IMMUTABLE_ASSIGN,
      )
    res = checker._get_lvalue_path(receiver_node)
    if not res:
      if is_mutable:
        immut = BorrowChecker.find_immutable_target_in_chain(
          checker, receiver_node
        )
        if immut is not None:
          checker.error(
            f"Cannot invoke mutating method '{node.callee.member}' "
            f"through constant field '{immut[0]}' of '{immut[1]}'.",
            node=node, code=ErrorCode.E_IMMUTABLE_ASSIGN,
            data=ImmutableFieldFix(immut[1], immut[0]),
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
        node=node, code=ErrorCode.E_FROZEN_LVALUE,
        hint=checker.format_frozen_lvalue_hint(frozen),
        related=checker.build_frozen_lvalue_related(frozen),
        data=checker.build_frozen_lvalue_data(frozen),
      )
    BorrowChecker._check_immutable_root_or_field(
      checker,
      root,
      receiver_node,
      node,
      var_msg=f"Cannot invoke mutating method '{node.callee.member}' on "
      f"constant variable '{root}'.",
      field_fmt=(
        f"Cannot invoke mutating method '{node.callee.member}' "
        "through constant field '{field}' of '{owner}'."
      ),
    )

  @staticmethod
  def _check_immutable_root_or_field(
    checker: Any,
    root: str,
    expr: ASTNode,
    node: CallNode,
    *,
    var_msg: str,
    field_fmt: str,
  ) -> None:
    """Emits structured immutability diagnostics for a root or field chain."""
    root_sym = BorrowChecker.lookup_lvalue_root_symbol(
      checker.symbol_table, root
    )
    if isinstance(root_sym, VariableSymbol) and not root_sym.is_mutable:
      fix = ImmutableMethodFix() if root == "self" else ImmutableVarFix(root)
      checker.error(
        var_msg,
        node=node,
        code=ErrorCode.E_IMMUTABLE_ASSIGN,
        hint=BorrowChecker._closure_capture_hint(root_sym),
        data=fix,
      )
      return
    immut = BorrowChecker.find_immutable_target_in_chain(checker, expr)
    if immut is not None:
      checker.error(
        field_fmt.format(field=immut[0], owner=immut[1]),
        node=node,
        code=ErrorCode.E_IMMUTABLE_ASSIGN,
        data=ImmutableFieldFix(immut[1], immut[0]),
      )

  @staticmethod
  def _closure_capture_hint(sym: VariableSymbol) -> str | None:
    """Returns a SharedRef hint when mutating an immutable closure capture."""
    if not getattr(sym, "is_closure_capture", False):
      return None
    return (
      "Captured closure bindings are immutable; wrap shared mutable state "
      "in 'SharedRef<T>' or pass a 'var' parameter."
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
          node=node, code=ErrorCode.E_IMMUTABLE_ASSIGN,
        )
      res = checker._get_lvalue_path(arg.expr)
      if not res:
        if is_mutable:
          immut = BorrowChecker.find_immutable_target_in_chain(
            checker, arg.expr
          )
          if immut is not None:
            checker.error(
              f"Cannot pass constant field '{immut[0]}' of '{immut[1]}' "
              "to mutable 'var' parameter.",
              node=node, code=ErrorCode.E_IMMUTABLE_ASSIGN,
              data=ImmutableFieldFix(immut[1], immut[0]),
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
              node=node, code=ErrorCode.E_IMMUTABLE_ASSIGN,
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
            node=node, code=ErrorCode.E_FROZEN_LVALUE,
            hint=checker.format_frozen_lvalue_hint(frozen),
            related=checker.build_frozen_lvalue_related(frozen),
            data=checker.build_frozen_lvalue_data(frozen),
          )
        BorrowChecker._check_immutable_root_or_field(
          checker,
          root,
          arg.expr,
          node,
          var_msg=f"Cannot pass constant variable '{root}' to mutable 'var' "
          "parameter.",
          field_fmt=(
            "Cannot pass constant field '{field}' of '{owner}' "
            "to mutable 'var' parameter."
          ),
        )

  @staticmethod
  def collect_expr_closure_captures(
    checker: Any, expr: ASTNode | None
  ) -> ExprClosureCaptures:
    """Recursively collects capture roots, field paths, and types for closures
    referenced directly or stored inside structs, arrays, maps, or conditionals.
    """
    if expr is None:
      return ExprClosureCaptures()
    return _ClosureCapturesWalker(checker).eval_expr(expr)

  @staticmethod
  def collect_expr_proto_ancestors(
    symbol_table: SymbolTable, expr: ASTNode | None
  ) -> set[str]:
    """Recursively collects prototype ancestor names carried by *expr* (incl.
    structs, arrays, maps, member/index projections, match, and conditionals).
    """
    if expr is None:
      return set()
    return _ProtoAncestorsWalker(symbol_table).eval_expr(expr)

  @staticmethod
  def _collect_closure_capture_borrows(
    checker: Any,
    expr: ASTNode,
    borrows: list[tuple[str, list[str], bool]],
  ) -> None:
    """Appends field-path borrows for outer variables captured by a closure
    callee or argument (including closures in struct fields or collections).
    """
    caps = BorrowChecker.collect_expr_closure_captures(checker, expr)
    mut_paths = set(caps.mutated_paths)
    covered_mut = {r for r, _ in mut_paths}
    for name in caps.mutated - covered_mut:
      mut_paths.add((name, ()))
    read_paths = set(caps.read_paths)
    covered_read = {r for r, _ in read_paths}
    for name in (caps.read - caps.mutated) - covered_read:
      read_paths.add((name, ()))
    for root, path in sorted(mut_paths):
      c_root, c_path = checker.canonicalize_lvalue_path(root, list(path))
      borrows.append((c_root, c_path, True))
    for root, path in sorted(read_paths - mut_paths):
      c_root, c_path = checker.canonicalize_lvalue_path(root, list(path))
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
    borrow_groups: list[int] | None = None,
  ) -> None:
    """Checks pairwise exclusivity and prototype-ancestor conflicts among
    borrows.
    """
    reported_recv_targets: set[int] = set()
    for i in range(len(borrows)):
      for j in range(i + 1, len(borrows)):
        if (
          borrow_groups is not None and borrow_groups[i] == borrow_groups[j]
        ) or (i < receiver_count and j < receiver_count):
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
                "literal or local constant indices; otherwise bind a local "
                "snapshot with 'copy' or pass the collection and indices."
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
    prototype alongside a mutable borrow of its prototype ancestor.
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
    borrow_groups: list[int] = []
    next_group = 1

    BorrowChecker._collect_receiver_borrow(
      checker, node, is_constructor, borrows
    )
    receiver_count = len(borrows)
    borrow_groups.extend([0] * receiver_count)

    arg_start = len(borrows)
    BorrowChecker._collect_argument_borrows(
      checker, node, signature, is_constructor, borrows
    )
    for _ in range(len(borrows) - arg_start):
      borrow_groups.append(next_group)
      next_group += 1

    # Paths emitted from the same closure source share a group so a single
    # closure touching overlapping paths internally (e.g. `arr[0]` and `arr[i]`)
    # does not falsely conflict with itself while still conflicting with other
    # arguments, the receiver, or other closures.
    for cap_expr in (node.callee, *(arg.expr for arg in node.arguments)):
      cap_start = len(borrows)
      BorrowChecker._collect_closure_capture_borrows(checker, cap_expr, borrows)
      if len(borrows) > cap_start:
        borrow_groups.extend([next_group] * (len(borrows) - cap_start))
        next_group += 1

    BorrowChecker._check_borrow_conflicts(
      checker,
      node,
      borrows,
      receiver_count=receiver_count,
      borrow_groups=borrow_groups,
    )
    BorrowChecker._check_inline_rvalue_proto_conflicts(checker, node, borrows)
