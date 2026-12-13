"""Extracts hierarchical LSP DocumentSymbol instances from Sapphire AST.

This module inspects the top-level ProgramNode AST and translates all defined
symbols (structs, prototypes, enums, traits, impl blocks, methods, functions,
and variables/constants) into LSP DocumentSymbol trees for VS Code's Outline
view, Breadcrumbs, and Go-to-Symbol.
"""

from typing import Any

from lsprotocol.types import DocumentSymbol, Position, Range, SymbolKind

from sapphire.lsp.semantic_tokens import codepoint_span_to_utf16
from sapphire.parser.ast import (
  ArrayTypeNode,
  ASTNode,
  BasicTypeNode,
  EnumDeclNode,
  FuncDeclNode,
  FunctionTypeNode,
  ImplBlockNode,
  MapTypeNode,
  OptionalTypeNode,
  ParameterNode,
  ProgramNode,
  StructDeclNode,
  TraitDeclNode,
  TypeNode,
  VarDeclNode,
)


def _format_type_node(node: TypeNode | None) -> str:
  """Formats an AST TypeNode into a concise, human-readable type string."""
  if node is None:
    return ""
  if isinstance(node, BasicTypeNode):
    if node.type_args:
      args = ", ".join(_format_type_node(a) for a in node.type_args)
      return f"{node.name}<{args}>"
    return node.name
  if isinstance(node, OptionalTypeNode):
    return f"{_format_type_node(node.base_type)}?"
  if isinstance(node, ArrayTypeNode):
    if node.size is not None:
      return f"[{_format_type_node(node.element_type)}; {node.size}]"
    return f"[{_format_type_node(node.element_type)}]"
  if isinstance(node, MapTypeNode):
    key_t = _format_type_node(node.key_type)
    val_t = _format_type_node(node.val_type)
    return f"[{key_t}: {val_t}]"
  if isinstance(node, FunctionTypeNode):
    params = ", ".join(_format_type_node(p) for p in node.param_types)
    returns = ", ".join(_format_type_node(r) for r in node.return_types)
    return f"({params}) -> ({returns})"
  return str(node)


def _to_utf16_col(
  doc_lines: list[str] | None, line_0: int, cp_col: int
) -> int:
  if doc_lines is not None and 0 <= line_0 < len(doc_lines):
    u16_col, _ = codepoint_span_to_utf16(doc_lines[line_0], cp_col, 0)
    return u16_col
  return cp_col


def _create_range(
  start_line: int | None,
  start_col: int | None,
  end_line: int | None,
  end_col: int | None,
  doc_lines: list[str] | None = None,
) -> Range:
  """Creates an LSP 0-based Range from 1-based line and 0-based column numbers.
  """
  s_line = (start_line - 1) if start_line is not None and start_line > 0 else 0
  s_col = start_col if start_col is not None and start_col >= 0 else 0
  e_line = (end_line - 1) if end_line is not None and end_line > 0 else s_line
  e_col = end_col if end_col is not None and end_col >= 0 else s_col + 1
  s_col = _to_utf16_col(doc_lines, s_line, s_col)
  e_col = _to_utf16_col(doc_lines, e_line, e_col)
  return Range(
    start=Position(line=s_line, character=s_col),
    end=Position(line=e_line, character=e_col),
  )


def _ensure_contained(full_range: Range, sel_range: Range) -> None:
  """Ensures full_range bounds encompass sel_range according to LSP spec."""
  if full_range.start.line > sel_range.start.line or (
    full_range.start.line == sel_range.start.line
    and full_range.start.character > sel_range.start.character
  ):
    full_range.start = Position(
      line=sel_range.start.line, character=sel_range.start.character
    )
  if full_range.end.line < sel_range.end.line or (
    full_range.end.line == sel_range.end.line
    and full_range.end.character < sel_range.end.character
  ):
    full_range.end = Position(
      line=sel_range.end.line, character=sel_range.end.character
    )


def _get_name_position(
  node: ASTNode, fallback_name: str
) -> tuple[int, int, int]:
  """Returns (line, col, length) for a node's symbol name, with robust
  fallbacks.
  """
  span = node.name_span
  if (
    span is not None
    and span.line is not None
    and span.column is not None
    and span.length is not None
  ):
    return span.line, span.column, span.length
  line = node.start_line or 1
  col = node.start_column if node.start_column is not None else 0
  return line, col, len(fallback_name)


def _format_func_signature(
  parameters: list[ParameterNode], return_types: list[TypeNode]
) -> str:
  """Formats parameter list and return types into a signature string."""
  params_parts = []
  for p in parameters:
    mut = "var " if p.is_mutable else ""
    t_str = f": {_format_type_node(p.param_type)}" if p.param_type else ""
    params_parts.append(f"{mut}{p.name}{t_str}")
  params_str = ", ".join(params_parts)
  ret_str = ""
  if return_types:
    ret_types_str = ", ".join(_format_type_node(r) for r in return_types)
    ret_str = f": {ret_types_str}"
  return f"({params_str}){ret_str}"


def _decl_ranges(
  decl: ASTNode, name: str, doc_lines: list[str] | None = None
) -> tuple[Range, Range]:
  """Builds full and selection LSP Ranges for a named AST declaration."""
  full_range = _create_range(
    decl.start_line,
    decl.start_column,
    decl.end_line,
    decl.end_column,
    doc_lines,
  )
  name_line, name_col, name_len = _get_name_position(decl, name)
  sel_range = _create_range(
    name_line, name_col, name_line, name_col + name_len, doc_lines
  )
  _ensure_contained(full_range, sel_range)
  return full_range, sel_range


def _build_struct_symbol(
  decl: StructDeclNode, doc_lines: list[str] | None = None
) -> DocumentSymbol:
  kind = SymbolKind.Class if decl.is_prototype else SymbolKind.Struct
  details = []
  if decl.type_params:
    details.append(f"<{', '.join(decl.type_params)}>")
  if decl.parent_names:
    details.append(f": {', '.join(decl.parent_names)}")
  detail_str = "".join(details) or ("proto" if decl.is_prototype else "struct")
  full_range, sel_range = _decl_ranges(decl, decl.name, doc_lines)

  field_symbols: list[DocumentSymbol] = []
  for field in decl.fields:
    f_range, f_sel_range = _decl_ranges(field, field.name, doc_lines)
    field_symbols.append(
      DocumentSymbol(
        name=field.name,
        kind=SymbolKind.Property if field.is_mutable else SymbolKind.Field,
        range=f_range,
        selection_range=f_sel_range,
        detail=_format_type_node(field.field_type) or None,
      )
    )

  return DocumentSymbol(
    name=decl.name,
    kind=kind,
    range=full_range,
    selection_range=sel_range,
    detail=detail_str,
    children=field_symbols or None,
  )


def _build_enum_symbol(
  decl: EnumDeclNode, doc_lines: list[str] | None = None
) -> DocumentSymbol:
  full_range, sel_range = _decl_ranges(decl, decl.name, doc_lines)
  member_symbols: list[DocumentSymbol] = []
  for m in decl.members:
    m_range, m_sel = _decl_ranges(m, m.name, doc_lines)
    member_symbols.append(
      DocumentSymbol(
        name=m.name,
        kind=SymbolKind.EnumMember,
        range=m_range,
        selection_range=m_sel,
        detail=f"= {m.value}" if m.value is not None else None,
      )
    )
  return DocumentSymbol(
    name=decl.name,
    kind=SymbolKind.Enum,
    range=full_range,
    selection_range=sel_range,
    detail="enum",
    children=member_symbols or None,
  )


def _build_trait_symbol(
  decl: TraitDeclNode, doc_lines: list[str] | None = None
) -> DocumentSymbol:
  full_range, sel_range = _decl_ranges(decl, decl.name, doc_lines)
  method_symbols: list[DocumentSymbol] = []
  for tm in decl.members:
    tm_range, tm_sel = _decl_ranges(tm, tm.name, doc_lines)
    method_symbols.append(
      DocumentSymbol(
        name=tm.name,
        kind=SymbolKind.Method,
        range=tm_range,
        selection_range=tm_sel,
        detail=_format_func_signature(tm.parameters, tm.return_types),
      )
    )
  detail_trait = (
    f"<{', '.join(decl.type_params)}>" if decl.type_params else "trait"
  )
  return DocumentSymbol(
    name=decl.name,
    kind=SymbolKind.Interface,
    range=full_range,
    selection_range=sel_range,
    detail=detail_trait,
    children=method_symbols or None,
  )


def _build_impl_symbol(
  decl: ImplBlockNode, doc_lines: list[str] | None = None
) -> DocumentSymbol:
  impl_name = (
    f"impl {decl.trait_name} for {decl.struct_name}"
    if decl.trait_name
    else f"impl {decl.struct_name}"
  )
  full_range = _create_range(
    decl.start_line,
    decl.start_column,
    decl.end_line,
    decl.end_column,
    doc_lines,
  )
  sel_span = decl.struct_name_span or decl.trait_name_span
  if (
    sel_span is not None
    and sel_span.line is not None
    and sel_span.column is not None
    and sel_span.length is not None
  ):
    sel_line = sel_span.line
    sel_col = sel_span.column
    sel_len = sel_span.length
  else:
    sel_line = decl.start_line or 1
    sel_col = decl.start_column if decl.start_column is not None else 0
    sel_len = len(decl.struct_name)
  sel_range = _create_range(
    sel_line, sel_col, sel_line, sel_col + sel_len, doc_lines
  )
  _ensure_contained(full_range, sel_range)

  methods: list[DocumentSymbol] = []
  for m in decl.members:
    fn = m.func_decl
    if fn is None:
      continue
    fn_range, fn_sel = _decl_ranges(fn, fn.name, doc_lines)
    methods.append(
      DocumentSymbol(
        name=fn.name,
        kind=(
          SymbolKind.Constructor if fn.name == "__init__" else SymbolKind.Method
        ),
        range=fn_range,
        selection_range=fn_sel,
        detail=_format_func_signature(fn.parameters, fn.return_types),
      )
    )

  return DocumentSymbol(
    name=impl_name,
    kind=SymbolKind.Namespace,
    range=full_range,
    selection_range=sel_range,
    children=methods or None,
  )


def _build_var_symbols(
  decl: VarDeclNode, doc_lines: list[str] | None = None
) -> list[DocumentSymbol]:
  kind = SymbolKind.Variable if decl.is_mutable else SymbolKind.Constant
  full_range = _create_range(
    decl.start_line,
    decl.start_column,
    decl.end_line,
    decl.end_column,
    doc_lines,
  )
  out: list[DocumentSymbol] = []
  if decl.binding_spans:
    for b in decl.binding_spans:
      b_line = b.span.line if b.span.line is not None else decl.start_line
      b_col = b.span.column if b.span.column is not None else 0
      b_len = b.span.length if b.span.length is not None else len(b.name)
      b_sel = _create_range(b_line, b_col, b_line, b_col + b_len, doc_lines)
      _ensure_contained(full_range, b_sel)
      out.append(
        DocumentSymbol(
          name=b.name,
          kind=kind,
          range=full_range,
          selection_range=b_sel,
          detail=_format_type_node(b.val_type) or None,
        )
      )
    return out

  for idx, name in enumerate(decl.names):
    v_type = (
      _format_type_node(decl.val_types[idx])
      if idx < len(decl.val_types)
      else None
    )
    out.append(
      DocumentSymbol(
        name=name,
        kind=kind,
        range=full_range,
        selection_range=full_range,
        detail=v_type or None,
      )
    )
  return out


def extract_document_symbols(
  ast: Any, doc_text: str | None = None
) -> list[DocumentSymbol]:
  """Extracts all symbols defined in the given ProgramNode AST, ordered by
  position.
  """
  symbols: list[DocumentSymbol] = []
  if not isinstance(ast, ProgramNode):
    return symbols

  doc_lines = doc_text.splitlines() if isinstance(doc_text, str) else None

  for decl in ast.declarations:
    if isinstance(decl, StructDeclNode):
      symbols.append(_build_struct_symbol(decl, doc_lines))
    elif isinstance(decl, EnumDeclNode):
      symbols.append(_build_enum_symbol(decl, doc_lines))
    elif isinstance(decl, TraitDeclNode):
      symbols.append(_build_trait_symbol(decl, doc_lines))
    elif isinstance(decl, ImplBlockNode):
      symbols.append(_build_impl_symbol(decl, doc_lines))
    elif isinstance(decl, FuncDeclNode):
      full_range, sel_range = _decl_ranges(decl, decl.name, doc_lines)
      symbols.append(
        DocumentSymbol(
          name=decl.name,
          kind=SymbolKind.Function,
          range=full_range,
          selection_range=sel_range,
          detail=_format_func_signature(decl.parameters, decl.return_types),
        )
      )
    elif isinstance(decl, VarDeclNode):
      symbols.extend(_build_var_symbols(decl, doc_lines))

  def _is_valid_symbol_name(name: str | None) -> bool:
    return bool(name and name.strip() and not name.startswith("<missing "))

  filtered: list[DocumentSymbol] = []
  for s in symbols:
    if not _is_valid_symbol_name(s.name):
      continue
    if s.children:
      valid_children = [c for c in s.children if _is_valid_symbol_name(c.name)]
      valid_children.sort(
        key=lambda c: (c.range.start.line, c.range.start.character)
      )
      s.children = valid_children or None
    filtered.append(s)

  # Sort all symbols strictly by start position in document.
  filtered.sort(key=lambda s: (s.range.start.line, s.range.start.character))
  return filtered
