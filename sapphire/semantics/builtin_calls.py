"""Special-cased builtin and constructor call validation.

Handles `String.from()`, `Enum.from()`, collection method calls,
`Ref()`/`SharedRef()`/`WeakRef()` heap-box constructors, and struct
constructor calls outside the general `CallVisitorMixin` path.
"""

from __future__ import annotations

from typing import Any

from sapphire.parser.ast import (
  CallNode,
  IdentifierNode,
  MemberAccessNode,
)
from sapphire.semantics.arena_checker import ArenaChecker
from sapphire.semantics.borrow_checker import BorrowChecker
from sapphire.semantics.collection_checker import CollectionChecker
from sapphire.semantics.symbol_table import (
  EnumType,
  ErrorType,
  FunctionType,
  ModuleSymbol,
  NoneType,
  OptionalType,
  PrimitiveType,
  RefType,
  SharedRefType,
  StringType,
  StructSymbol,
  StructType,
  Type,
  WeakRefType,
  is_void_type,
)


def _check_string_from_call(checker: Any, node: CallNode) -> Type:
  if len(node.arguments) != 1:
    checker.error("String.from() requires exactly 1 argument.")
    return StringType()
  arg_node = node.arguments[0]
  if arg_node.name is not None:
    checker.error(
      f"Unknown named argument '{arg_node.name}' in String.from().",
      node=node,
    )
  arg_expr = arg_node.expr
  arg_t = checker.visit(arg_expr)
  if checker._is_type_expression(arg_expr):
    checker.error(
      f"Cannot pass type '{arg_t}' as a runtime value to String.from().",
      node=arg_expr,
    )
    return StringType()
  is_valid = (
    isinstance(arg_t, StringType)
    or (
      isinstance(arg_t, PrimitiveType)
      and arg_t.name in ("int", "float", "bool")
    )
    or isinstance(arg_t, EnumType)
  )
  if not is_valid:
    checker.error(
      f"Cannot convert type '{arg_t}' to String using String.from()."
    )
  return StringType()


def _check_enum_from_call(
  checker: Any, node: CallNode, enum_type: Type | None
) -> Type:
  enum_t = enum_type or PrimitiveType("none")
  enum_name = enum_t.name if isinstance(enum_t, EnumType) else "Enum"
  if len(node.arguments) != 1:
    checker.error(f"{enum_name}.from() requires exactly 1 argument.")
    return OptionalType(enum_t)
  arg_node = node.arguments[0]
  if arg_node.name is not None:
    checker.error(
      f"Unknown named argument '{arg_node.name}' in {enum_name}.from().",
      node=node,
    )
  arg_expr = arg_node.expr
  arg_t = checker.visit(arg_expr)
  if checker._is_type_expression(arg_expr):
    checker.error(
      f"Cannot pass type '{arg_t}' as a runtime value to {enum_name}.from().",
      node=arg_expr,
    )
    return OptionalType(enum_t)
  is_valid = isinstance(arg_t, StringType) or (
    isinstance(arg_t, PrimitiveType) and arg_t.name == "int"
  )
  if not is_valid:
    checker.error(
      f"Cannot convert type '{arg_t}' to Enum '{enum_name}' using .from(). "
      "Requires int or String."
    )
  return OptionalType(enum_t)


def _validate_extract_chain(
  checker: Any,
  node: CallNode,
  chain_expr: Any,
  lval_path: tuple[str, list[str]] | None,
  is_index: bool,
) -> None:
  """Validates encapsulation, field/root mutability on a field/index chain."""
  from sapphire.semantics.borrow_checker import BorrowChecker
  from sapphire.semantics.symbol_table import VariableSymbol

  encap = checker._find_encapsulated_field_in_chain(chain_expr)
  if encap is not None:
    checker._emit_encapsulation_error(encap[0], encap[1], node)
  immut = BorrowChecker.find_immutable_target_in_chain(checker, chain_expr)
  if immut is not None:
    prep = "through" if is_index else "on"
    checker.error(
      f"Cannot call '.extract()' {prep} immutable field '{immut[0]}' of "
      f"'{immut[1]}'.",
      node=node,
      code="E_IMMUTABLE_ASSIGN",
    )
    return
  if lval_path is None:
    noun = "collection" if is_index else "expression"
    checker.error(
      f"Cannot call '.extract()' on a temporary {noun}; bind it to a 'var' "
      "variable first.",
      node=node,
      code="E_IMMUTABLE_ASSIGN",
    )
    return
  root_sym = checker.symbol_table.lookup(lval_path[0])
  if isinstance(root_sym, VariableSymbol) and not root_sym.is_mutable:
    prep = "on element of" if is_index else "through"
    checker.error(
      f"Cannot call '.extract()' {prep} immutable variable "
      f"'{lval_path[0]}'; declare it with 'var'.",
      node=node,
      code="E_IMMUTABLE_ASSIGN",
    )


def _validate_extract_receiver(checker: Any, node: CallNode, recv: Any) -> None:
  """Validates that *recv* is a mutable, unfrozen, non-SharedRef lvalue."""
  from sapphire.parser.ast import IndexExprNode
  from sapphire.semantics.symbol_table import VariableSymbol

  if not isinstance(recv, (IdentifierNode, MemberAccessNode, IndexExprNode)):
    checker.error(
      "'.extract()' requires a mutable variable, field, or collection element "
      "receiver.",
      node=node,
      code="E_IMMUTABLE_ASSIGN",
    )
    return
  # `.extract()` mutates the source slot in place (writing `none` without
  # running `__del__`), so any active NLL borrow freezing the path must reject.
  lval_path = BorrowChecker.get_lvalue_path(checker.symbol_table, recv)
  if lval_path:
    root_name, field_path = lval_path
    frozen = checker.get_frozen_lvalue(root_name, field_path)
    if frozen is not None:
      checker.error(
        f"Cannot call '.extract()' on '{root_name}' while it is frozen "
        f"({frozen.reason}).",
        node=node,
        code="E_FROZEN_LVALUE",
        hint=checker.format_frozen_lvalue_hint(frozen),
        related=checker.build_frozen_lvalue_related(frozen),
        data=checker.build_frozen_lvalue_data(frozen),
      )
      return
  if checker.has_shared_ref_base(recv):
    checker.error(
      "Cannot call '.extract()' through deeply immutable 'SharedRef'.",
      node=node,
      code="E_IMMUTABLE_ASSIGN",
    )
    return
  if isinstance(recv, IdentifierNode):
    sym = checker.symbol_table.lookup(recv.name)
    if isinstance(sym, VariableSymbol):
      if sym.is_borrowed_local:
        checker.error(
          f"Cannot call '.extract()' on borrowed local variable '{recv.name}'; "
          "extract from the owning variable or field directly.",
          node=node,
          code="E_IMMUTABLE_ASSIGN",
        )
      elif not sym.is_mutable:
        from sapphire.common.diagnostics import ImmutableVarFix

        checker.error(
          f"Cannot call '.extract()' on immutable variable '{recv.name}'; "
          "declare it with 'var'.",
          node=node,
          code="E_IMMUTABLE_ASSIGN",
          data=ImmutableVarFix(var_name=recv.name),
        )
    return
  if isinstance(recv, MemberAccessNode):
    if recv.is_optional or checker._has_optional_chaining(recv.receiver):
      checker.error(
        "Cannot call '.extract()' through optional chaining '?.'; unwrap with "
        "'if var' or 'guard var' first.",
        node=node,
        code="E_IMMUTABLE_ASSIGN",
      )
      return
    _validate_extract_chain(checker, node, recv, lval_path, is_index=False)
    return
  _validate_extract_chain(checker, node, recv.array, lval_path, is_index=True)


def _check_optional_extract_call(checker: Any, node: CallNode) -> Type:
  """Validates `opt.extract()` calls and returns the owned `T?` type."""
  assert isinstance(node.callee, MemberAccessNode)
  recv = node.callee.receiver
  recv_t = checker.node_types.get(recv)
  if not isinstance(recv_t, OptionalType):
    recv_t = OptionalType(ErrorType())
  if len(node.arguments) != 0:
    checker.error(
      f"'.extract()' expects 0 arguments, got {len(node.arguments)}.",
      node=node,
    )
  _validate_extract_receiver(checker, node, recv)
  # Preserve stack-borrow provenance (e.g. Coroutine<T>? inside an optional)
  # so extracting cannot launder a stack-borrowing coroutine out of scope.
  stack_borrows = BorrowChecker.collect_stack_borrow_symbols(
    checker.symbol_table, recv, checker
  )
  if stack_borrows:
    checker.context.stack_borrow_symbols[node] = stack_borrows
  return recv_t


def _check_collection_encapsulation(
  checker: Any, node: CallNode, member_res: Any
) -> None:
  if isinstance(
    node.callee, MemberAccessNode
  ) and checker._is_mutating_collection_call(node, member_res):
    encap = checker._find_encapsulated_field_in_chain(node.callee.receiver)
    if encap is not None:
      checker._emit_encapsulation_error(encap[0], encap[1], node)


def try_check_builtin_call(checker: Any, node: CallNode) -> Type | None:
  """Handles special-cased builtin calls (String.from, Enum.from, Ref, etc.)."""
  member_res = (
    checker.context.get_member(node.callee)
    if isinstance(node.callee, MemberAccessNode)
    else None
  )
  if member_res is not None and member_res.is_optional_extract:
    return _check_optional_extract_call(checker, node)

  if member_res is not None and member_res.is_string_from:
    return _check_string_from_call(checker, node)

  if member_res is not None and member_res.is_enum_from:
    return _check_enum_from_call(checker, node, member_res.enum_type)

  if member_res is not None and member_res.is_array_method:
    _check_collection_encapsulation(checker, node, member_res)
    res = CollectionChecker.check_array_method_call(checker, node)
    if res is not None:
      return res

  if member_res is not None and member_res.is_map_method:
    _check_collection_encapsulation(checker, node, member_res)
    res = CollectionChecker.check_map_method_call(checker, node)
    if res is not None:
      return res

  if isinstance(node.callee, IdentifierNode):
    match node.callee.name:
      case "Ref":
        return check_heap_box_constructor(checker, node, is_shared=False)
      case "SharedRef":
        return check_heap_box_constructor(checker, node, is_shared=True)
      case "WeakRef":
        checker.error(
          "WeakRef cannot be constructed directly; "
          "use 'shared_ref.downgrade()'.",
          node=node,
        )
        return WeakRefType(PrimitiveType("none"))

  return None


def check_heap_box_constructor(
  checker: Any, node: CallNode, is_shared: bool
) -> Type:
  """Validates Ref() and SharedRef() heap-box constructors."""
  box_name = "SharedRef" if is_shared else "Ref"
  box_cls = SharedRefType if is_shared else RefType

  if len(node.arguments) != 1:
    checker.error(
      f"{box_name}() constructor expects 1 argument, got "
      f"{len(node.arguments)}.",
      node=node,
    )
    return box_cls(ErrorType())

  arg_expr = node.arguments[0].expr
  arg_type = checker.visit(arg_expr)
  if checker._is_type_expression(arg_expr):
    checker.error(
      f"Cannot box type '{arg_type}' as a runtime value in '{box_name}()'.",
      node=arg_expr,
    )
    return box_cls(ErrorType())
  if is_void_type(arg_type):
    checker.error(
      f"Cannot box 'void' expression in '{box_name}()'.",
      node=node,
    )
    return box_cls(ErrorType())
  if (
    isinstance(arg_type, NoneType)
    or (isinstance(arg_type, PrimitiveType) and arg_type.name == "none")
  ) and not node.type_args:
    checker.error(
      f"Cannot infer type for '{box_name}()' from 'none' alone; specify an "
      f"explicit optional type argument (e.g. '{box_name}<T?>(none)').",
      node=node,
    )
    return box_cls(ErrorType())

  checker._check_value_ownership_transfer(arg_expr, arg_type, node=node)
  BorrowChecker.validate_heap_box_escape(
    checker.symbol_table,
    box_name,
    arg_expr,
    lambda msg: checker.error(msg, node=node),
    checker=checker,
  )
  call_res = checker.context.get_or_create_call(node)
  if is_shared:
    call_res.is_shared_ref_constructor = True
    inner_t = arg_type.inner_type if isinstance(arg_type, RefType) else arg_type
  else:
    call_res.is_ref_constructor = True
    inner_t = arg_type

  if node.type_args:
    if len(node.type_args) != 1:
      checker.error(
        f"'{box_name}' expects 1 type argument, got {len(node.type_args)}.",
        node=node,
      )
    expected_inner = checker._resolve_type_node(node.type_args[0])
    if is_void_type(expected_inner):
      checker.error(
        f"Cannot instantiate '{box_name}' with 'void' type.",
        node=node,
      )
      return box_cls(ErrorType())
    if ArenaChecker.type_can_hold_arena_ref(
      expected_inner,
      is_box_check=True,
      symbol_table=checker.symbol_table,
      checker=checker,
    ):
      checker.error(
        f"Cannot store arena-referencing type '{expected_inner}' inside "
        f"'{box_name}'.",
        node=node,
      )
    if not inner_t.is_compatible(expected_inner):
      checker.error(
        f"{box_name}<{expected_inner}> expected argument of type "
        f"'{expected_inner}', got '{inner_t}'.",
        node=node,
      )
    return box_cls(expected_inner)
  return box_cls(inner_t)


def check_constructor_call(
  checker: Any, node: CallNode, callee_type: StructType
) -> tuple[StructType, FunctionType | None]:
  """Validates struct/proto constructor calls and `in <arena>` clauses."""
  if callee_type.type_params:
    if node.type_args:
      resolved_type_args = [
        checker._resolve_type_node(t) for t in node.type_args
      ]
      callee_type = checker._monomorphize_struct(
        callee_type, node.type_args, resolved_type_args
      )
      if isinstance(node.callee, IdentifierNode):
        checker.context.original_monomorphized_names.setdefault(
          node.callee, node.callee.name
        )
        node.callee.name = callee_type.name
      elif isinstance(node.callee, MemberAccessNode):
        node.callee.member = callee_type.name
        if isinstance(node.callee.receiver, IdentifierNode):
          mod_sym = checker.symbol_table.lookup(node.callee.receiver.name)
          if isinstance(mod_sym, ModuleSymbol):
            mod_sym.exports[callee_type.name] = StructSymbol(
              callee_type.name, callee_type
            )
    else:
      checker.error(
        f"Generic struct '{callee_type.name}' requires explicit type arguments."
      )
      return callee_type, None
  elif node.type_args:
    checker.error(
      f"Struct '{callee_type.name}' is not generic and does not accept "
      "type arguments.",
      node=node,
    )

  if callee_type.is_prototype:
    checker.error(
      f"Proto '{callee_type.name}' cannot be instantiated with constructor "
      f"call syntax '{callee_type.name}(...)' because prototypes do not "
      "support '__init__'.",
      node=node,
      code="E_INVALID_PROTO",
      hint=(
        f"Instantiate '{callee_type.name}' with "
        f"'{callee_type.name} {{ ... }} in <arena>' or add a "
        "'static func' factory accepting 'var arena: Arena'."
      ),
    )
    return callee_type, None

  checker.context.get_or_create_call(node).is_struct_constructor = True
  init_method = callee_type.methods.get("__init__")
  if not init_method:
    checker.error(
      f"Struct '{callee_type.name}' has no '__init__' constructor defined.",
      node=node,
      code="E_INVALID_STRUCT",
      hint=(
        f"Use struct literal syntax '{callee_type.name} {{ field = value, "
        f"... }}' or define 'func __init__(...)' inside "
        f"'impl {callee_type.name}'."
      ),
    )
    return callee_type, None

  signature = init_method.method_type
  checker._check_arguments(
    node.arguments, signature, is_constructor=True, call_node=node
  )
  return callee_type, signature
