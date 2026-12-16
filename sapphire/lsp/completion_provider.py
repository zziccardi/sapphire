"""LSP code completion provider for Sapphire."""

import re
from collections.abc import Callable, Sequence
from typing import Any

from lsprotocol.types import (
  CompletionItem,
  CompletionList,
  CompletionParams,
  Position,
  Range,
  TextEdit,
)

from sapphire.lsp.definition_provider import (
  _line_in_node_span,
  find_local_decl,
)
from sapphire.lsp.semantic_tokens import (
  codepoint_span_to_utf16,
  utf16_to_codepoint,
)
from sapphire.parser.ast import (
  ASTNode,
  BlockNode,
  ForNode,
  FuncDeclNode,
  GuardStmtNode,
  HeaderBindingNode,
  IdentifierNode,
  IfNode,
  ImplBlockNode,
  ImportStmtNode,
  LambdaNode,
  MatchExprNode,
  MemberAccessNode,
  ParameterNode,
  ProgramNode,
  StructFieldNode,
  VarDeclNode,
  WhileNode,
)
from sapphire.semantics.symbol_table import (
  STRING_METHODS,
  EnumSymbol,
  EnumType,
  FunctionSymbol,
  ModuleSymbol,
  ModuleType,
  OptionalType,
  PrimitiveType,
  RefType,
  SharedRefType,
  StringType,
  StructMethod,
  StructSymbol,
  StructType,
  Symbol,
  TraitSymbol,
  TraitType,
  VariableSymbol,
)

_KEYWORDS = [
  "let",
  "var",
  "func",
  "struct",
  "proto",
  "enum",
  "trait",
  "impl",
  "if",
  "else",
  "guard",
  "for",
  "in",
  "while",
  "break",
  "continue",
  "return",
  "match",
  "yield",
  "true",
  "false",
  "none",
  "static",
  "clone",
  "copy",
  "move",
  "import",
  "export",
  "as",
]


def resolve_member_chain(
  receiver_type: Any,
  active_mod_sym: ModuleSymbol | None,
  hops: list[str],
  sym_table: Any,
) -> tuple[Any, ModuleSymbol | None, bool]:
  """Walks chained member hops (`a.b.c`) through modules and struct fields."""
  for hop in hops:
    while isinstance(receiver_type, (OptionalType, SharedRefType, RefType)):
      receiver_type = (
        receiver_type.base_type
        if isinstance(receiver_type, OptionalType)
        else receiver_type.inner_type
      )
    if active_mod_sym is not None:
      exp = active_mod_sym.lookup_export(hop)
      active_mod_sym = exp if isinstance(exp, ModuleSymbol) else None
      if isinstance(exp, Symbol):
        receiver_type = exp.symbol_type
      elif exp is not None:
        receiver_type = exp
      else:
        return None, None, False
    elif isinstance(receiver_type, StructType):
      fld = receiver_type.fields.get(hop) or receiver_type.static_fields.get(
        hop
      )
      if fld is None and sym_table is not None:
        seen_p: set[str] = set()
        q_p = list(receiver_type.parent_names)
        while q_p and fld is None:
          p_name = q_p.pop(0)
          if p_name in seen_p:
            continue
          seen_p.add(p_name)
          p_type = sym_table.lookup_type(p_name)
          if isinstance(p_type, StructType):
            fld = p_type.fields.get(hop) or p_type.static_fields.get(hop)
            q_p.extend(p_type.parent_names)
      if fld is None:
        return None, None, False
      receiver_type = fld.field_type
    else:
      return None, None, False
  return receiver_type, active_mod_sym, True


def _node_binding_name(node: ASTNode) -> str | None:
  """Extracts the primary bound/referenced identifier name from an AST node."""
  if isinstance(node, (IdentifierNode, ParameterNode, StructFieldNode)):
    return node.name
  if isinstance(node, VarDeclNode):
    return node.name
  if isinstance(node, MemberAccessNode):
    return node.member
  if isinstance(node, ImportStmtNode):
    return node.alias
  if isinstance(node, HeaderBindingNode):
    return node.let_name
  if isinstance(node, ForNode):
    return node.key_var or node.val_var or node.loop_var
  return None


def _collect_expr_locals(
  node: Any,
  line: int,
  node_types: dict,
  add_item: Callable[[str, int, str], None],
) -> None:
  """Collects locals/params inside enclosing match arms and lambdas."""
  if not isinstance(node, ASTNode) or not _line_in_node_span(node, line):
    return
  if isinstance(node, MatchExprNode):
    _collect_expr_locals(node.subject, line, node_types, add_item)
    for case in node.cases:
      body = case.body
      if isinstance(body, BlockNode) and _line_in_node_span(body, line):
        _collect_block_stmt_locals(body.statements, line, node_types, add_item)
      else:
        _collect_expr_locals(body, line, node_types, add_item)
    return
  if isinstance(node, LambdaNode):
    for p in node.parameters:
      ptype = node_types.get(p)
      type_str = f": {ptype}" if ptype else ""
      add_item(p.name, 6, f"(parameter) {p.name}{type_str}")
    body = node.body
    if isinstance(body, BlockNode) and _line_in_node_span(body, line):
      _collect_block_stmt_locals(body.statements, line, node_types, add_item)
    else:
      _collect_expr_locals(body, line, node_types, add_item)
    return
  if isinstance(node, BlockNode):
    _collect_block_stmt_locals(node.statements, line, node_types, add_item)
    return
  for _, val in node.iter_fields():
    if isinstance(val, ASTNode):
      _collect_expr_locals(val, line, node_types, add_item)
    elif isinstance(val, list):
      for item in val:
        _collect_expr_locals(item, line, node_types, add_item)


def _collect_block_stmt_locals(
  stmts: Sequence[ASTNode],
  line: int,
  node_types: dict,
  add_item: Callable[[str, int, str], None],
) -> None:
  """Adds local variables, unwrap bindings, and loop variables visible at
  *line*.
  """
  for stmt in stmts:
    st_start = stmt.start_line
    if st_start is not None and st_start > line:
      continue
    if isinstance(stmt, VarDeclNode):
      binding_types = stmt.binding_types
      names = stmt.names or ([stmt.name] if stmt.name else [])
      for idx, v_name in enumerate(names):
        vtype = binding_types.get(v_name) or (
          node_types.get(stmt) if idx == 0 else None
        )
        type_str = f": {vtype}" if vtype else ""
        add_item(v_name, 6, f"(variable) {v_name}{type_str}")
      if _line_in_node_span(stmt, line):
        for expr in stmt.exprs:
          _collect_expr_locals(expr, line, node_types, add_item)
    elif isinstance(stmt, GuardStmtNode):
      else_block = stmt.else_block
      if else_block is not None and _line_in_node_span(else_block, line):
        _collect_block_stmt_locals(
          else_block.statements, line, node_types, add_item
        )
        if else_block.start_line is not None and line > else_block.start_line:
          continue
      for b in stmt.bindings:
        names = b.let_names or ([b.let_name] if b.let_name else [])
        for b_name in names:
          add_item(b_name, 6, f"(variable) {b_name}")
    elif isinstance(stmt, IfNode):
      if not _line_in_node_span(stmt, line):
        continue
      then_block = stmt.then_block
      else_block = stmt.else_block
      in_else = else_block is not None and _line_in_node_span(else_block, line)
      if in_else:
        else_stmts: Sequence[ASTNode] = (
          [else_block]
          if isinstance(else_block, IfNode)
          else (
            else_block.statements if isinstance(else_block, BlockNode) else []
          )
        )
        _collect_block_stmt_locals(else_stmts, line, node_types, add_item)
      else:
        for b in stmt.bindings:
          names = b.let_names or ([b.let_name] if b.let_name else [])
          for b_name in names:
            add_item(b_name, 6, f"(variable) {b_name}")
        if then_block is not None and _line_in_node_span(then_block, line):
          _collect_block_stmt_locals(
            then_block.statements, line, node_types, add_item
          )
    elif isinstance(stmt, ForNode):
      if not _line_in_node_span(stmt, line):
        continue
      if stmt.key_var:
        add_item(stmt.key_var, 6, f"(variable) {stmt.key_var}")
      val_var = stmt.val_var or stmt.loop_var
      add_item(val_var, 6, f"(variable) {val_var}")
      if stmt.block is not None and _line_in_node_span(stmt.block, line):
        _collect_block_stmt_locals(
          stmt.block.statements, line, node_types, add_item
        )
    elif isinstance(stmt, (WhileNode, BlockNode)):
      if not _line_in_node_span(stmt, line):
        continue
      nested = (
        stmt.statements
        if isinstance(stmt, BlockNode)
        else (stmt.block.statements if stmt.block is not None else [])
      )
      _collect_block_stmt_locals(nested, line, node_types, add_item)
    elif _line_in_node_span(stmt, line):
      _collect_expr_locals(stmt, line, node_types, add_item)


def get_scope_completion_items(
  ast: Any,
  line: int,
  col: int,
  uri: str,
  ls: Any,
  node_types: dict,
) -> list[CompletionItem]:
  """Collects scope-visible locals, symbols, keywords, and document words."""
  items: list[CompletionItem] = []
  seen: set = set()

  def add_item(label: str, kind: int, detail: str) -> None:
    if label and label not in seen:
      seen.add(label)
      items.append(
        CompletionItem(label=label, kind=kind, detail=detail, insert_text=label)
      )

  # 1. Local Scope AST Traversal
  declarations = ast.declarations if isinstance(ast, ProgramNode) else []
  for decl in declarations:
    s_start = decl.start_line
    s_end = decl.end_line
    if (
      s_start is None or s_start > line or (s_end is not None and line > s_end)
    ):
      continue

    if isinstance(decl, FuncDeclNode):
      for p in decl.parameters:
        ptype = node_types.get(p)
        type_str = f": {ptype}" if ptype else ""
        add_item(p.name, 6, f"(parameter) {p.name}{type_str}")
      stmts = decl.body.statements if decl.body is not None else []
      _collect_block_stmt_locals(stmts, line, node_types, add_item)
    elif isinstance(decl, ImplBlockNode):
      for member in decl.members:
        func_decl = member.func_decl
        if not func_decl:
          continue
        f_start = func_decl.start_line
        f_end = func_decl.end_line
        if (
          f_start is not None
          and f_start <= line
          and (f_end is None or line <= f_end)
        ):
          if member.modifier != "static":
            add_item("self", 6, f"(variable) self: {decl.struct_name}")
          for p in func_decl.parameters:
            ptype = node_types.get(p)
            type_str = f": {ptype}" if ptype else ""
            add_item(p.name, 6, f"(parameter) {p.name}{type_str}")
          stmts = (
            func_decl.body.statements if func_decl.body is not None else []
          )
          _collect_block_stmt_locals(stmts, line, node_types, add_item)

  # 2. Symbol table scopes
  if uri in ls.symbol_table_cache:
    sym_table = ls.symbol_table_cache[uri]
    scope = sym_table.current_scope
    while scope:
      for sym_name, sym in scope.symbols.items():
        if sym_name == "Arena":
          continue
        if isinstance(sym, VariableSymbol):
          detail = (
            f"(parameter) {sym_name}: {sym.symbol_type}"
            if sym.is_parameter
            else f"(variable) {sym_name}: {sym.symbol_type}"
          )
          add_item(sym_name, 6, detail)
        elif isinstance(sym, FunctionSymbol):
          add_item(sym_name, 3, f"(function) {sym_name}{sym.symbol_type}")
        elif isinstance(sym, StructSymbol):
          kind_name = (
            "proto"
            if isinstance(sym.symbol_type, StructType)
            and sym.symbol_type.is_prototype
            else "struct"
          )
          add_item(sym_name, 22, f"({kind_name}) {sym_name}")
        elif isinstance(sym, EnumSymbol):
          add_item(sym_name, 13, f"(enum) {sym_name}")
        elif isinstance(sym, TraitSymbol):
          add_item(sym_name, 8, f"(trait) {sym_name}")
        elif isinstance(sym, ModuleSymbol):
          add_item(sym_name, 9, f"(module) {sym_name}")

      for type_name in scope.types:
        if type_name in ("int", "float", "bool", "String", "none", "Arena"):
          add_item(type_name, 14, f"(primitive type) {type_name}")
        else:
          add_item(type_name, 22, f"(type) {type_name}")

      scope = scope.parent

  # 3. Sapphire Keywords & Annotations
  for kw in _KEYWORDS:
    add_item(kw, 14, f"(keyword) {kw}")
  for ann in ("@extern", "@export", "@arena_safe", "@test", "@on_reload"):
    add_item(ann, 15, f"(annotation) {ann}")

  # 4. Document Text Word Extraction Fallback
  try:
    doc = ls.workspace.get_text_document(uri)
    source = doc.source if doc is not None else None
    if isinstance(source, str):
      for word in re.findall(r"\b[a-zA-Z_][a-zA-Z0-9_]*\b", source):
        if len(word) > 1:
          add_item(word, 1, f"(text) {word}")
  except (AttributeError, KeyError, IndexError, TypeError):  # pragma: no cover
    pass

  return items


def _find_enclosing_impl_struct(
  ast: Any, sym_table: Any, line: int
) -> Any | None:
  """Returns the StructType of the ImplBlockNode enclosing *line*, if any."""
  if not isinstance(ast, ProgramNode) or not sym_table:
    return None
  for decl in ast.declarations:
    if isinstance(decl, ImplBlockNode) and _line_in_node_span(decl, line):
      return sym_table.lookup_type(decl.struct_name)
  return None


def _is_in_comment_or_string(
  source: str, target_line: int, target_col: int
) -> bool:
  """Returns True if (1-based target_line, 0-based codepoint target_col)
  falls inside a comment or non-interpolation string literal.
  """
  cur_line = 1
  cur_col = 0
  idx = 0
  n = len(source)
  state = "code"
  interp_brace_stack: list[int] = []

  while idx < n:
    if cur_line > target_line or (
      cur_line == target_line and cur_col >= target_col
    ):
      break
    ch = source[idx]
    nxt = source[idx + 1] if idx + 1 < n else ""

    if state == "line_comment":
      if ch == "\n":
        state = "code"
        cur_line += 1
        cur_col = 0
      else:
        cur_col += 1
      idx += 1
      continue

    if state == "block_comment":
      if ch == "*" and nxt == "/":
        state = "code"
        cur_col += 2
        idx += 2
      elif ch == "\n":
        cur_line += 1
        cur_col = 0
        idx += 1
      else:
        cur_col += 1
        idx += 1
      continue

    if state == "string":
      if ch == "\\" and idx + 1 < n:
        if nxt == "\n":
          cur_line += 1
          cur_col = 0
        else:
          cur_col += 2
        idx += 2
      elif ch == '"':
        state = "code"
        cur_col += 1
        idx += 1
      elif ch == "\n":
        cur_line += 1
        cur_col = 0
        idx += 1
      else:
        cur_col += 1
        idx += 1
      continue

    if state == "fstring":
      if ch == "\\" and idx + 1 < n:
        if nxt == "\n":
          cur_line += 1
          cur_col = 0
        else:
          cur_col += 2
        idx += 2
      elif (ch == "{" and nxt == "{") or (ch == "}" and nxt == "}"):
        cur_col += 2
        idx += 2
      elif ch == "{":
        interp_brace_stack.append(1)
        state = "code"
        cur_col += 1
        idx += 1
      elif ch == '"':
        state = "code"
        cur_col += 1
        idx += 1
      elif ch == "\n":
        cur_line += 1
        cur_col = 0
        idx += 1
      else:
        cur_col += 1
        idx += 1
      continue

    # state == "code"
    if ch == "/" and nxt == "/":
      state = "line_comment"
      cur_col += 2
      idx += 2
    elif ch == "/" and nxt == "*":
      state = "block_comment"
      cur_col += 2
      idx += 2
    elif ch == "f" and nxt == '"' and (
      idx == 0 or not (source[idx - 1].isalnum() or source[idx - 1] == "_")
    ):
      state = "fstring"
      cur_col += 2
      idx += 2
    elif ch == '"':
      state = "string"
      cur_col += 1
      idx += 1
    elif ch == "{" and interp_brace_stack:
      interp_brace_stack[-1] += 1
      cur_col += 1
      idx += 1
    elif ch == "}" and interp_brace_stack:
      interp_brace_stack[-1] -= 1
      if interp_brace_stack[-1] == 0:
        interp_brace_stack.pop()
        state = "fstring"
      cur_col += 1
      idx += 1
    elif ch == "\n":
      cur_line += 1
      cur_col = 0
      idx += 1
    else:
      cur_col += 1
      idx += 1

  return state != "code"


class CompletionProvider:
  """Provides dot-access and scope-level completions for Sapphire."""

  @staticmethod
  def _get_dot_completions(
    ls: Any,
    uri: str,
    receiver_name: str,
    line: int,
    node_types: dict,
  ) -> CompletionList | None:
    """Resolves member completions for `<receiver_name>.`."""
    ast = ls.ast_cache.get(uri)
    sym_table = ls.symbol_table_cache.get(uri)
    receiver_type = None
    best_node = None

    parts = [p.strip() for p in re.split(r"\??\.", receiver_name) if p.strip()]
    if not parts:
      return None
    root_name = parts[0]

    # Resolve `self.` (and `self.field.`) directly from the enclosing `impl`
    # block so sibling `impl` blocks never hijack completions.
    if root_name == "self":
      receiver_type = _find_enclosing_impl_struct(ast, sym_table, line)

    # Prefer lexically visible local declaration (including multi-var bindings).
    if receiver_type is None and ast is not None:
      local_decl = find_local_decl(ast, root_name, line)
      if local_decl is not None:
        if (
          isinstance(local_decl, (VarDeclNode, HeaderBindingNode))
          and root_name in local_decl.binding_types
        ):
          receiver_type = local_decl.binding_types[root_name]
          best_node = local_decl
        elif local_decl in node_types:
          receiver_type = node_types[local_decl]
          best_node = local_decl

    if root_name != "self" and not best_node and not receiver_type:
      min_dist = float("inf")
      for node in node_types.keys():
        if (
          isinstance(node, (VarDeclNode, HeaderBindingNode))
          and root_name in node.binding_types
        ):
          s_line = node.start_line or (
            node.name_span.line if node.name_span is not None else None
          )
          dist = abs(s_line - line) if s_line else 0
          if dist < min_dist:
            min_dist = dist
            best_node = node
            receiver_type = node.binding_types[root_name]
          continue
        n_name = _node_binding_name(node) if isinstance(node, ASTNode) else None
        if n_name == root_name:
          s_line = node.start_line or (
            node.name_span.line if node.name_span is not None else None
          )
          dist = abs(s_line - line) if s_line else 0
          if dist < min_dist:
            min_dist = dist
            best_node = node
            receiver_type = node_types.get(node)

    if not receiver_type and sym_table is not None:
      sym = sym_table.lookup(root_name)
      if sym is not None:
        receiver_type = sym.symbol_type

    active_mod_sym: ModuleSymbol | None = (
      sym_table.lookup(root_name)
      if (receiver_type is None or isinstance(receiver_type, ModuleType))
      and sym_table is not None
      and isinstance(sym_table.lookup(root_name), ModuleSymbol)
      else None
    )

    receiver_type, active_mod_sym, ok = resolve_member_chain(
      receiver_type, active_mod_sym, parts[1:], sym_table
    )
    if not ok:
      return None

    shared_ref_items: list[CompletionItem] = []
    if isinstance(receiver_type, OptionalType):
      receiver_type = receiver_type.base_type
    if isinstance(receiver_type, SharedRefType):
      inner_label = str(receiver_type.inner_type)
      shared_ref_items = [
        CompletionItem(
          label="share",
          kind=2,
          detail=f"(SharedRef method) share(): SharedRef<{inner_label}>",
          insert_text="share",
        ),
        CompletionItem(
          label="downgrade",
          kind=2,
          detail=f"(SharedRef method) downgrade(): WeakRef<{inner_label}>",
          insert_text="downgrade",
        ),
      ]
      receiver_type = receiver_type.inner_type
    elif isinstance(receiver_type, RefType):
      receiver_type = receiver_type.inner_type

    if isinstance(receiver_type, StringType) or (
      isinstance(receiver_type, PrimitiveType)
      and receiver_type.name == "String"
    ):
      items = [
        CompletionItem(
          label=m_name,
          kind=2,
          detail=f"(string method) {m_name}{sig}",
          insert_text=m_name,
        )
        for m_name, sig in STRING_METHODS.items()
      ]
      items.extend(shared_ref_items)
      return CompletionList(is_incomplete=False, items=items)

    if isinstance(receiver_type, ModuleType) or (
      not best_node and active_mod_sym is not None
    ):
      mod_sym = active_mod_sym or (
        sym_table.lookup(root_name) if sym_table is not None else None
      )
      exports = mod_sym.exports if isinstance(mod_sym, ModuleSymbol) else {}
      items = []
      for exp_name, exp_val in exports.items():
        type_str = (
          str(exp_val.symbol_type)
          if isinstance(exp_val, Symbol)
          else str(exp_val)
        )
        items.append(
          CompletionItem(
            label=exp_name,
            kind=6,
            detail=f"(module export) {receiver_name}.{exp_name}: {type_str}",
            insert_text=exp_name,
          )
        )
      return CompletionList(is_incomplete=False, items=items)

    if isinstance(receiver_type, EnumType):
      enum_name = receiver_type.name or receiver_name
      items = [
        CompletionItem(
          label=variant_name,
          kind=20,
          detail=f"(enum member) {enum_name}.{variant_name} = {val}",
          insert_text=variant_name,
        )
        for variant_name, val in receiver_type.variants.items()
      ]
      return CompletionList(is_incomplete=True, items=items)

    if isinstance(receiver_type, (StructType, TraitType)):
      items = []
      seen_fields: set[str] = set()
      seen_methods: set[str] = set()
      visited_types: set[str | int] = set()
      queue: list[StructType | TraitType] = [receiver_type]
      while queue:
        cur_type = queue.pop(0)
        type_key: str | int = cur_type.name or id(cur_type)
        if type_key in visited_types:
          continue
        visited_types.add(type_key)
        if isinstance(cur_type, StructType):
          for field_name, field in cur_type.fields.items():
            if field_name in seen_fields:
              continue
            seen_fields.add(field_name)
            items.append(
              CompletionItem(
                label=field_name,
                kind=10,
                detail=f"(property) {field_name}: {str(field.field_type)}",
                insert_text=field_name,
              )
            )
          for field_name, field in cur_type.static_fields.items():
            if field_name in seen_fields:
              continue
            seen_fields.add(field_name)
            items.append(
              CompletionItem(
                label=field_name,
                kind=21,
                detail=(
                  f"(static property) {field_name}: {str(field.field_type)}"
                ),
                insert_text=field_name,
              )
            )
        for method_name, method in cur_type.methods.items():
          if (
            method_name in ("__init__", "__del__")
            or method_name in seen_methods
          ):
            continue
          seen_methods.add(method_name)
          m_type = str(
            method.method_type if isinstance(method, StructMethod) else method
          )
          items.append(
            CompletionItem(
              label=method_name,
              kind=2,
              detail=f"(method) {method_name}{m_type}",
              insert_text=method_name,
            )
          )
        if sym_table is not None and isinstance(cur_type, StructType):
          for p_name in cur_type.parent_names:
            p_type = sym_table.lookup_type(p_name)
            if isinstance(p_type, (StructType, TraitType)):
              queue.append(p_type)
      for sr_item in shared_ref_items:
        if (
          sr_item.label not in seen_methods
          and sr_item.label not in seen_fields
        ):
          items.append(sr_item)
      return CompletionList(is_incomplete=True, items=items)

    if shared_ref_items:
      return CompletionList(is_incomplete=False, items=shared_ref_items)

    return None

  @classmethod
  def provide_completion(
    cls, ls: Any, params: CompletionParams
  ) -> CompletionList:
    """Computes CompletionList for dot-access or scope-level identifiers."""
    uri = params.text_document.uri
    if uri not in ls.ast_cache and uri not in ls.symbol_table_cache:
      return CompletionList(is_incomplete=False, items=[])

    ast = ls.ast_cache.get(uri)
    node_types = ls.node_types_cache.get(uri, {})
    line = params.position.line + 1
    col = params.position.character

    line_text = ""
    source_text: str | None = None
    try:
      doc = ls.workspace.get_text_document(uri)
      source = doc.source if doc is not None else None
      if isinstance(source, str):
        source_text = source
        lines = source.splitlines()
        if 0 <= line - 1 < len(lines):
          line_text = lines[line - 1]
          col = utf16_to_codepoint(line_text, col)
    except (
      AttributeError,
      KeyError,
      IndexError,
      TypeError,
    ):  # pragma: no cover
      pass

    if source_text is not None and _is_in_comment_or_string(
      source_text, line, col
    ):
      return CompletionList(is_incomplete=False, items=[])

    ann_match = re.search(r"@([a-zA-Z0-9_]*)$", line_text[:col])
    if ann_match:
      at_cp = ann_match.start()
      at_u16, span_u16 = codepoint_span_to_utf16(
        line_text, at_cp, col - at_cp
      )
      edit_range = Range(
        start=Position(line=line - 1, character=at_u16),
        end=Position(line=line - 1, character=at_u16 + span_u16),
      )
      ann_items = [
        CompletionItem(
          label=ann,
          kind=15,
          detail=f"(annotation) {ann}",
          text_edit=TextEdit(range=edit_range, new_text=ann),
        )
        for ann in ("@extern", "@export", "@arena_safe", "@test", "@on_reload")
      ]
      return CompletionList(is_incomplete=False, items=ann_items)

    dot_match = re.search(
      r"([a-zA-Z_][a-zA-Z0-9_]*(?:\s*\??\.\s*[a-zA-Z_][a-zA-Z0-9_]*)*)"
      r"\??\.([a-zA-Z0-9_]*)$",
      line_text[:col],
    )
    if dot_match:
      dot_result = cls._get_dot_completions(
        ls, uri, dot_match.group(1), line, node_types
      )
      if dot_result is not None:
        return dot_result

    scope_items = get_scope_completion_items(
      ast, line, col, uri, ls, node_types
    )
    return CompletionList(is_incomplete=True, items=scope_items)
