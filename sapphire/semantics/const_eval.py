"""Compile-time constant expression evaluation and verification.

Validates whether an AST expression can be statically resolved at compile
time for module-level constants and declarations.
"""


import math

from sapphire.parser.ast import (
  ArrayLiteralNode,
  ASTNode,
  BasicTypeNode,
  BinaryOpNode,
  CallNode,
  CastExprNode,
  CloneNode,
  CopyNode,
  IdentifierNode,
  IndexExprNode,
  InterpolatedStringNode,
  LambdaNode,
  LiteralNode,
  MapLiteralNode,
  MatchExprNode,
  MemberAccessNode,
  MoveNode,
  StructDeclNode,
  StructInitializerNode,
  TernaryExprNode,
  UnaryOpNode,
  VarDeclNode,
)
from sapphire.semantics.symbol_table import (
  EnumSymbol,
  EnumType,
  ModuleSymbol,
  StructSymbol,
  StructType,
  SymbolTable,
  TraitSymbol,
  TraitType,
  VariableSymbol,
)


def eval_const_int(
  node: ASTNode | None,
  symbol_table: SymbolTable,
  _seen: set[int] | None = None,
) -> int | None:
  """Evaluates a compile-time constant integer expression, or returns None."""
  if isinstance(node, LiteralNode) and node.lit_type == "int":
    return int(node.value)
  if isinstance(node, IdentifierNode):
    sym = symbol_table.lookup(node.name)
    if (
      isinstance(sym, VariableSymbol)
      and not sym.is_mutable
      and isinstance(sym.ast_decl, VarDeclNode)
    ):
      seen = _seen if _seen is not None else set()
      if id(sym) in seen:
        return None
      seen.add(id(sym))
      decl = sym.ast_decl
      if decl.names and decl.exprs and len(decl.names) == len(decl.exprs):
        for b_name, b_expr in zip(decl.names, decl.exprs, strict=False):
          if b_name == node.name:
            return eval_const_int(b_expr, symbol_table, seen)
      elif decl.expr is not None:
        return eval_const_int(decl.expr, symbol_table, seen)
    return None
  if isinstance(node, UnaryOpNode) and node.op in ("+", "-"):
    val = eval_const_int(node.expr, symbol_table, _seen)
    if val is None:
      return None
    return -val if node.op == "-" else +val
  if isinstance(node, BinaryOpNode) and node.op in ("+", "-", "*", "/", "%"):
    left = eval_const_int(node.left, symbol_table, _seen)
    right = eval_const_int(node.right, symbol_table, _seen)
    if left is None or right is None:
      return None
    if node.op == "+":
      return left + right
    if node.op == "-":
      return left - right
    if node.op == "*":
      return left * right
    if right == 0:
      return None
    if node.op == "/":
      return int(left / right)
    return left - int(left / right) * right
  return None


def _const_decl_init_expr(sym: VariableSymbol) -> ASTNode | None:
  """Returns the unique initializer AST for a module-level constant symbol."""
  decl = sym.ast_decl
  exprs = getattr(decl, "exprs", None)
  names = getattr(decl, "names", None)
  if (
    isinstance(exprs, list)
    and isinstance(names, list)
    and len(exprs) == len(names)
    and sym.name in names
  ):
    return exprs[names.index(sym.name)]
  return None


def eval_const_index_int(
  symbol_table: SymbolTable,
  node: ASTNode,
  _seen: set[int] | None = None,
) -> int | None:
  """Evaluates a compile-time constant integer expression for indexing."""
  if (
    isinstance(node, LiteralNode)
    and node.lit_type == "int"
    and isinstance(node.value, int)
    and not isinstance(node.value, bool)
  ):
    return node.value
  if isinstance(node, UnaryOpNode) and node.op in ("+", "-"):
    val = eval_const_index_int(symbol_table, node.expr, _seen)
    return None if val is None else (-val if node.op == "-" else +val)
  if isinstance(node, BinaryOpNode) and node.op in ("+", "-", "*", "/", "%"):
    left = eval_const_index_int(symbol_table, node.left, _seen)
    right = eval_const_index_int(symbol_table, node.right, _seen)
    if left is None or right is None:
      return None
    if node.op == "+":
      return left + right
    if node.op == "-":
      return left - right
    if node.op == "*":
      return left * right
    if right == 0:
      return None
    if node.op == "/":
      return int(left / right)
    return left - int(left / right) * right
  if isinstance(node, IdentifierNode):
    sym = symbol_table.lookup(node.name)
    if isinstance(sym, VariableSymbol) and not sym.is_mutable:
      tok = sym.const_index_token
      if tok is not None and tok.startswith("[#int:") and tok.endswith("]"):
        return int(tok[6:-1])
      if sym.is_constant_expr and sym.ast_decl is not None:
        seen = _seen if _seen is not None else set()
        if id(sym) in seen:
          return None
        seen.add(id(sym))
        init_expr = _const_decl_init_expr(sym)
        if init_expr is not None and init_expr is not node:
          return eval_const_index_int(symbol_table, init_expr, seen)
  return None


def const_index_segment(
  symbol_table: SymbolTable,
  index_node: ASTNode,
  _seen: set[int] | None = None,
) -> str:
  """Returns a constant index token for provably constant indices, or '[]'."""
  int_val = eval_const_index_int(symbol_table, index_node, _seen)
  if int_val is not None:
    # Negative indices are invalid on arrays (rejected by bounds checking) and
    # conservatively treated as dynamic wildcards here.
    return f"[#int:{int_val}]" if int_val >= 0 else "[]"

  if (
    isinstance(index_node, LiteralNode)
    and index_node.lit_type == "string"
    and isinstance(index_node.value, str)
  ):
    from sapphire.common.string_escapes import decode_sapphire_string

    decoded = decode_sapphire_string(index_node.value)
    return f"[#str:{decoded!r}]"

  if isinstance(index_node, MemberAccessNode):
    enum_t: object = None
    if isinstance(index_node.receiver, IdentifierNode):
      enum_t = symbol_table.lookup_type(index_node.receiver.name)
    elif isinstance(index_node.receiver, MemberAccessNode) and isinstance(
      index_node.receiver.receiver, IdentifierNode
    ):
      mod_sym = symbol_table.lookup(index_node.receiver.receiver.name)
      if isinstance(mod_sym, ModuleSymbol):
        exp = mod_sym.lookup_export(index_node.receiver.member)
        enum_t = getattr(exp, "symbol_type", exp)
    if isinstance(enum_t, EnumType) and index_node.member in enum_t.variants:
      return f"[#enum:{enum_t.name}.{index_node.member}]"
    return "[]"

  if isinstance(index_node, IdentifierNode):
    sym = symbol_table.lookup(index_node.name)
    if isinstance(sym, VariableSymbol) and not sym.is_mutable:
      if sym.const_index_token is not None:
        return sym.const_index_token
      if sym.is_constant_expr and sym.ast_decl is not None:
        seen = _seen if _seen is not None else set()
        if id(sym) in seen:
          return "[]"
        seen.add(id(sym))
        init_expr = _const_decl_init_expr(sym)
        if init_expr is not None and init_expr is not index_node:
          return const_index_segment(symbol_table, init_expr, seen)
  return "[]"


_DISALLOWED_CONST_NODES = {
  CallNode: (
    "Function calls cannot be evaluated in a compile-time constant expression."
  ),
  CloneNode: (
    "Dynamic prototype cloning cannot be evaluated in a compile-time "
    "constant expression."
  ),
  MoveNode: (
    "Move expressions cannot be used in a compile-time constant expression."
  ),
  CopyNode: (
    "Copy expressions cannot be used in a compile-time constant expression."
  ),
  LambdaNode: (
    "Lambda expressions cannot be used in a compile-time constant expression."
  ),
  MatchExprNode: (
    "Match expressions cannot be used in a compile-time constant expression."
  ),
  IndexExprNode: (
    "Indexing expressions cannot be evaluated in a compile-time constant "
    "expression."
  ),
}


def _check_ident_const(
  node: IdentifierNode, symbol_table: SymbolTable
) -> tuple[bool, str | None]:
  sym = symbol_table.lookup(node.name)
  if sym is None:
    # Could be an enum variant name if scoped, or an enum type.
    if symbol_table.lookup_type(node.name) is not None:
      return True, None
    return False, (
      f"Identifier '{node.name}' is undefined and cannot be used in a "
      "compile-time constant expression."
    )
  if isinstance(sym, (EnumSymbol, StructSymbol, TraitSymbol)):
    return True, None
  if isinstance(sym, VariableSymbol):
    if sym.is_constant_expr and not sym.is_mutable:
      return True, None
    return False, (
      f"Variable '{node.name}' is not a compile-time constant expression."
    )
  return False, (
    f"Symbol '{node.name}' cannot be used as a value in a "
    "compile-time constant expression."
  )


def _is_zero_literal(node: ASTNode) -> bool:
  """Returns True if *node* is a literal zero (including unary +/-0)."""
  curr = node
  while isinstance(curr, UnaryOpNode) and curr.op in ("-", "+"):
    curr = curr.expr
  return (
    isinstance(curr, LiteralNode)
    and curr.lit_type in ("int", "float")
    and curr.value == 0
  )


def eval_const_number(
  node: ASTNode,
  symbol_table: SymbolTable,
  _seen: set[int] | None = None,
) -> int | float | None:
  """Evaluates a compile-time numeric constant expression, or returns None."""
  if isinstance(node, LiteralNode) and node.lit_type in ("int", "float"):
    return node.value
  if isinstance(node, IdentifierNode):
    sym = symbol_table.lookup(node.name)
    if (
      isinstance(sym, VariableSymbol)
      and sym.is_constant_expr
      and not sym.is_mutable
      and isinstance(sym.ast_decl, VarDeclNode)
    ):
      seen = _seen if _seen is not None else set()
      if id(sym) in seen:
        return None
      seen.add(id(sym))
      decl = sym.ast_decl
      if decl.names and decl.exprs and len(decl.names) == len(decl.exprs):
        for b_name, b_expr in zip(decl.names, decl.exprs, strict=False):
          if b_name == node.name:
            return eval_const_number(b_expr, symbol_table, seen)
      elif decl.expr is not None:
        return eval_const_number(decl.expr, symbol_table, seen)
    return None
  if isinstance(node, UnaryOpNode) and node.op in ("-", "+"):
    val = eval_const_number(node.expr, symbol_table, _seen)
    if val is None:
      return None
    return -val if node.op == "-" else +val
  if isinstance(node, BinaryOpNode) and node.op in ("+", "-", "*", "/", "%"):
    left = eval_const_number(node.left, symbol_table, _seen)
    right = eval_const_number(node.right, symbol_table, _seen)
    if left is None or right is None:
      return None
    if node.op == "+":
      return left + right
    if node.op == "-":
      return left - right
    if node.op == "*":
      return left * right
    if right == 0:
      if isinstance(left, float) or isinstance(right, float):
        if left == 0:
          return float("nan")
        return float("inf") if left > 0 else float("-inf")
      return None
    if node.op == "/":
      if isinstance(left, int) and isinstance(right, int):
        return int(left / right)
      return left / right
    if isinstance(left, int) and isinstance(right, int):
      return left - int(left / right) * right
    return math.fmod(left, right)
  if isinstance(node, CastExprNode):
    val = eval_const_number(node.expr, symbol_table, _seen)
    if val is None:
      return None
    if isinstance(node.target_type, BasicTypeNode):
      if node.target_type.name == "float":
        return float(val)
      if node.target_type.name == "int":
        if isinstance(val, float) and (math.isnan(val) or math.isinf(val)):
          return None
        return int(val)
  return None


def _check_member_const(
  node: MemberAccessNode, symbol_table: SymbolTable
) -> tuple[bool, str | None]:
  # Allow Enum.Variant, Struct.static_let, or constant module.CONSTANT.
  if isinstance(node.receiver, IdentifierNode):
    type_obj = symbol_table.lookup_type(node.receiver.name)
    if isinstance(type_obj, EnumType):
      return True, None
    if isinstance(type_obj, StructType):
      sf = type_obj.get_static_field(node.member, symbol_table)
      if sf is not None and not sf.is_mutable:
        return True, None
      return False, (
        f"Struct member '{node.receiver.name}.{node.member}' is not a "
        "compile-time constant value."
      )
    if isinstance(type_obj, TraitType):
      return True, None
    sym = symbol_table.lookup(node.receiver.name)
    if isinstance(sym, EnumSymbol):
      return True, None
    if isinstance(sym, ModuleSymbol):
      exp = sym.lookup_export(node.member)
      if exp is not None:
        if isinstance(
          exp,
          (
            EnumSymbol,
            EnumType,
            StructSymbol,
            StructType,
            TraitSymbol,
            TraitType,
          ),
        ):
          return True, None
        if isinstance(exp, VariableSymbol):
          if not exp.is_mutable and exp.is_constant_expr:
            return True, None
          return False, (
            f"Imported member '{node.receiver.name}.{node.member}' is not a "
            "compile-time constant expression."
          )
        return False, (
          f"Imported symbol '{node.receiver.name}.{node.member}' cannot be "
          "used as a compile-time constant value."
        )
      if sym.exports or sym.file_path:
        return False, (
          f"Module '{sym.name}' has no exported constant '{node.member}'."
        )
      return True, None
  return is_constant_expression(node.receiver, symbol_table)


def _check_struct_init_const(
  node: StructInitializerNode, symbol_table: SymbolTable
) -> tuple[bool, str | None]:
  if node.arena_expr is not None:
    return False, (
      "Arena allocation is not permitted in a compile-time constant expression."
    )
  st_type = symbol_table.lookup_type(node.struct_name)
  if isinstance(st_type, StructType):
    if st_type.is_prototype:
      return False, (
        f"Prototype struct '{node.struct_name}' cannot be allocated in a "
        "compile-time constant expression."
      )
    if "__init__" in st_type.methods:
      return False, (
        f"Struct '{node.struct_name}' defines an '__init__' constructor and "
        "cannot be instantiated in a compile-time constant expression."
      )
  provided_fields = {fa.name for fa in node.fields if fa.name}
  for field_arg in node.fields:
    if field_arg.expr is not None:
      ok, err = is_constant_expression(field_arg.expr, symbol_table)
      if not ok:
        return False, err
  if isinstance(st_type, StructType):
    checked_fields = set(provided_fields)
    stack: list[StructType] = [st_type]
    visited_st: set[int] = set()
    while stack:
      cur_st = stack.pop(0)
      if id(cur_st) in visited_st:
        continue
      visited_st.add(id(cur_st))
      if isinstance(cur_st.ast_decl, StructDeclNode):
        for f_decl in cur_st.ast_decl.fields:
          if f_decl.name in checked_fields:
            continue
          checked_fields.add(f_decl.name)
          if f_decl.default_expr is not None:
            ok, err = is_constant_expression(f_decl.default_expr, symbol_table)
            if not ok:
              if (
                cur_st.is_imported
                and err is not None
                and "is undefined" in err
              ):
                continue
              return False, (
                f"Default value of omitted field '{f_decl.name}' in struct "
                f"'{node.struct_name}' is not a compile-time constant. {err}"
              )
      stack.extend(p for p in cur_st.parent_types if isinstance(p, StructType))
  return True, None


def is_constant_expression(
  node: ASTNode, symbol_table: SymbolTable
) -> tuple[bool, str | None]:
  """Validates if an AST node is a compile-time constant expression."""
  if isinstance(node, LiteralNode):
    return True, None
  if isinstance(node, IdentifierNode):
    return _check_ident_const(node, symbol_table)
  if isinstance(node, MemberAccessNode):
    return _check_member_const(node, symbol_table)
  if isinstance(node, UnaryOpNode):
    if node.op in ("-", "+", "!"):
      return is_constant_expression(node.expr, symbol_table)
    return False, (
      f"Unary operator '{node.op}' is not supported in a compile-time "
      "constant expression."
    )
  if isinstance(node, BinaryOpNode):
    for child in (node.left, node.right):
      ok, err = is_constant_expression(child, symbol_table)
      if not ok:
        return False, err
    if node.op in ("/", "%"):
      rhs_val = eval_const_number(node.right, symbol_table)
      if _is_zero_literal(node.right) or rhs_val == 0:
        return False, (
          "Division or modulo by zero is not permitted in a compile-time "
          "constant expression."
        )
    return True, None
  if isinstance(node, TernaryExprNode):
    for child in (node.condition, node.true_expr, node.false_expr):
      ok, err = is_constant_expression(child, symbol_table)
      if not ok:
        return False, err
    return True, None
  if isinstance(node, CastExprNode):
    ok, err = is_constant_expression(node.expr, symbol_table)
    if not ok:
      return False, err
    if (
      isinstance(node.target_type, BasicTypeNode)
      and node.target_type.name == "int"
    ):
      folded = eval_const_number(node.expr, symbol_table)
      if isinstance(folded, float) and (
        math.isnan(folded) or math.isinf(folded)
      ):
        return False, (
          "Cannot cast non-finite float (Inf or NaN) to 'int' in a "
          "compile-time constant expression."
        )
    return True, None
  if isinstance(node, InterpolatedStringNode):
    for part in node.parts:
      ok, err = is_constant_expression(part, symbol_table)
      if not ok:
        return False, err
    return True, None
  if isinstance(node, ArrayLiteralNode):
    for elem in node.elements:
      ok, err = is_constant_expression(elem, symbol_table)
      if not ok:
        return False, err
    return True, None
  if isinstance(node, MapLiteralNode):
    for entry in node.entries:
      if isinstance(entry, tuple):
        k, v = entry[0], entry[1]
      else:
        k, v = entry.key, entry.value
      for child in (k, v):
        ok, err = is_constant_expression(child, symbol_table)
        if not ok:
          return False, err
    return True, None
  if isinstance(node, StructInitializerNode):
    return _check_struct_init_const(node, symbol_table)

  disallowed_msg = _DISALLOWED_CONST_NODES.get(type(node))
  if disallowed_msg:
    return False, disallowed_msg

  return False, (
    "This expression cannot be evaluated as a compile-time constant."
  )
