"""Collection and builtin method type-checking helper for Sapphire.

Decouples Array and Map method resolution and call-site argument validation from
the core TypeChecker.
"""

from __future__ import annotations

from typing import Any

from sapphire.common.diagnostics import format_builtin_member_hint
from sapphire.parser.ast import (
  ASTNode,
  BinaryOpNode,
  CallNode,
  MemberAccessNode,
  TernaryExprNode,
)
from sapphire.semantics.borrow_checker import BorrowChecker
from sapphire.semantics.collection_array_checker import CollectionArrayMixin
from sapphire.semantics.semantic_context import TypeCheckerProtocol
from sapphire.semantics.symbol_table import (
  ARRAY_METHODS,
  MAP_METHODS,
  ArrayType,
  FunctionType,
  InferredType,
  MapType,
  OptionalType,
  PrimitiveType,
  StringType,
  Type,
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


class CollectionChecker(CollectionArrayMixin):
  """Helper class for resolving and validating Array and Map method calls."""

  @staticmethod
  def is_borrowed_move_only_binding(
    checker: Any, target_sym: Any, expr_node: ASTNode
  ) -> bool:
    """Returns True if *target_sym* is a scoped borrow from `.get()` or
    `Map.get_or_insert()`.
    """
    from sapphire.parser.ast import HeaderBindingNode

    if (
      isinstance(target_sym.ast_decl, HeaderBindingNode)
      and target_sym.ast_decl.is_unwrap
      and target_sym.ast_decl.expr is expr_node
    ):
      return True
    return bool(
      target_sym.is_borrowed_local
      and CollectionChecker.is_map_get_or_insert(checker, expr_node)
    )

  @staticmethod
  def is_map_get_or_insert(checker: Any, expr: ASTNode | None) -> bool:
    """Returns True if *expr* is a non-optional `Map.get_or_insert(...)`."""
    if checker is None or not (
      isinstance(expr, CallNode)
      and isinstance(expr.callee, MemberAccessNode)
      and not expr.callee.is_optional
    ):
      return False
    m_res = checker.context.get_member(expr.callee)
    return bool(
      m_res is not None
      and m_res.is_map_method
      and m_res.map_method == "get_or_insert"
    )

  @staticmethod
  def is_borrowed_collection_view(checker: Any, expr: ASTNode) -> bool:
    """Returns True if *expr* is a collection view call (`Array.get`/`.first`/
    `.last` or `Map.get`/`.get_or_insert`) that borrows rather than owning.
    """
    if not (
      isinstance(expr, CallNode) and isinstance(expr.callee, MemberAccessNode)
    ):
      return False
    m_res = checker.context.get_member(expr.callee)
    if m_res is None:
      return False
    if m_res.is_array_method and m_res.array_method in ("get", "first", "last"):
      return True
    return bool(
      m_res.is_map_method and m_res.map_method in ("get", "get_or_insert")
    )

  @staticmethod
  def is_move_only_borrowed_get(
    checker: Any, expr: ASTNode | None
  ) -> Type | None:
    """Returns the move-only element/value Type if *expr* evaluates to a
    borrowed `Array.get()`/`.first()`/`.last()`, `Map.get()`, or
    `Map.get_or_insert()` view.
    """
    if checker is None or expr is None:
      return None
    if isinstance(expr, TernaryExprNode):
      return CollectionChecker.is_move_only_borrowed_get(
        checker, expr.true_expr
      ) or CollectionChecker.is_move_only_borrowed_get(checker, expr.false_expr)
    if isinstance(expr, BinaryOpNode) and expr.op == "??":
      return CollectionChecker.is_move_only_borrowed_get(
        checker, expr.left
      ) or CollectionChecker.is_move_only_borrowed_get(checker, expr.right)
    if isinstance(expr, CallNode) and isinstance(expr.callee, MemberAccessNode):
      m_res = checker.context.get_member(expr.callee)
      if m_res is None:
        return None
      if (
        m_res.is_array_method
        and m_res.array_method in ("get", "first", "last")
        and isinstance(m_res.array_receiver_type, ArrayType)
      ):
        elem_t = m_res.array_receiver_type.element_type
        if elem_t.is_move_only_type(checker.symbol_table):
          return elem_t
      if (
        m_res.is_map_method
        and m_res.map_method in ("get", "get_or_insert")
        and isinstance(m_res.map_receiver_type, MapType)
      ):
        val_t = m_res.map_receiver_type.value_type
        if val_t.is_move_only_type(checker.symbol_table):
          return val_t
    return None

  @staticmethod
  def resolve_array_member(
    checker: TypeCheckerProtocol,
    node: MemberAccessNode,
    receiver_type: ArrayType,
  ) -> Type:
    """Resolves member access on an ArrayType receiver."""
    if node.member in ARRAY_METHODS:
      # Record resolved metadata in SemanticContext for downstream codegen.
      res = checker.context.get_or_create_member(node)
      res.is_array_method = True
      res.array_method = node.member
      res.array_receiver_type = receiver_type
      elem_t = receiver_type.element_type
      if node.member == "size":
        return FunctionType(
          [receiver_type],
          PrimitiveType("int"),
          param_names=["self"],
          has_self=True,
        )
      elif node.member == "empty":
        return FunctionType(
          [receiver_type],
          PrimitiveType("bool"),
          param_names=["self"],
          has_self=True,
        )
      elif node.member == "get":
        return FunctionType(
          [receiver_type, PrimitiveType("int")],
          OptionalType(elem_t),
          param_names=["self", "index"],
          has_self=True,
        )
      elif node.member in ("first", "last"):
        return FunctionType(
          [receiver_type],
          OptionalType(elem_t),
          param_names=["self"],
          has_self=True,
        )
      elif node.member == "map":
        return FunctionType(
          [
            receiver_type,
            FunctionType([elem_t], InferredType()),
            PrimitiveType("bool"),
          ],
          ArrayType(InferredType(), size=receiver_type.size),
          param_names=["self", "fn", "in_place"],
          has_self=True,
          num_defaults=1,
        )
      elif node.member == "filter":
        return FunctionType(
          [
            receiver_type,
            FunctionType([elem_t], PrimitiveType("bool")),
            PrimitiveType("bool"),
          ],
          ArrayType(elem_t),
          param_names=["self", "fn", "in_place"],
          has_self=True,
          num_defaults=1,
        )
      elif node.member == "reduce":
        return FunctionType(
          [
            receiver_type,
            InferredType(),
            FunctionType([InferredType(), elem_t], InferredType()),
            PrimitiveType("bool"),
          ],
          InferredType(),
          param_names=["self", "initial", "fn", "reverse"],
          has_self=True,
          num_defaults=1,
        )
      elif node.member == "contains":
        return FunctionType(
          [receiver_type, elem_t],
          PrimitiveType("bool"),
          param_names=["self", "element"],
          has_self=True,
        )
      elif node.member == "reverse":
        return FunctionType(
          [receiver_type, PrimitiveType("bool")],
          ArrayType(elem_t, size=receiver_type.size),
          param_names=["self", "in_place"],
          has_self=True,
          num_defaults=1,
        )
      elif node.member == "slice":
        return FunctionType(
          [
            receiver_type,
            PrimitiveType("int"),
            OptionalType(PrimitiveType("int")),
          ],
          ArrayType(elem_t),
          param_names=["self", "start", "end"],
          has_self=True,
          num_defaults=1,
        )
      elif node.member == "sort":
        return FunctionType(
          [
            receiver_type,
            OptionalType(FunctionType([elem_t, elem_t], PrimitiveType("int"))),
            PrimitiveType("bool"),
            PrimitiveType("bool"),
          ],
          ArrayType(elem_t, size=receiver_type.size),
          param_names=["self", "by", "reverse", "in_place"],
          has_self=True,
          num_defaults=3,
        )
      elif node.member == "join":
        return FunctionType(
          [receiver_type, OptionalType(StringType())],
          StringType(),
          param_names=["self", "sep"],
          has_self=True,
          num_defaults=1,
        )
      elif node.member == "push":
        ret_t: Type = (
          PrimitiveType("none")
          if _is_non_copyable_elem(checker, elem_t)
          else elem_t
        )
        return FunctionType(
          [receiver_type, elem_t],
          ret_t,
          param_names=["self", "element"],
          has_self=True,
        )
      elif node.member == "pop":
        return FunctionType(
          [receiver_type],
          OptionalType(elem_t),
          param_names=["self"],
          has_self=True,
        )
      elif node.member == "insert":
        ret_t = (
          PrimitiveType("none")
          if _is_non_copyable_elem(checker, elem_t)
          else elem_t
        )
        return FunctionType(
          [receiver_type, PrimitiveType("int"), elem_t],
          ret_t,
          param_names=["self", "index", "element"],
          has_self=True,
        )
      elif node.member == "remove":
        return FunctionType(
          [receiver_type, PrimitiveType("int")],
          OptionalType(elem_t),
          param_names=["self", "index"],
          has_self=True,
        )
      elif node.member == "clear":
        return FunctionType(
          [receiver_type],
          PrimitiveType("none"),
          param_names=["self"],
          has_self=True,
        )
      elif node.member == "swap":
        return FunctionType(
          [receiver_type, PrimitiveType("int"), PrimitiveType("int")],
          PrimitiveType("none"),
          param_names=["self", "i", "j"],
          has_self=True,
        )
    return CollectionChecker._err_method(checker, "Array", node, ARRAY_METHODS)

  @staticmethod
  def _err_method(
    checker: Any, kind: str, node: MemberAccessNode, methods: Any
  ) -> Type:
    """Reports an unknown Array/Map builtin method with a recovery hint."""
    checker.error(
      f"{kind} has no method '{node.member}'.",
      node=node,
      hint=format_builtin_member_hint(kind, node.member, methods),
    )
    return PrimitiveType("none")

  @staticmethod
  def resolve_map_member(
    checker: Any, node: MemberAccessNode, receiver_type: MapType
  ) -> Type:
    """Resolves member access on a MapType receiver."""
    if node.member in MAP_METHODS:
      # Record resolved metadata in SemanticContext for downstream codegen.
      res = checker.context.get_or_create_member(node)
      res.is_map_method = True
      res.map_method = node.member
      res.map_receiver_type = receiver_type
      k_type = receiver_type.key_type
      v_type = receiver_type.value_type
      if node.member == "size":
        return FunctionType(
          [receiver_type],
          PrimitiveType("int"),
          param_names=["self"],
          has_self=True,
        )
      elif node.member == "empty":
        return FunctionType(
          [receiver_type],
          PrimitiveType("bool"),
          param_names=["self"],
          has_self=True,
        )
      elif node.member == "contains":
        return FunctionType(
          [receiver_type, k_type],
          PrimitiveType("bool"),
          param_names=["self", "key"],
          has_self=True,
        )
      elif node.member == "get":
        return FunctionType(
          [receiver_type, k_type],
          OptionalType(v_type),
          param_names=["self", "key"],
          has_self=True,
        )
      elif node.member == "keys":
        return FunctionType(
          [receiver_type],
          ArrayType(k_type),
          param_names=["self"],
          has_self=True,
        )
      elif node.member == "values":
        return FunctionType(
          [receiver_type],
          ArrayType(v_type),
          param_names=["self"],
          has_self=True,
        )
      elif node.member == "insert":
        ret_t: Type = (
          PrimitiveType("none")
          if _is_non_copyable_elem(checker, v_type)
          else v_type
        )
        return FunctionType(
          [receiver_type, k_type, v_type],
          ret_t,
          param_names=["self", "key", "value"],
          has_self=True,
        )
      elif node.member == "get_or_insert":
        return FunctionType(
          [receiver_type, k_type, v_type],
          v_type,
          param_names=["self", "key", "default"],
          has_self=True,
        )
      elif node.member == "remove":
        return FunctionType(
          [receiver_type, k_type],
          OptionalType(v_type),
          param_names=["self", "key"],
          has_self=True,
        )
      elif node.member == "clear":
        return FunctionType(
          [receiver_type],
          PrimitiveType("none"),
          param_names=["self"],
          has_self=True,
        )
    return CollectionChecker._err_method(checker, "Map", node, MAP_METHODS)

  @staticmethod
  def _check_map_insert(
    checker: Any,
    node: CallNode,
    receiver_type: MapType,
    method_name: str = "insert",
    value_param: str = "value",
  ) -> Type:
    k_type = receiver_type.key_type
    v_type = receiver_type.value_type
    is_non_copy = _is_non_copyable_elem(checker, v_type)
    ret_t: Type = (
      PrimitiveType("none")
      if method_name != "get_or_insert" and is_non_copy
      else v_type
    )
    args = CollectionChecker._bind_args(
      node.arguments,
      ["key", value_param],
      checker=checker,
      method_name=method_name,
    )
    key_arg = args.get("key")
    val_arg = args.get(value_param)

    if not key_arg or not val_arg:
      checker.error(
        f".{method_name}() requires mandatory 'key' and "
        f"'{value_param}' arguments."
      )
      return ret_t

    old_expected = checker.expected_type
    try:
      checker.expected_type = k_type
      k_arg_type = checker.visit(key_arg.expr)
      checker.expected_type = v_type
      v_arg_type = checker.visit(val_arg.expr)
    finally:
      checker.expected_type = old_expected

    checker.check_value_ownership_transfer(key_arg.expr, k_arg_type, node=node)
    if not k_arg_type.is_compatible(k_type):
      checker.error(
        f"Argument 'key' in .{method_name}() must be '{k_type}', "
        f"got '{k_arg_type}'."
      )

    checker.check_value_ownership_transfer(val_arg.expr, v_arg_type, node=node)
    if not v_arg_type.is_compatible(v_type):
      checker.error(
        f"Argument '{value_param}' in .{method_name}() must be '{v_type}', "
        f"got '{v_arg_type}'."
      )

    if BorrowChecker.is_reference_type(k_type):
      CollectionChecker._check_container_self_aliasing(
        checker, _call_receiver(node), key_arg.expr, "key", method_name, node
      )
    if BorrowChecker.is_reference_type(v_type):
      CollectionChecker._check_container_self_aliasing(
        checker,
        _call_receiver(node),
        val_arg.expr,
        value_param,
        method_name,
        node,
      )
    BorrowChecker.validate_container_mutation(
      checker,
      _call_receiver(node),
      [key_arg.expr, val_arg.expr],
      error_node=node,
    )
    if method_name == "insert":
      CollectionChecker._bump_arena_container_gen(
        checker, _call_receiver(node), v_type
      )
    return ret_t

  @staticmethod
  def check_map_method_call(checker: Any, node: CallNode) -> Type | None:  # noqa: C901
    """Validates a call to a builtin Map method and returns its return Type."""
    m_res = checker.context.get_member(node.callee)
    if m_res is None:
      return None
    method = m_res.map_method
    receiver_type = m_res.map_receiver_type
    k_type = receiver_type.key_type
    v_type = receiver_type.value_type

    if method in ("insert", "get_or_insert", "remove", "clear"):
      CollectionChecker._check_mutating_receiver(
        checker, _call_receiver(node), method, "mutating method"
      )

    if method == "size":
      if node.arguments:
        checker.error(".size() takes no arguments.")
      return PrimitiveType("int")
    if method == "empty":
      if node.arguments:
        checker.error(".empty() takes no arguments.")
      return PrimitiveType("bool")
    if method == "contains":
      if len(node.arguments) != 1:
        checker.error(".contains() requires exactly 1 argument (key).")
        return PrimitiveType("bool")
      args = CollectionChecker._bind_args(
        node.arguments, ["key"], checker=checker, method_name="contains"
      )
      key_arg = args.get("key")
      if key_arg is None:
        return PrimitiveType("bool")
      key_arg_type = checker.visit(key_arg.expr)
      if not key_arg_type.is_compatible(k_type):
        checker.error(
          f"Argument type mismatch in .contains(). Expected '{k_type}', got "
          f"'{key_arg_type}'."
        )
      return PrimitiveType("bool")
    if method == "keys":
      if node.arguments:
        checker.error(".keys() takes no arguments.")
      if k_type.is_move_only_type(checker.symbol_table):
        checker.error(
          f"Cannot call '.keys()' on map with move-only key type '{k_type}'.",
          node=node,
        )
      return ArrayType(k_type)
    if method == "values":
      if node.arguments:
        checker.error(".values() takes no arguments.")
      if v_type.is_move_only_type(checker.symbol_table):
        checker.error(
          f"Cannot call '.values()' on map with move-only value type "
          f"'{v_type}'.",
          node=node,
        )
      return ArrayType(v_type)
    if method == "insert":
      return CollectionChecker._check_map_insert(checker, node, receiver_type)
    if method == "get_or_insert":
      return CollectionChecker._check_map_insert(
        checker,
        node,
        receiver_type,
        method_name="get_or_insert",
        value_param="default",
      )
    if method == "remove":
      if len(node.arguments) != 1:
        checker.error(".remove() requires exactly 1 argument (key).")
        return OptionalType(v_type)
      args = CollectionChecker._bind_args(
        node.arguments, ["key"], checker=checker, method_name="remove"
      )
      key_arg = args.get("key")
      if key_arg is None:
        return OptionalType(v_type)
      k_arg_type = checker.visit(key_arg.expr)
      if not k_arg_type.is_compatible(k_type):
        checker.error(
          f"Argument 'key' in .remove() must be '{k_type}', got '{k_arg_type}'."
        )
      CollectionChecker._bump_arena_container_gen(
        checker, _call_receiver(node), v_type
      )
      return OptionalType(v_type)
    if method == "clear":
      if node.arguments:
        checker.error(".clear() takes no arguments.")
      CollectionChecker._handle_container_clear(
        checker, _call_receiver(node), v_type
      )
      return PrimitiveType("none")

    return None
