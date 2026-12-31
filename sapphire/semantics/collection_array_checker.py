"""Array method validation and shared collection-method call helpers.

Extracted from `sapphire/semantics/collection_checker.py`.
"""

from __future__ import annotations

from typing import Any

from sapphire.common.diagnostics import (
  ImmutableFieldFix,
  ImmutableMethodFix,
  ImmutableVarFix,
)
from sapphire.common.error_codes import ErrorCode
from sapphire.parser.ast import (
  ASTNode,
  BinaryOpNode,
  CallNode,
  IdentifierNode,
  LambdaNode,
  LiteralNode,
  MemberAccessNode,
  TernaryExprNode,
)
from sapphire.semantics.arena_checker import ArenaChecker
from sapphire.semantics.borrow_checker import BorrowChecker
from sapphire.semantics.symbol_table import (
  ArrayType,
  FunctionType,
  InferredType,
  OptionalType,
  PrimitiveType,
  StringType,
  Type,
  VariableSymbol,
)


def _call_receiver(node: CallNode) -> ASTNode:
  assert isinstance(node.callee, MemberAccessNode)
  return node.callee.receiver


def _is_non_copyable_elem(checker: Any, elem_type: Type) -> bool:
  """Returns True if returning an element from push/insert would duplicate
  move-only RAII or SharedRef ownership.
  """
  return (
    elem_type.is_move_only_type(checker.symbol_table)
    or elem_type.is_shared_ref_lvalue_type()
  )


class CollectionArrayMixin:
  """Validates array method calls and shared collection argument binding."""

  @staticmethod
  def _bind_args(
    arguments: list[Any],
    param_names: list[str],
    checker: Any | None = None,
    method_name: str | None = None,
  ) -> dict[str, Any]:
    """Maps positional and named call arguments to parameter names and validates
    arity/names.
    """
    bound: dict[str, Any] = {}
    label = f".{method_name}()" if method_name else "collection method"
    reported_too_many = False
    for idx, arg in enumerate(arguments):
      if arg.name:
        if arg.name not in param_names:
          if checker is not None:
            checker.error(f"Unknown named argument '{arg.name}' in {label}.")
          continue
        if arg.name in bound:
          if checker is not None:
            checker.error(f"Duplicate argument '{arg.name}' in {label}.")
          continue
        bound[arg.name] = arg
      elif idx < len(param_names):
        pname = param_names[idx]
        if pname in bound:
          if checker is not None:
            checker.error(f"Duplicate argument '{pname}' in {label}.")
          continue
        bound[pname] = arg
      else:
        if checker is not None and not reported_too_many:
          noun = "argument" if len(param_names) == 1 else "arguments"
          checker.error(
            f"{label} takes at most {len(param_names)} {noun}, "
            f"got {len(arguments)}."
          )
          reported_too_many = True
    return bound

  @staticmethod
  def _check_mutating_receiver(
    checker: Any,
    receiver: Any,
    method_label: str,
    action_desc: str,
    include_iteration_hint: bool = False,
  ) -> None:
    """Validates that a collection receiver is mutable and not frozen."""
    has_shared = checker.has_shared_ref_base(receiver)
    if has_shared:
      checker.error(
        f"Cannot invoke {action_desc} '{method_label}' through deeply "
        "immutable 'SharedRef'.",
        code=ErrorCode.E_IMMUTABLE_ASSIGN,
      )
    res = BorrowChecker.get_lvalue_path(checker.symbol_table, receiver)
    if res:
      r, path = res
      sym = BorrowChecker.lookup_lvalue_root_symbol(checker.symbol_table, r)
      if isinstance(sym, VariableSymbol) and not sym.is_mutable:
        fix = ImmutableMethodFix() if r == "self" else ImmutableVarFix(r)
        checker.error(
          f"Cannot invoke {action_desc} '{method_label}' on constant "
          f"variable '{r}'.",
          code=ErrorCode.E_IMMUTABLE_ASSIGN,
          hint=BorrowChecker._closure_capture_hint(sym),
          data=fix,
        )
      else:
        immut = BorrowChecker.find_immutable_target_in_chain(checker, receiver)
        if immut is not None:
          checker.error(
            f"Cannot invoke {action_desc} '{method_label}' through constant "
            f"field '{immut[0]}' of '{immut[1]}'.",
            code=ErrorCode.E_IMMUTABLE_ASSIGN,
            data=ImmutableFieldFix(immut[1], immut[0]),
          )
      frozen = checker.get_frozen_lvalue(r, path)
      if frozen is not None:
        checker.error(
          f"Cannot invoke {action_desc} '{method_label}' on '{r}' "
          f"while it is frozen ({frozen.reason}).",
          code=ErrorCode.E_FROZEN_LVALUE,
          hint=checker.format_frozen_lvalue_hint(frozen),
          related=checker.build_frozen_lvalue_related(frozen),
          data=checker.build_frozen_lvalue_data(frozen),
        )
    elif isinstance(receiver, IdentifierNode):
      sym = checker.symbol_table.lookup(receiver.name)
      if isinstance(sym, VariableSymbol) and not sym.is_mutable:
        name = receiver.name
        fix = ImmutableMethodFix() if name == "self" else ImmutableVarFix(name)
        checker.error(
          f"Cannot invoke {action_desc} '{method_label}' on constant "
          f"variable '{name}'.",
          code=ErrorCode.E_IMMUTABLE_ASSIGN,
          data=fix,
        )
    else:
      immut = BorrowChecker.find_immutable_target_in_chain(checker, receiver)
      if immut is not None:
        checker.error(
          f"Cannot invoke {action_desc} '{method_label}' through constant "
          f"field '{immut[0]}' of '{immut[1]}'.",
          code=ErrorCode.E_IMMUTABLE_ASSIGN,
          data=ImmutableFieldFix(immut[1], immut[0]),
        )
      elif not has_shared:
        checker.error(
          f"Cannot invoke {action_desc} '{method_label}' on a temporary value.",
          code=ErrorCode.E_IMMUTABLE_ASSIGN,
          hint="Assign the collection to a 'var' variable before mutating it.",
        )

  @staticmethod
  def _visit_callback_with_frozen_receiver(
    checker: Any,
    receiver: Any,
    callback_expr: Any,
    expected_fn_type: FunctionType,
    freeze_label: str,
  ) -> Type:
    """Evaluates a collection callback while freezing the receiver lvalue.

    Freezing prevents mutations to the iterated collection from inside the
    callback (e.g. arr.map(x -> arr.push(x))).
    """
    from sapphire.semantics.symbol_table import FrozenLvalue

    old_expected = checker.expected_type
    checker.expected_type = expected_fn_type
    recv_res = BorrowChecker.get_lvalue_path(checker.symbol_table, receiver)
    canon_recv_root: str | None = None
    canon_recv_path: list[str] = []
    if recv_res:
      c_root, c_path = checker.canonicalize_lvalue_path(
        recv_res[0], recv_res[1]
      )
      canon_recv_root = c_root
      canon_recv_path = c_path
      checker.temporary_frozen_lvalues.append(
        FrozenLvalue(
          root=c_root,
          path=c_path,
          reason=freeze_label,
          kind="callback",
          bind_line=getattr(receiver, "start_line", None),
          bind_node=receiver,
          is_mutable=False,
        )
      )
    try:
      cb_type = checker.visit(callback_expr)
      if recv_res is not None and not isinstance(callback_expr, LambdaNode):
        caps = BorrowChecker.collect_expr_closure_captures(
          checker, callback_expr
        )
        # Canonicalize mutated capture paths and compare against the receiver
        # path so pre-bound closures mutating disjoint sibling fields (e.g.
        # `s.count` during `s.items.map(cb)`) match inline lambda semantics.
        mut_paths = set(caps.mutated_paths)
        covered_mut = {r for r, _ in mut_paths}
        for root_name in caps.mutated - covered_mut:
          mut_paths.add((root_name, ()))
        has_conflict = False
        for m_root, m_path in mut_paths:
          cm_root, cm_path = checker.canonicalize_lvalue_path(
            m_root, list(m_path)
          )
          if cm_root == canon_recv_root and BorrowChecker.paths_overlap(
            cm_path, canon_recv_path
          ):
            has_conflict = True
            break
        if has_conflict:
          if isinstance(callback_expr, IdentifierNode):
            checker.error(
              f"Cannot pass closure '{callback_expr.name}' that mutates "
              f"'{recv_res[0]}' into {freeze_label} (mutable aliasing "
              "violation).",
              node=callback_expr,
            )
          else:
            checker.error(
              f"Cannot pass closure that mutates '{recv_res[0]}' into "
              f"{freeze_label} (mutable aliasing violation).",
              node=callback_expr,
            )
      return cb_type
    finally:
      if recv_res:
        checker.temporary_frozen_lvalues.pop()
      checker.expected_type = old_expected

  @staticmethod
  def _check_in_place_arg(
    checker: Any, in_place_arg: Any, method_name: str
  ) -> bool:
    """Validates an optional 'in_place' bool argument; returns True if
    potentially
    mutating.
    """
    if not in_place_arg:
      return False
    in_p_type = checker.visit(in_place_arg.expr)
    if not in_p_type.is_compatible(PrimitiveType("bool")):
      checker.error(
        f"'in_place' parameter in .{method_name}() must be 'bool', got "
        f"'{in_p_type}'."
      )
    # Any expression other than literal `false` may evaluate to `true` at
    # runtime and must satisfy all in-place mutability/type constraints.
    return not (
      isinstance(in_place_arg.expr, LiteralNode)
      and in_place_arg.expr.value is False
    )

  @staticmethod
  def _check_container_self_aliasing(
    checker: Any,
    receiver: Any,
    arg_expr: Any,
    item_label: str,
    method_name: str,
    node: CallNode,
  ) -> None:
    """Rejects passing an element/projection borrowed from the mutated
    container.

    Prevents reallocation use-after-free when a container mutates its buffer
    while holding a reference into its own storage (e.g. arr.push(arr[0]) or
    mat[0].push(mat[i][0])).
    """
    recv_res = BorrowChecker.get_lvalue_path(checker.symbol_table, receiver)
    if not recv_res:
      return
    r1, p1 = checker.canonicalize_lvalue_path(recv_res[0], recv_res[1])

    def _check_expr(expr: Any) -> None:
      if isinstance(expr, TernaryExprNode):
        _check_expr(expr.true_expr)
        _check_expr(expr.false_expr)
        return
      if isinstance(expr, BinaryOpNode) and expr.op == "??":
        _check_expr(expr.left)
        _check_expr(expr.right)
        return
      arg_res = BorrowChecker.get_lvalue_path(checker.symbol_table, expr)
      if arg_res:
        r2, p2 = checker.canonicalize_lvalue_path(arg_res[0], arg_res[1])
        if r1 == r2 and BorrowChecker.paths_overlap(p1, p2):
          checker.error(
            f"Aliasing conflict: cannot pass {item_label} borrowed from "
            f"'{r1}' into mutating method '{method_name}' on the same "
            "container.",
            node=node,
            code="E_BORROW_ALIAS",
          )

    _check_expr(arg_expr)

  @staticmethod
  def _check_array_map(
    checker: Any, node: CallNode, receiver_type: ArrayType
  ) -> Type:
    elem_type = receiver_type.element_type
    args = CollectionArrayMixin._bind_args(
      node.arguments, ["fn", "in_place"], checker=checker, method_name="map"
    )
    fn_arg = args.get("fn")
    in_place_arg = args.get("in_place")

    if not fn_arg:
      checker.error(".map() requires at least 1 argument (fn).")
      return ArrayType(elem_type, size=receiver_type.size)

    fn_type = CollectionArrayMixin._visit_callback_with_frozen_receiver(
      checker,
      _call_receiver(node),
      fn_arg.expr,
      FunctionType([elem_type], InferredType()),
      ".map() callback",
    )

    ret_elem_type: Type = PrimitiveType("none")
    if not isinstance(fn_type, FunctionType):
      checker.error(f".map() callback must be a function, got '{fn_type}'.")
    else:
      ret_elem_type = fn_type.return_type
      if len(fn_type.param_types) != 1:
        checker.error(
          ".map() callback must take 1 parameter, got "
          f"{len(fn_type.param_types)}."
        )
      elif not elem_type.is_compatible(fn_type.param_types[0]):
        checker.error(
          "Closure parameter type mismatch in .map(). "
          f"Expected '{elem_type}', got '{fn_type.param_types[0]}'."
        )

    is_in_place = CollectionArrayMixin._check_in_place_arg(
      checker, in_place_arg, "map"
    )
    if is_in_place:
      CollectionArrayMixin._check_mutating_receiver(
        checker, _call_receiver(node), ".map()", "in-place transformation"
      )
      if isinstance(fn_type, FunctionType) and not ret_elem_type.is_compatible(
        elem_type
      ):
        checker.error(
          "In-place mapping requires closure return type to match element "
          f"type '{elem_type}', got '{ret_elem_type}'."
        )
      BorrowChecker.validate_container_mutation(
        checker, _call_receiver(node), [fn_arg.expr], error_node=node
      )
      CollectionArrayMixin._bump_arena_container_gen(
        checker, _call_receiver(node), elem_type
      )
      return ArrayType(
        elem_type,
        size=receiver_type.size,
        is_fixed_size=receiver_type.is_fixed_size,
      )

    if receiver_type.size is not None:
      return ArrayType(
        ret_elem_type,
        size=receiver_type.size,
        is_fixed_size=receiver_type.is_fixed_size,
      )
    return ArrayType(ret_elem_type)

  @staticmethod
  def _check_array_filter(
    checker: Any, node: CallNode, receiver_type: ArrayType
  ) -> Type:
    elem_type = receiver_type.element_type
    args = CollectionArrayMixin._bind_args(
      node.arguments, ["fn", "in_place"], checker=checker, method_name="filter"
    )
    fn_arg = args.get("fn")
    in_place_arg = args.get("in_place")

    if not fn_arg:
      checker.error(".filter() requires at least 1 argument (fn).")
      return ArrayType(elem_type)

    fn_type = CollectionArrayMixin._visit_callback_with_frozen_receiver(
      checker,
      _call_receiver(node),
      fn_arg.expr,
      FunctionType([elem_type], PrimitiveType("bool")),
      ".filter() callback",
    )

    if not isinstance(fn_type, FunctionType):
      checker.error(f".filter() predicate must be a function, got '{fn_type}'.")
    else:
      if len(fn_type.param_types) != 1:
        checker.error(
          ".filter() predicate must take 1 parameter, got "
          f"{len(fn_type.param_types)}."
        )
      elif not elem_type.is_compatible(fn_type.param_types[0]):
        checker.error(
          "Closure parameter type mismatch in .filter(). Expected "
          f"'{elem_type}', got '{fn_type.param_types[0]}'."
        )
      if not fn_type.return_type.is_compatible(PrimitiveType("bool")):
        checker.error(
          ".filter() predicate closure must return 'bool', got "
          f"'{fn_type.return_type}'."
        )

    is_in_place = CollectionArrayMixin._check_in_place_arg(
      checker, in_place_arg, "filter"
    )
    if is_in_place:
      # In-place filter changes array length, so fixed-size arrays cannot use
      # it.
      if receiver_type.is_fixed_size:
        checker.error(
          "Cannot invoke in-place '.filter()' on fixed-size array "
          f"'{receiver_type}'."
        )
      CollectionArrayMixin._check_mutating_receiver(
        checker, _call_receiver(node), ".filter()", "in-place transformation"
      )
      checker._widen_dynamic_array_sizes_for_lvalue(_call_receiver(node))
      CollectionArrayMixin._bump_arena_container_gen(
        checker, _call_receiver(node), elem_type
      )
    elif elem_type.is_move_only_type(checker.symbol_table):
      checker.error(
        f"Cannot call non-in-place '.filter()' on array of move-only type "
        f"'{elem_type}'; use '.filter(..., in_place = true)' instead.",
        node=node,
      )

    return ArrayType(elem_type)

  @staticmethod
  def _check_array_reduce(
    checker: Any, node: CallNode, receiver_type: ArrayType
  ) -> Type:
    elem_type = receiver_type.element_type
    args = CollectionArrayMixin._bind_args(
      node.arguments,
      ["initial", "fn", "reverse"],
      checker=checker,
      method_name="reduce",
    )
    initial_arg = args.get("initial")
    fn_arg = args.get("fn")
    reverse_arg = args.get("reverse")

    if not initial_arg or not fn_arg:
      checker.error(
        ".reduce() requires mandatory 'initial' and 'fn' arguments."
      )
      return elem_type

    acc_type = checker.visit(initial_arg.expr)
    checker.check_value_ownership_transfer(
      initial_arg.expr, acc_type, node=node
    )
    fn_type = CollectionArrayMixin._visit_callback_with_frozen_receiver(
      checker,
      _call_receiver(node),
      fn_arg.expr,
      FunctionType([acc_type, elem_type], acc_type),
      ".reduce() callback",
    )

    if not isinstance(fn_type, FunctionType):
      checker.error(f".reduce() callback must be a function, got '{fn_type}'.")
    else:
      if len(fn_type.param_types) != 2:
        checker.error(
          ".reduce() callback must take 2 parameters, got "
          f"{len(fn_type.param_types)}."
        )
      else:
        if not acc_type.is_compatible(fn_type.param_types[0]):
          checker.error(
            "Closure accumulator parameter mismatch in .reduce(). Expected "
            f"'{acc_type}', got '{fn_type.param_types[0]}'."
          )
        if not elem_type.is_compatible(fn_type.param_types[1]):
          checker.error(
            "Closure item parameter mismatch in .reduce(). Expected "
            f"'{elem_type}', got '{fn_type.param_types[1]}'."
          )
      if not fn_type.return_type.is_compatible(acc_type):
        checker.error(
          "Closure return type in .reduce() must match initial value type "
          f"'{acc_type}', got '{fn_type.return_type}'."
        )

    if reverse_arg:
      rev_type = checker.visit(reverse_arg.expr)
      if not rev_type.is_compatible(PrimitiveType("bool")):
        checker.error(
          f"'reverse' parameter in .reduce() must be 'bool', got '{rev_type}'."
        )

    return acc_type

  @staticmethod
  def _check_array_insert_like(
    checker: Any,
    node: CallNode,
    elem_type: Type,
    method: str,
    *,
    with_index: bool,
  ) -> Type:
    """Validates `.push(element)` and `.insert(index, element)` calls."""
    ret_t: Type = (
      PrimitiveType("none")
      if _is_non_copyable_elem(checker, elem_type)
      else elem_type
    )
    if not with_index and len(node.arguments) != 1:
      checker.error(".push() requires exactly 1 argument (element).")
      return ret_t
    param_names = ["index", "element"] if with_index else ["element"]
    args = CollectionArrayMixin._bind_args(
      node.arguments, param_names, checker=checker, method_name=method
    )
    if with_index:
      index_arg = args.get("index")
      elem_arg = args.get("element")
      if not index_arg or not elem_arg:
        checker.error(
          ".insert() requires mandatory 'index' and 'element' arguments."
        )
        return ret_t
      idx_t = checker.visit(index_arg.expr)
      if not idx_t.is_compatible(PrimitiveType("int")):
        checker.error(
          f"Argument 'index' in .insert() must be 'int', got '{idx_t}'."
        )
    else:
      elem_arg = args.get("element")
      if elem_arg is None:
        return ret_t
    arg_expr = elem_arg.expr
    arg_t = checker.visit(arg_expr)
    checker.check_value_ownership_transfer(arg_expr, arg_t, node=node)
    if not arg_t.is_compatible(elem_type):
      checker.error(
        f"Argument type mismatch in .{method}(). Expected '{elem_type}', "
        f"got '{arg_t}'."
      )
    if BorrowChecker.is_reference_type(elem_type):
      CollectionArrayMixin._check_container_self_aliasing(
        checker, _call_receiver(node), arg_expr, "element", method, node
      )
    BorrowChecker.validate_container_mutation(
      checker, _call_receiver(node), [arg_expr], error_node=node
    )
    return ret_t

  @staticmethod
  def _check_array_remove(
    checker: Any, node: CallNode, elem_type: Type
  ) -> Type:
    """Validates `.remove(index)` and bumps container arena generation."""
    if len(node.arguments) != 1:
      checker.error(".remove() requires exactly 1 argument (index).")
      return OptionalType(elem_type)
    args = CollectionArrayMixin._bind_args(
      node.arguments, ["index"], checker=checker, method_name="remove"
    )
    idx_arg = args.get("index")
    if idx_arg is None:
      return OptionalType(elem_type)
    idx_t = checker.visit(idx_arg.expr)
    if not idx_t.is_compatible(PrimitiveType("int")):
      checker.error(
        f"Argument 'index' in .remove() must be 'int', got '{idx_t}'."
      )
    CollectionArrayMixin._bump_arena_container_gen(
      checker, _call_receiver(node), elem_type
    )
    return OptionalType(elem_type)

  @staticmethod
  def _check_array_swap(checker: Any, node: CallNode) -> Type:
    """Validates `.swap(i, j)` integer index arguments."""
    args = CollectionArrayMixin._bind_args(
      node.arguments, ["i", "j"], checker=checker, method_name="swap"
    )
    i_arg = args.get("i")
    j_arg = args.get("j")
    if not i_arg or not j_arg:
      checker.error(".swap() requires mandatory 'i' and 'j' arguments.")
      return PrimitiveType("none")
    i_t = checker.visit(i_arg.expr)
    if not i_t.is_compatible(PrimitiveType("int")):
      checker.error(f"Argument 'i' in .swap() must be 'int', got '{i_t}'.")
    j_t = checker.visit(j_arg.expr)
    if not j_t.is_compatible(PrimitiveType("int")):
      checker.error(f"Argument 'j' in .swap() must be 'int', got '{j_t}'.")
    return PrimitiveType("none")

  @staticmethod
  def _check_array_mutating(
    checker: Any, node: CallNode, receiver_type: ArrayType, method: str
  ) -> Type:
    elem_type = receiver_type.element_type
    # swap preserves array length, so it is permitted on fixed-size arrays.
    if receiver_type.is_fixed_size and method != "swap":
      checker.error(
        f"Cannot invoke mutating method '{method}' on fixed-size array "
        f"'{receiver_type}'."
      )
    CollectionArrayMixin._check_mutating_receiver(
      checker,
      _call_receiver(node),
      method,
      "mutating method",
      include_iteration_hint=True,
    )

    if method == "push":
      return CollectionArrayMixin._check_array_insert_like(
        checker, node, elem_type, "push", with_index=False
      )
    if method == "insert":
      return CollectionArrayMixin._check_array_insert_like(
        checker, node, elem_type, "insert", with_index=True
      )
    if method == "pop":
      if node.arguments:
        checker.error(".pop() takes no arguments.")
      CollectionArrayMixin._bump_arena_container_gen(
        checker, _call_receiver(node), elem_type
      )
      return OptionalType(elem_type)
    if method == "remove":
      return CollectionArrayMixin._check_array_remove(checker, node, elem_type)
    if method == "clear":
      if node.arguments:
        checker.error(".clear() takes no arguments.")
      CollectionArrayMixin._handle_container_clear(
        checker, _call_receiver(node), elem_type
      )
      return PrimitiveType("none")
    return CollectionArrayMixin._check_array_swap(checker, node)

  @staticmethod
  def _check_array_reverse(
    checker: Any, node: CallNode, receiver_type: ArrayType
  ) -> Type:
    elem_type = receiver_type.element_type
    args = CollectionArrayMixin._bind_args(
      node.arguments, ["in_place"], checker=checker, method_name="reverse"
    )
    in_place_arg = args.get("in_place")

    is_in_place = CollectionArrayMixin._check_in_place_arg(
      checker, in_place_arg, "reverse"
    )
    if is_in_place:
      CollectionArrayMixin._check_mutating_receiver(
        checker, _call_receiver(node), ".reverse()", "in-place transformation"
      )
    elif elem_type.is_move_only_type(checker.symbol_table):
      checker.error(
        f"Cannot call non-in-place '.reverse()' on array of move-only type "
        f"'{elem_type}'; use '.reverse(in_place = true)' instead.",
        node=node,
      )
    return ArrayType(
      elem_type,
      size=receiver_type.size,
      is_fixed_size=receiver_type.is_fixed_size,
    )

  @staticmethod
  def _check_array_sort(
    checker: Any, node: CallNode, receiver_type: ArrayType
  ) -> Type:
    elem_type = receiver_type.element_type
    args = CollectionArrayMixin._bind_args(
      node.arguments,
      ["by", "reverse", "in_place"],
      checker=checker,
      method_name="sort",
    )
    by_arg = args.get("by")
    reverse_arg = args.get("reverse")
    in_place_arg = args.get("in_place")

    if by_arg:
      by_type = CollectionArrayMixin._visit_callback_with_frozen_receiver(
        checker,
        _call_receiver(node),
        by_arg.expr,
        FunctionType([elem_type, elem_type], PrimitiveType("int")),
        ".sort() callback",
      )
      if not isinstance(by_type, FunctionType):
        checker.error(
          f".sort() comparator must be a function, got '{by_type}'."
        )
      else:
        if len(by_type.param_types) != 2:
          checker.error(
            ".sort() comparator must take 2 parameters, got "
            f"{len(by_type.param_types)}."
          )
        else:
          if not elem_type.is_compatible(by_type.param_types[0]):
            checker.error(
              "Comparator parameter 1 mismatch in .sort(). Expected "
              f"'{elem_type}', got '{by_type.param_types[0]}'."
            )
          if not elem_type.is_compatible(by_type.param_types[1]):
            checker.error(
              "Comparator parameter 2 mismatch in .sort(). Expected "
              f"'{elem_type}', got '{by_type.param_types[1]}'."
            )
        if not by_type.return_type.is_compatible(PrimitiveType("int")):
          checker.error(
            "Comparator closure in .sort() must return 'int', got "
            f"'{by_type.return_type}'."
          )
    if reverse_arg:
      rev_t = checker.visit(reverse_arg.expr)
      if not rev_t.is_compatible(PrimitiveType("bool")):
        checker.error(
          f"'reverse' parameter in .sort() must be 'bool', got '{rev_t}'."
        )

    is_in_place = CollectionArrayMixin._check_in_place_arg(
      checker, in_place_arg, "sort"
    )
    if is_in_place:
      CollectionArrayMixin._check_mutating_receiver(
        checker, _call_receiver(node), ".sort()", "in-place transformation"
      )
    elif elem_type.is_move_only_type(checker.symbol_table):
      checker.error(
        f"Cannot call non-in-place '.sort()' on array of move-only type "
        f"'{elem_type}'; use '.sort(in_place = true)' instead.",
        node=node,
      )
    return ArrayType(
      elem_type,
      size=receiver_type.size,
      is_fixed_size=receiver_type.is_fixed_size,
    )

  @staticmethod
  def _check_array_first_last(
    checker: Any, node: CallNode, elem_type: Type, method: str
  ) -> Type:
    """Validates `.first()` / `.last()` (rejected on move-only elements)."""
    if node.arguments:
      checker.error(f".{method}() takes no arguments.")
    if elem_type.is_move_only_type(checker.symbol_table):
      checker.error(
        f"Cannot call '.{method}()' on array of move-only type "
        f"'{elem_type}'; use direct indexing or '.pop()' to transfer "
        "ownership.",
        node=node,
      )
    return OptionalType(elem_type)

  @staticmethod
  def _check_array_contains(
    checker: Any, node: CallNode, elem_type: Type
  ) -> Type:
    """Validates `.contains(element)` and returns `bool`."""
    if len(node.arguments) != 1:
      checker.error(".contains() requires exactly 1 argument (element).")
      return PrimitiveType("bool")
    args = CollectionArrayMixin._bind_args(
      node.arguments, ["element"], checker=checker, method_name="contains"
    )
    elem_arg = args.get("element")
    if elem_arg is None:
      return PrimitiveType("bool")
    arg_t = checker.visit(elem_arg.expr)
    if not arg_t.is_compatible(elem_type):
      checker.error(
        "Argument type mismatch in .contains(). "
        f"Expected '{elem_type}', got '{arg_t}'."
      )
    return PrimitiveType("bool")

  @staticmethod
  def _check_array_slice(checker: Any, node: CallNode, elem_type: Type) -> Type:
    """Validates `.slice(start, end?)` (rejected on move-only elements)."""
    if elem_type.is_move_only_type(checker.symbol_table):
      checker.error(
        f"Cannot call '.slice()' on array of move-only type '{elem_type}'.",
        node=node,
      )
    args = CollectionArrayMixin._bind_args(
      node.arguments, ["start", "end"], checker=checker, method_name="slice"
    )
    start_arg = args.get("start")
    end_arg = args.get("end")
    if not start_arg:
      checker.error(".slice() requires mandatory 'start' argument.")
      return ArrayType(elem_type)
    start_t = checker.visit(start_arg.expr)
    if not start_t.is_compatible(PrimitiveType("int")):
      checker.error(
        f"Argument 'start' in .slice() must be 'int', got '{start_t}'."
      )
    if end_arg is not None:
      end_t = checker.visit(end_arg.expr)
      if not end_t.is_compatible(OptionalType(PrimitiveType("int"))):
        checker.error(
          f"Argument 'end' in .slice() must be 'int?', got '{end_t}'."
        )
    return ArrayType(elem_type)

  @staticmethod
  def _check_array_join(checker: Any, node: CallNode) -> Type:
    """Validates `.join(sep?)` and returns `String`."""
    if len(node.arguments) > 1:
      checker.error(".join() takes at most 1 argument (sep).")
    elif len(node.arguments) == 1:
      args = CollectionArrayMixin._bind_args(
        node.arguments, ["sep"], checker=checker, method_name="join"
      )
      sep_arg = args.get("sep")
      if sep_arg is not None:
        sep_t = checker.visit(sep_arg.expr)
        if not sep_t.is_compatible(OptionalType(StringType())):
          checker.error(
            "Delimiter 'sep' in .join() must be 'String' or 'String?', "
            f"got '{sep_t}'."
          )
    return StringType()

  @staticmethod
  def check_array_method_call(checker: Any, node: CallNode) -> Type | None:
    """Validates a call to a builtin Array method and returns its return Type.
    """
    m_res = checker.context.get_member(node.callee)
    if m_res is None:
      return None
    method = m_res.array_method
    receiver_type = m_res.array_receiver_type
    elem_type = receiver_type.element_type

    match method:
      case "size":
        if node.arguments:
          checker.error(".size() takes no arguments.")
        return PrimitiveType("int")
      case "empty":
        if node.arguments:
          checker.error(".empty() takes no arguments.")
        return PrimitiveType("bool")
      case "first" | "last":
        return CollectionArrayMixin._check_array_first_last(
          checker, node, elem_type, method
        )
      case "map":
        return CollectionArrayMixin._check_array_map(
          checker, node, receiver_type
        )
      case "filter":
        return CollectionArrayMixin._check_array_filter(
          checker, node, receiver_type
        )
      case "reduce":
        return CollectionArrayMixin._check_array_reduce(
          checker, node, receiver_type
        )
      case "push" | "pop" | "insert" | "remove" | "clear" | "swap":
        return CollectionArrayMixin._check_array_mutating(
          checker, node, receiver_type, method
        )
      case "contains":
        return CollectionArrayMixin._check_array_contains(
          checker, node, elem_type
        )
      case "reverse":
        return CollectionArrayMixin._check_array_reverse(
          checker, node, receiver_type
        )
      case "slice":
        return CollectionArrayMixin._check_array_slice(checker, node, elem_type)
      case "sort":
        return CollectionArrayMixin._check_array_sort(
          checker, node, receiver_type
        )
      case "join":
        return CollectionArrayMixin._check_array_join(checker, node)
      case _:
        return None

  @staticmethod
  def _bump_arena_container_gen(
    checker: Any, recv_expr: ASTNode, elem_type: Type
  ) -> None:
    """Bumps container owner `arena_generation` when removing elements that
    own an `Arena`, invalidating handles allocated through the container.
    """
    if not ArenaChecker.type_owns_arena(elem_type, checker.symbol_table):
      return
    root = ArenaChecker.get_root_identifier(recv_expr)
    if root is None:
      return
    sym = checker.symbol_table.lookup(root.name)
    if isinstance(sym, VariableSymbol):
      owner = ArenaChecker._follow_arena_owner(sym)
      owner.arena_generation += 1

  @staticmethod
  def _handle_container_clear(
    checker: Any, recv_expr: ASTNode, elem_type: Type
  ) -> None:
    """Clears arena deps on direct-identifier `.clear()` and bumps
    `arena_generation` if the container holds Arenas.
    """
    CollectionArrayMixin._bump_arena_container_gen(
      checker, recv_expr, elem_type
    )
    if isinstance(recv_expr, IdentifierNode):
      sym = checker.symbol_table.lookup(recv_expr.name)
      if isinstance(sym, VariableSymbol) and sym.borrow_source_symbol is None:
        ArenaChecker._merge_symbol_deps(sym, [], replace=True)
        sym.has_param_arena_ref = False
