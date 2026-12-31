"""LSP code completion provider for Sapphire."""

import re
from collections import deque
from collections.abc import Callable, Sequence
from typing import Any

from lsprotocol.types import (
  CompletionItem,
  CompletionItemKind,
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
from sapphire.lsp.lexer_utils import (
  is_in_comment_or_string as _is_in_comment_or_string,
)
from sapphire.lsp.positions import (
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
  add_item: Callable[[str, CompletionItemKind, str], None],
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
      add_item(
        p.name, CompletionItemKind.Variable, f"(parameter) {p.name}{type_str}"
      )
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


def _collect_header_bindings(
  bindings: Sequence[Any],
  add_item: Callable[[str, CompletionItemKind, str], None],
) -> None:
  """Adds `guard`/`if` unwrap binding names to completion items."""
  var_kind = CompletionItemKind.Variable
  for binding in bindings:
    names = binding.let_names or (
      [binding.let_name] if binding.let_name else []
    )
    for b_name in names:
      add_item(b_name, var_kind, f"(variable) {b_name}")


def _collect_if_stmt_locals(
  stmt: IfNode,
  line: int,
  node_types: dict,
  add_item: Callable[[str, CompletionItemKind, str], None],
) -> None:
  """Adds local variables and unwrap bindings visible inside an `if` branch."""
  else_block = stmt.else_block
  if else_block is not None and _line_in_node_span(else_block, line):
    else_stmts: Sequence[ASTNode] = (
      [else_block]
      if isinstance(else_block, IfNode)
      else (else_block.statements if isinstance(else_block, BlockNode) else [])
    )
    _collect_block_stmt_locals(else_stmts, line, node_types, add_item)
    return
  _collect_header_bindings(stmt.bindings, add_item)
  if stmt.then_block is not None and _line_in_node_span(stmt.then_block, line):
    _collect_block_stmt_locals(
      stmt.then_block.statements, line, node_types, add_item
    )


def _collect_block_stmt_locals(
  stmts: Sequence[ASTNode],
  line: int,
  node_types: dict,
  add_item: Callable[[str, CompletionItemKind, str], None],
) -> None:
  """Adds local variables, unwrap bindings, and loop variables visible at
  *line*.
  """
  var_kind = CompletionItemKind.Variable
  for stmt in stmts:
    if stmt.start_line is not None and stmt.start_line > line:
      continue
    if isinstance(stmt, VarDeclNode):
      names = stmt.names or ([stmt.name] if stmt.name else [])
      for idx, v_name in enumerate(names):
        vtype = stmt.binding_types.get(v_name) or (
          node_types.get(stmt) if idx == 0 else None
        )
        type_str = f": {vtype}" if vtype else ""
        add_item(v_name, var_kind, f"(variable) {v_name}{type_str}")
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
      _collect_header_bindings(stmt.bindings, add_item)
    elif isinstance(stmt, IfNode):
      if _line_in_node_span(stmt, line):
        _collect_if_stmt_locals(stmt, line, node_types, add_item)
    elif isinstance(stmt, ForNode):
      if not _line_in_node_span(stmt, line):
        continue
      if stmt.key_var:
        add_item(stmt.key_var, var_kind, f"(variable) {stmt.key_var}")
      val_var = stmt.val_var or stmt.loop_var
      add_item(val_var, var_kind, f"(variable) {val_var}")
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


def _collect_symbol_table_completions(
  sym_table: Any,
  add_item: Callable[[str, CompletionItemKind, str], None],
) -> None:
  """Populates completion items from every enclosing symbol-table scope."""
  scope = sym_table.current_scope
  while scope:
    for sym_name, sym in scope.symbols.items():
      if sym_name == "Arena":
        continue
      match sym:
        case VariableSymbol():
          detail = (
            f"(parameter) {sym_name}: {sym.symbol_type}"
            if sym.is_parameter
            else f"(variable) {sym_name}: {sym.symbol_type}"
          )
          add_item(sym_name, CompletionItemKind.Variable, detail)
        case FunctionSymbol():
          add_item(
            sym_name,
            CompletionItemKind.Function,
            f"(function) {sym_name}{sym.symbol_type}",
          )
        case StructSymbol():
          kind_name = (
            "proto"
            if isinstance(sym.symbol_type, StructType)
            and sym.symbol_type.is_prototype
            else "struct"
          )
          add_item(
            sym_name, CompletionItemKind.Struct, f"({kind_name}) {sym_name}"
          )
        case EnumSymbol():
          add_item(sym_name, CompletionItemKind.Enum, f"(enum) {sym_name}")
        case TraitSymbol():
          add_item(
            sym_name, CompletionItemKind.Interface, f"(trait) {sym_name}"
          )
        case ModuleSymbol():
          add_item(sym_name, CompletionItemKind.Module, f"(module) {sym_name}")

    for type_name in scope.types:
      if type_name in ("int", "float", "bool", "String", "none", "Arena"):
        add_item(
          type_name, CompletionItemKind.Keyword, f"(primitive type) {type_name}"
        )
      else:
        add_item(type_name, CompletionItemKind.Struct, f"(type) {type_name}")
    scope = scope.parent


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
  seen: set[str] = set()

  def add_item(label: str, kind: CompletionItemKind, detail: str) -> None:
    if label and label not in seen:
      seen.add(label)
      items.append(
        CompletionItem(label=label, kind=kind, detail=detail, insert_text=label)
      )

  # 1. Local Scope AST Traversal
  var_kind = CompletionItemKind.Variable
  declarations = ast.declarations if isinstance(ast, ProgramNode) else []
  for decl in declarations:
    s_start, s_end = decl.start_line, decl.end_line
    if (
      s_start is None or s_start > line or (s_end is not None and line > s_end)
    ):
      continue
    if isinstance(decl, FuncDeclNode):
      for p in decl.parameters:
        ptype = node_types.get(p)
        type_str = f": {ptype}" if ptype else ""
        add_item(p.name, var_kind, f"(parameter) {p.name}{type_str}")
      stmts = decl.body.statements if decl.body is not None else []
      _collect_block_stmt_locals(stmts, line, node_types, add_item)
    elif isinstance(decl, ImplBlockNode):
      for member in decl.members:
        func_decl = member.func_decl
        if not func_decl:
          continue
        f_start, f_end = func_decl.start_line, func_decl.end_line
        if (
          f_start is not None
          and f_start <= line
          and (f_end is None or line <= f_end)
        ):
          if member.modifier != "static":
            add_item("self", var_kind, f"(variable) self: {decl.struct_name}")
          for p in func_decl.parameters:
            ptype = node_types.get(p)
            type_str = f": {ptype}" if ptype else ""
            add_item(p.name, var_kind, f"(parameter) {p.name}{type_str}")
          stmts = (
            func_decl.body.statements if func_decl.body is not None else []
          )
          _collect_block_stmt_locals(stmts, line, node_types, add_item)

  # 2. Symbol table scopes
  if uri in ls.symbol_table_cache:
    _collect_symbol_table_completions(ls.symbol_table_cache[uri], add_item)

  # 3. Sapphire Keywords & Annotations
  for kw in _KEYWORDS:
    add_item(kw, CompletionItemKind.Keyword, f"(keyword) {kw}")
  for ann in ("@extern", "@export", "@arena_safe", "@test", "@on_reload"):
    add_item(ann, CompletionItemKind.Snippet, f"(annotation) {ann}")

  # 4. Document Text Word Extraction Fallback
  try:
    doc = ls.workspace.get_text_document(uri)
    source = doc.source if doc is not None else None
    if isinstance(source, str):
      for word in re.findall(r"\b[a-zA-Z_][a-zA-Z0-9_]*\b", source):
        if len(word) > 1:
          add_item(word, CompletionItemKind.Text, f"(text) {word}")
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


class CompletionProvider:
  """Provides dot-access and scope-level completions for Sapphire."""

  @staticmethod
  def _resolve_dot_root(
    ast: Any,
    sym_table: Any,
    root_name: str,
    line: int,
    node_types: dict,
  ) -> tuple[Any, Any]:
    """Resolves the root receiver type and AST node for `<root>.<member>`."""
    # Resolve `self.` (and `self.field.`) directly from the enclosing `impl`
    # block so sibling `impl` blocks never hijack completions.
    if root_name == "self":
      return _find_enclosing_impl_struct(ast, sym_table, line), None

    receiver_type = None
    best_node = None
    # Prefer lexically visible local declaration (including multi-var bindings).
    if ast is not None:
      local_decl = find_local_decl(ast, root_name, line)
      if local_decl is not None:
        if (
          isinstance(local_decl, (VarDeclNode, HeaderBindingNode))
          and root_name in local_decl.binding_types
        ):
          return local_decl.binding_types[root_name], local_decl
        if local_decl in node_types:
          return node_types[local_decl], local_decl

    min_dist = float("inf")
    for node in node_types:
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
    return receiver_type, best_node

  @staticmethod
  def _collect_struct_trait_completions(
    receiver_type: StructType | TraitType,
    sym_table: Any,
    shared_ref_items: list[CompletionItem],
  ) -> CompletionList:
    """Collects inherited fields, static fields, and methods via BFS."""
    items: list[CompletionItem] = []
    seen_fields: set[str] = set()
    seen_methods: set[str] = set()
    visited_types: set[str | int] = set()
    # Breadth-first traversal ensures child fields/methods shadow delegated
    # parent members while `visited_types` prevents loops on cyclic graphs.
    queue: deque[StructType | TraitType] = deque([receiver_type])
    while queue:
      cur_type = queue.popleft()
      type_key: str | int = cur_type.name or id(cur_type)
      if type_key in visited_types:
        continue
      visited_types.add(type_key)
      if isinstance(cur_type, StructType):
        for field_name, field in cur_type.fields.items():
          if field_name not in seen_fields:
            seen_fields.add(field_name)
            items.append(
              CompletionItem(
                label=field_name,
                kind=CompletionItemKind.Property,
                detail=f"(property) {field_name}: {field.field_type!s}",
                insert_text=field_name,
              )
            )
        for field_name, field in cur_type.static_fields.items():
          if field_name not in seen_fields:
            seen_fields.add(field_name)
            items.append(
              CompletionItem(
                label=field_name,
                kind=CompletionItemKind.Constant,
                detail=f"(static property) {field_name}: {field.field_type!s}",
                insert_text=field_name,
              )
            )
      for method_name, method in cur_type.methods.items():
        if (
          method_name in ("__init__", "__del__") or method_name in seen_methods
        ):
          continue
        seen_methods.add(method_name)
        m_type = str(
          method.method_type if isinstance(method, StructMethod) else method
        )
        items.append(
          CompletionItem(
            label=method_name,
            kind=CompletionItemKind.Method,
            detail=f"(method) {method_name}{m_type}",
            insert_text=method_name,
          )
        )
      if sym_table is not None and isinstance(cur_type, StructType):
        for p_name in cur_type.parent_names:
          p_type = sym_table.lookup_type(p_name)
          if isinstance(p_type, (StructType, TraitType)):
            queue.append(p_type)
    items.extend(
      sr_item
      for sr_item in shared_ref_items
      if sr_item.label not in seen_methods and sr_item.label not in seen_fields
    )
    return CompletionList(is_incomplete=True, items=items)

  @classmethod
  def _get_dot_completions(
    cls,
    ls: Any,
    uri: str,
    receiver_name: str,
    line: int,
    node_types: dict,
  ) -> CompletionList | None:
    """Resolves member completions for `<receiver_name>.`."""
    ast = ls.ast_cache.get(uri)
    sym_table = ls.symbol_table_cache.get(uri)
    parts = [p.strip() for p in re.split(r"\??\.", receiver_name) if p.strip()]
    if not parts:
      return None
    root_name = parts[0]

    receiver_type, best_node = cls._resolve_dot_root(
      ast, sym_table, root_name, line, node_types
    )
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

    # Unwrap Optional/SharedRef/Ref wrappers so dot completion surfaces both
    # auto-dereferenced inner members and SharedRef's own handle methods.
    shared_ref_items: list[CompletionItem] = []
    if isinstance(receiver_type, OptionalType):
      receiver_type = receiver_type.base_type
    if isinstance(receiver_type, SharedRefType):
      inner_label = str(receiver_type.inner_type)
      shared_ref_items = [
        CompletionItem(
          label="share",
          kind=CompletionItemKind.Method,
          detail=f"(SharedRef method) share(): SharedRef<{inner_label}>",
          insert_text="share",
        ),
        CompletionItem(
          label="downgrade",
          kind=CompletionItemKind.Method,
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
          kind=CompletionItemKind.Method,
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
      items = [
        CompletionItem(
          label=exp_name,
          kind=CompletionItemKind.Variable,
          detail=(
            f"(module export) {receiver_name}.{exp_name}: "
            f"{exp_val.symbol_type if isinstance(exp_val, Symbol) else exp_val}"
          ),
          insert_text=exp_name,
        )
        for exp_name, exp_val in exports.items()
      ]
      return CompletionList(is_incomplete=False, items=items)

    if isinstance(receiver_type, EnumType):
      enum_name = receiver_type.name or receiver_name
      items = [
        CompletionItem(
          label=variant_name,
          kind=CompletionItemKind.EnumMember,
          detail=f"(enum member) {enum_name}.{variant_name} = {val}",
          insert_text=variant_name,
        )
        for variant_name, val in receiver_type.variants.items()
      ]
      return CompletionList(is_incomplete=True, items=items)

    if isinstance(receiver_type, (StructType, TraitType)):
      return cls._collect_struct_trait_completions(
        receiver_type, sym_table, shared_ref_items
      )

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
          kind=CompletionItemKind.Snippet,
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
