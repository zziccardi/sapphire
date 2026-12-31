"""Semantic tokens extraction and LSP delta encoding for Sapphire.

This module subclasses the Sapphire TypeChecker to gather semantic symbols
during the type-checking pass and converts them into the 5-integer delta-encoded
format required
by the Language Server Protocol.
"""
import os
from dataclasses import fields as dataclass_fields
from pathlib import Path
from typing import Any, override

from sapphire.parser.ast import ASTNode, DeclNode, SourceSpan
from sapphire.semantics.symbol_table import (
  EnumSymbol,
  EnumType,
  FunctionSymbol,
  FunctionType,
  GenericTypeParameter,
  ModuleSymbol,
  ModuleType,
  OptionalType,
  RefType,
  SharedRefType,
  StructSymbol,
  StructType,
  Symbol,
  TraitSymbol,
  TraitType,
  VariableSymbol,
)
from sapphire.semantics.type_checker import TypeChecker

# Legend mappings for the LSP client
TOKEN_TYPES = [
  "type",  # 0
  "class",  # 1
  "struct",  # 2
  "interface",  # 3
  "parameter",  # 4
  "variable",  # 5
  "property",  # 6
  "function",  # 7
  "method",  # 8
  "keyword",  # 9
  "enum",  # 10
  "enumMember",  # 11
  "decorator",  # 12
]

TOKEN_MODIFIERS = [
  "declaration",  # 1 << 0 = 1
  "static",  # 1 << 1 = 2
  "readonly",  # 1 << 2 = 4
  "modification",  # 1 << 3 = 8
]


def codepoint_to_utf16(line_text: str, cp_col: int) -> int:
  """Converts a 0-based Unicode code-point column to an LSP UTF-16 offset."""
  if not line_text or cp_col <= 0:
    return max(0, cp_col)
  prefix = line_text[:cp_col]
  extra = max(0, cp_col - len(line_text))
  return (len(prefix.encode("utf-16-le")) // 2) + extra


def utf16_to_codepoint(line_text: str, utf16_col: int) -> int:
  """Converts an LSP 0-based UTF-16 offset to a Unicode code-point column."""
  if not line_text or utf16_col <= 0:
    return max(0, utf16_col)
  units = 0
  for idx, ch in enumerate(line_text):
    if units >= utf16_col:
      return idx
    units += 2 if ord(ch) > 0xFFFF else 1
  return len(line_text) + max(0, utf16_col - units)


def codepoint_span_to_utf16(
  line_text: str, start_cp: int, length_cp: int
) -> tuple[int, int]:
  """Converts a (start_col, length) code-point span to UTF-16 (start, length).
  """
  start_u16 = codepoint_to_utf16(line_text, start_cp)
  end_u16 = codepoint_to_utf16(line_text, start_cp + max(0, length_cp))
  return start_u16, max(0, end_u16 - start_u16)


def get_doc_line(ls: Any, uri: str, line_1based: int) -> str | None:
  """Returns the 1-based line text for *uri* from the workspace if available."""
  try:
    workspace = getattr(ls, "workspace", None)
    if workspace is None:
      return None
    doc = workspace.get_text_document(uri)
    source = getattr(doc, "source", None)
    if isinstance(source, str):
      lines = source.splitlines()
      if 0 <= line_1based - 1 < len(lines):
        return lines[line_1based - 1]
  except Exception:  # pragma: no cover
    return None
  return None


def extract_comments_above(doc_text: str, start_line: int | None) -> str:
  """Extracts comments directly above start_line (1-based)."""
  if start_line is None:
    return ""
  lines = doc_text.splitlines()
  idx = start_line - 1
  if idx <= 0 or idx >= len(lines):
    return ""

  comments = []
  idx -= 1

  in_block_comment = False
  block_comment_lines = []

  while idx >= 0:
    line = lines[idx].strip()

    if not line and not in_block_comment:
      break

    if line.endswith("*/"):
      in_block_comment = True
      block_comment_lines.insert(0, lines[idx])
      if line.startswith("/*"):
        in_block_comment = False
      idx -= 1
      continue

    if in_block_comment:
      block_comment_lines.insert(0, lines[idx])
      if line.startswith("/*"):
        in_block_comment = False
      idx -= 1
      continue

    if line.startswith("//"):
      comment_content = line[2:].strip()
      comments.insert(0, comment_content)
      idx -= 1
    else:
      break

  if block_comment_lines:
    block_text = "\n".join(block_comment_lines).strip()
    if block_text.startswith("/*") and block_text.endswith("*/"):
      block_content = block_text[2:-2].strip()
      cleaned_lines = []
      for line in block_content.splitlines():
        line = line.strip()
        if line.startswith("*"):
          line = line[1:].strip()
        cleaned_lines.append(line)
      return "\n".join(cleaned_lines)

  if comments:
    return "\n".join(comments)

  return ""


class SemanticTokensTypeChecker(TypeChecker):
  """Subclass of TypeChecker that extracts semantic tokens during analysis."""

  def __init__(
    self,
    doc_text: str | None = None,
    source_file_path: str | None = None,
    source_overrides: dict[str, str] | None = None,
  ):
    super().__init__(
      source_content=doc_text,
      source_file_path=source_file_path,
      source_overrides=source_overrides,
    )
    self.doc_text = doc_text
    # List of raw tokens: (line, column, length, token_type, modifier_bitmask)
    self.raw_tokens: list[tuple[int, int, int, str, int]] = []
    self.current_node: ASTNode | None = None
    self.lsp_errors: list[dict[str, Any]] = []  # type: ignore[assignment]
    self.lsp_warnings: list[dict[str, Any]] = []
    self.node_types: dict = self.context.node_types
    self.current_trait: TraitType | None = None
    self.current_enum: EnumType | None = None
    self._in_monomorphization: bool = False
    self._related_file_lines_cache: dict[str, list[str] | None] = {}

  @override
  def visit(self, node: ASTNode | None) -> Any:
    old_node = self.current_node
    old_mono = self._in_monomorphization
    self.current_node = node
    if isinstance(node, DeclNode) and node.is_monomorphized:
      self._in_monomorphization = True
    try:
      res = super().visit(node)
      if node is not None and res is not None:
        self.node_types[node] = res
      return res
    finally:
      self.current_node = old_node
      self._in_monomorphization = old_mono

  @override
  def generic_visit(self, node: ASTNode | None) -> Any:
    # Safely traverse sub-nodes for semantic token generation without raising
    # NotImplementedError
    assert node is not None
    for f in dataclass_fields(node):
      value = getattr(node, f.name)
      if isinstance(value, ASTNode):
        self.visit(value)
      elif isinstance(value, list):  # pragma: no cover
        for item in value:
          if isinstance(item, ASTNode):
            self.visit(item)
    return None

  def _resolve_type_node(self, node: ASTNode | None) -> Any:
    if node:
      self.visit(node)
    res = super()._resolve_type_node(node)
    if node and res:
      self.node_types[node] = res
    return res

  def _lines_for_related_file(
    self, rel_file_path: str | None, doc_lines: list[str] | None
  ) -> list[str] | None:
    if rel_file_path is None:
      return doc_lines
    norm_rel = os.path.normcase(str(Path(rel_file_path).resolve()))
    if self.source_file_path is not None and norm_rel == os.path.normcase(
      str(Path(self.source_file_path).resolve())
    ):
      return doc_lines
    if norm_rel in self._related_file_lines_cache:
      return self._related_file_lines_cache[norm_rel]
    overrides = getattr(self, "source_overrides", None)
    if isinstance(overrides, dict):
      for path_key, text in overrides.items():
        if os.path.normcase(str(Path(path_key).resolve())) == norm_rel:
          lines = text.splitlines()
          self._related_file_lines_cache[norm_rel] = lines
          return lines
    try:
      with Path(rel_file_path).open(encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    except OSError:
      lines = None
    self._related_file_lines_cache[norm_rel] = lines
    return lines

  def _span_to_lsp_range(
    self,
    line: int | None,
    col: int | None,
    length: int | None,
    lines: list[str] | None = None,
  ) -> dict[str, dict[str, int]]:
    line_num = line if (isinstance(line, int) and line > 0) else 1
    col_num = col if (isinstance(col, int) and col >= 0) else 0
    len_num = length if (isinstance(length, int) and length > 0) else 1
    start_char = col_num
    end_char = col_num + len_num
    if lines is not None and 0 <= line_num - 1 < len(lines):
      start_char, u16_len = codepoint_span_to_utf16(
        lines[line_num - 1], col_num, len_num
      )
      end_char = start_char + u16_len
    return {
      "start": {"line": line_num - 1, "character": start_char},
      "end": {"line": line_num - 1, "character": end_char},
    }

  def _build_lsp_diagnostic(
    self,
    message: str,
    severity: int,
    node: ASTNode | None = None,
    *,
    code: str | None = None,
    hint: str | None = None,
    related: list[Any] | None = None,
    tags: list[str] | None = None,
    data: Any | None = None,
  ) -> tuple[ASTNode | None, dict[str, Any]]:
    target_node = node or self.current_node
    line = target_node.start_line if target_node is not None else None
    col = target_node.start_column if target_node is not None else None
    length = target_node.length if target_node is not None else None
    doc_lines = (
      self.doc_text.splitlines() if isinstance(self.doc_text, str) else None
    )
    full_message = f"{message}\nHint: {hint}" if hint else message
    entry: dict[str, Any] = {
      "range": self._span_to_lsp_range(line, col, length, doc_lines),
      "message": full_message,
      "severity": severity,
      "source": "sapphire-semantic",
    }
    if code:
      entry["code"] = code
    if hint:
      entry["hint"] = hint
    if tags:
      entry["tags"] = list(tags)
    if data is not None:
      entry["data"] = data.to_dict() if hasattr(data, "to_dict") else data
    if related:
      rel_entries: list[dict[str, Any]] = []
      for rel in related:
        rel_lines = self._lines_for_related_file(rel.file_path, doc_lines)
        rel_entries.append(
          {
            "message": rel.message,
            "file_path": rel.file_path,
            "range": self._span_to_lsp_range(
              rel.line, rel.column, rel.length, rel_lines
            ),
          }
        )
      entry["related"] = rel_entries
    return target_node, entry

  @override
  def error(
    self,
    message: str,
    node: ASTNode | None = None,
    hint: str | None = None,
    code: str | None = None,
    related: list[Any] | None = None,
    data: Any | None = None,
  ) -> None:
    target_node = node or self.current_node
    super().error(
      message,
      node=target_node,
      hint=hint,
      code=code,
      related=related,
      data=data,
    )
    diag = self.diagnostics[-1]
    _, lsp_diag = self._build_lsp_diagnostic(
      diag.message,
      1,
      target_node,
      code=diag.code,
      hint=diag.hint,
      related=diag.related,
      data=diag.data,
    )
    self.lsp_errors.append(lsp_diag)

  @override
  def warning(
    self,
    message: str,
    node: ASTNode | None = None,
    hint: str | None = None,
    code: str | None = None,
    related: list[Any] | None = None,
    tags: list[str] | None = None,
  ) -> None:
    target_node = node or self.current_node
    super().warning(
      message,
      node=target_node,
      hint=hint,
      code=code,
      related=related,
      tags=tags,
    )
    diag = self.diagnostics[-1]
    _, lsp_diag = self._build_lsp_diagnostic(
      diag.message,
      2,
      target_node,
      code=diag.code,
      hint=diag.hint,
      related=diag.related,
      tags=diag.tags,
    )
    self.lsp_warnings.append(lsp_diag)

  def add_token(
    self,
    line: int | None,
    col: int | None,
    length: int | None,
    token_type: str,
    modifiers: int = 0,
  ) -> None:
    """Adds a raw semantic token if the positioning info is valid."""
    if self._in_monomorphization:
      return
    if (
      line is not None and col is not None and length is not None and length > 0
    ):
      self.raw_tokens.append((line, col, length, token_type, modifiers))

  def _add_span_token(
    self,
    span: SourceSpan | None,
    token_type: str,
    modifiers: int = 0,
  ) -> None:
    if span is not None:
      self.add_token(span.line, span.column, span.length, token_type, modifiers)

  def visit_ProgramNode(self, node) -> None:
    super().visit_ProgramNode(node)

  def visit_ImportStmtNode(self, node) -> None:
    alias_name = node.alias or node.path.split(".")[-1]
    sym = self.symbol_table.lookup(alias_name)
    if sym:
      self.node_types[node] = sym.symbol_type

  def visit_ExportStmtNode(self, node) -> None:
    super().visit_ExportStmtNode(node)
    for spec in node.specifiers:
      if spec.module_prefix:
        mod_sym = self.symbol_table.lookup(spec.module_prefix)
        if isinstance(mod_sym, ModuleSymbol):
          exp_sym = mod_sym.lookup_export(spec.symbol)
          if exp_sym is not None:
            val_type = (
              exp_sym.symbol_type if isinstance(exp_sym, Symbol) else exp_sym
            )
            self.node_types[spec] = val_type
      else:
        sym = self.symbol_table.lookup(
          spec.symbol
        ) or self.symbol_table.lookup_type(spec.symbol)
        if sym is not None:
          val_type = sym.symbol_type if isinstance(sym, Symbol) else sym
          self.node_types[spec] = val_type

  def visit_StructDeclNode(self, node) -> None:
    # Struct name declaration
    self._add_span_token(node.name_span, "struct", 1)  # declaration
    for info in node.parent_spans:
      self._add_span_token(info.span, "struct")

    struct_type = self.symbol_table.lookup_type(node.name)
    old_struct = self.current_struct
    self.current_struct = (
      struct_type if isinstance(struct_type, StructType) else None
    )
    try:
      for field in node.fields:
        self.visit(field)
    finally:
      self.current_struct = old_struct

    super().visit_StructDeclNode(node)
    if isinstance(struct_type, StructType):
      struct_type.ast_decl = node
      sym = self.symbol_table.lookup(node.name)
      if sym is not None:
        sym.ast_decl = node
      if self.doc_text:
        comments = extract_comments_above(self.doc_text, node.start_line)
        if comments:
          struct_type.comments = comments

  def visit_StructFieldNode(self, node) -> None:
    # Field declaration
    mods = 1  # declaration
    if not node.is_mutable:
      mods |= 4  # readonly
    self._add_span_token(node.name_span, "property", mods)
    if self.current_struct:
      field_map = (
        self.current_struct.static_fields
        if node.is_static
        else self.current_struct.fields
      )
      if node.name in field_map:
        field = field_map[node.name]
        if self.doc_text:
          comments = extract_comments_above(self.doc_text, node.start_line)
          if comments:
            field.comments = comments
        self.node_types[node] = field.field_type

  def visit_TraitDeclNode(self, node) -> None:
    for ann in node.annotations:
      self.visit(ann)
    # Trait name declaration
    self._add_span_token(node.name_span, "interface", 1)

    trait_type = self.symbol_table.lookup_type(node.name)
    old_trait = self.current_trait
    self.current_trait = (
      trait_type if isinstance(trait_type, TraitType) else None
    )
    try:
      for member in node.members:
        self.visit(member)
    finally:
      self.current_trait = old_trait

    super().visit_TraitDeclNode(node)
    if isinstance(trait_type, TraitType):
      trait_type.ast_decl = node
      sym = self.symbol_table.lookup(node.name)
      if sym is not None:
        sym.ast_decl = node
      if self.doc_text:
        comments = extract_comments_above(self.doc_text, node.start_line)
        if comments:
          trait_type.comments = comments

  def visit_TraitMemberNode(self, node) -> None:
    for ann in node.annotations:
      self.visit(ann)
    # Trait method declaration
    self._add_span_token(node.name_span, "method", 1)
    if self.current_trait and node.name in self.current_trait.methods:
      method_type = self.current_trait.methods[node.name]
      if self.doc_text:
        comments = extract_comments_above(self.doc_text, node.start_line)
        if comments:
          method_type.comments = comments
      self.node_types[node] = method_type
      method_type.ast_decl = node

  def visit_EnumDeclNode(self, node) -> None:
    # Enum name declaration
    self._add_span_token(node.name_span, "enum", 1)
    enum_type = self.symbol_table.lookup_type(node.name)
    old_enum = self.current_enum
    self.current_enum = enum_type if isinstance(enum_type, EnumType) else None
    try:
      for member in node.members:
        self.visit(member)
    finally:
      self.current_enum = old_enum

    super().visit_EnumDeclNode(node)
    if isinstance(enum_type, EnumType):
      enum_type.ast_decl = node
      sym = self.symbol_table.lookup(node.name)
      if sym is not None:
        sym.ast_decl = node
      if self.doc_text:
        comments = extract_comments_above(self.doc_text, node.start_line)
        if comments:
          enum_type.comments = comments

  def visit_EnumMemberNode(self, node) -> None:
    # Enum member declaration (readonly)
    self._add_span_token(node.name_span, "enumMember", 1 | 4)
    if self.current_enum is not None:
      self.node_types[node] = self.current_enum

  def visit_AnnotationNode(self, node) -> None:
    self._add_span_token(node.at_span, "decorator")
    self._add_span_token(node.name_span, "decorator")

  def _on_parameters_defined(
    self, parameters: list, resolved_params: list
  ) -> None:
    """Visits parameters inside the function/method scope once defined."""
    for p, ptype in zip(parameters, resolved_params, strict=False):
      self.visit(p)
      if ptype is not None:
        self.node_types[p] = ptype

  def visit_FuncDeclNode(self, node) -> None:
    for ann in node.annotations:
      self.visit(ann)
    # Function declaration (only highlight if not a method; methods are handled
    # by ImplMemberNode)
    is_method = self.current_struct is not None
    if not is_method:
      self._add_span_token(node.name_span, "function", 1)
    if node.type_params:
      # Generic function bodies are skipped until monomorphized; emit parameter
      # tokens without mutating outer scopes.
      for p in node.parameters:
        mods = 1 if p.is_mutable else (1 | 4)
        self._add_span_token(p.name_span, "parameter", mods)
        if p.param_type is not None:
          self.visit(p.param_type)
    super().visit_FuncDeclNode(node)
    if not is_method:
      sym = self.symbol_table.lookup(node.name)
      if sym is not None:
        if isinstance(sym.symbol_type, FunctionType) and self.doc_text:
          comments = extract_comments_above(self.doc_text, node.start_line)
          if comments:
            sym.symbol_type.comments = comments
        self.node_types[node] = sym.symbol_type
        sym.ast_decl = node

  def visit_ImplBlockNode(self, node) -> None:
    if node.trait_name:
      self._add_span_token(node.trait_name_span, "interface")
    self._add_span_token(node.struct_name_span, "struct")
    super().visit_ImplBlockNode(node)

  def visit_ImplMemberNode(self, node) -> None:
    # Method declaration
    mods = 1  # declaration
    if node.modifier == "static":
      mods |= 2  # static
    func_decl = node.func_decl
    if func_decl is not None:
      for ann in func_decl.annotations:
        self.visit(ann)
      self._add_span_token(func_decl.name_span, "method", mods)
    super().visit_ImplMemberNode(node)
    if (
      self.current_struct
      and func_decl
      and func_decl.name in self.current_struct.methods
    ):
      method_obj = self.current_struct.methods[func_decl.name]
      method_type = method_obj.method_type
      if isinstance(method_type, FunctionType) and self.doc_text:
        comment_line = node.start_line or func_decl.start_line
        comments = extract_comments_above(self.doc_text, comment_line)
        if comments:
          method_type.comments = comments
      self.node_types[func_decl] = method_type
      method_obj.ast_decl = func_decl
      method_type.ast_decl = func_decl

  def visit_ParameterNode(self, node) -> Any:
    mods = 1
    if not node.is_mutable:
      mods |= 4
    self._add_span_token(node.name_span, "parameter", mods)
    # Only attach ast_decl to the parameter's own local scope symbol, never an
    # outer global.
    cur_scope = self.symbol_table.current_scope
    sym = cur_scope.symbols.get(node.name) if cur_scope is not None else None
    if sym is not None:
      sym.ast_decl = node
      return sym.symbol_type
    return None

  def visit_VarDeclNode(self, node) -> None:
    for ann in node.annotations:
      self.visit(ann)
    mods = 1
    if not node.is_mutable:
      mods |= 4
    if node.binding_spans:
      for info in node.binding_spans:
        self._add_span_token(info.span, "variable", mods)
    else:
      self._add_span_token(node.name_span, "variable", mods)
    super().visit_VarDeclNode(node)
    binding_types = {}
    names = node.names or ([node.name] if node.name else [])
    for b_name in names:
      # Only attach ast_decl to a symbol defined in the current scope so a
      # rejected shadowing declaration never clobbers an enclosing symbol.
      sym = self.symbol_table.lookup_current_scope(b_name)
      if sym is not None:
        binding_types[b_name] = sym.symbol_type
        sym.ast_decl = node
    if binding_types:
      node.binding_types = binding_types
      if node.name in binding_types:
        self.node_types[node] = binding_types[node.name]

  def visit_MoveNode(self, node) -> Any:
    sym = self.symbol_table.lookup(node.name)
    if isinstance(sym, VariableSymbol):
      mods = 0 if sym.is_mutable else 4
      token_type = "parameter" if sym.is_parameter else "variable"
      self._add_span_token(node.name_span, token_type, mods)
    return super().visit_MoveNode(node)

  def visit_AssignmentNode(self, node) -> None:
    super().visit_AssignmentNode(node)
    saved_errors = len(self.errors)
    saved_lsp_errors = len(self.lsp_errors)
    saved_warnings = len(self.warnings)
    saved_lsp_warnings = len(self.lsp_warnings)
    try:
      for target in node.targets:
        self.visit(target)
    finally:
      del self.errors[saved_errors:]
      del self.lsp_errors[saved_lsp_errors:]
      del self.warnings[saved_warnings:]
      del self.lsp_warnings[saved_lsp_warnings:]

  def _record_header_binding_tokens(self, binding) -> None:
    mods = 1 if binding.is_mutable else (1 | 4)
    if binding.binding_spans:
      for info in binding.binding_spans:
        self._add_span_token(info.span, "variable", mods)
        if isinstance(info.val_type, ASTNode):
          self.visit(info.val_type)
    else:
      self._add_span_token(binding.let_name_span, "variable", mods)
      if isinstance(binding.type_node, ASTNode):
        self.visit(binding.type_node)

  def visit_IfNode(self, node) -> None:
    for binding in node.bindings:
      self._record_header_binding_tokens(binding)
    super().visit_IfNode(node)

  def visit_GuardStmtNode(self, node):
    for binding in node.bindings:
      self._record_header_binding_tokens(binding)
    return super().visit_GuardStmtNode(node)

  def visit_ForNode(self, node) -> None:
    mods = 1  # declaration
    if not node.is_mutable:
      mods |= 4  # readonly

    if node.key_var is not None:
      self._add_span_token(node.key_var_span, "variable", mods)
    self._add_span_token(
      node.val_var_span or node.loop_var_span, "variable", mods
    )

    super().visit_ForNode(node)

  def visit_IdentifierNode(self, node) -> None:
    # Variable or symbol reference
    sym = self.symbol_table.lookup(node.name)
    if sym is not None:
      if isinstance(sym, StructSymbol):
        self._add_span_token(node.name_span, "struct")
      elif isinstance(sym, TraitSymbol):
        self._add_span_token(node.name_span, "interface")
      elif isinstance(sym, EnumSymbol):
        self._add_span_token(node.name_span, "enum")
      elif isinstance(sym, FunctionSymbol):
        self._add_span_token(node.name_span, "function")
      elif isinstance(sym, VariableSymbol):
        mods = 0 if sym.is_mutable else 4
        token_type = "parameter" if sym.is_parameter else "variable"
        self._add_span_token(node.name_span, token_type, mods)
    return super().visit_IdentifierNode(node)

  def visit_MemberAccessNode(self, node):
    res = super().visit_MemberAccessNode(node)
    receiver_type = self.node_types.get(node.receiver)
    unwrapped_recv = receiver_type
    if isinstance(unwrapped_recv, OptionalType):
      unwrapped_recv = unwrapped_recv.base_type
    if isinstance(unwrapped_recv, (SharedRefType, RefType)):
      unwrapped_recv = unwrapped_recv.inner_type

    m_res = self.context.get_member(node)
    token_type = "property"
    mods = 0
    if m_res is not None and m_res.is_qualified_ancestor_call:
      token_type = "method"
    elif isinstance(unwrapped_recv, ModuleType) and isinstance(res, StructType):
      token_type = "struct"
    elif isinstance(unwrapped_recv, ModuleType) and isinstance(
      res, FunctionType
    ):
      token_type = "function"
    elif isinstance(unwrapped_recv, EnumType):
      token_type = "enumMember"
      mods |= 4
    elif isinstance(unwrapped_recv, StructType):
      if node.member in unwrapped_recv.methods:
        token_type = "method"
      elif node.member in unwrapped_recv.fields:
        token_type = "property"
        field = unwrapped_recv.fields[node.member]
        if not field.is_mutable:
          mods |= 4
      elif (
        unwrapped_recv.get_static_field(node.member, self.symbol_table)
        is not None
      ):
        token_type = "property"
        mods |= 4
      elif isinstance(res, FunctionType):
        token_type = "method"
    elif isinstance(unwrapped_recv, TraitType):
      if node.member in unwrapped_recv.methods or isinstance(res, FunctionType):
        token_type = "method"
    elif isinstance(res, FunctionType) and not isinstance(
      unwrapped_recv, ModuleType
    ):
      token_type = "method"
    self._add_span_token(node.member_span, token_type, mods)
    return res

  def visit_CallNode(self, node):
    for arg in node.type_args:
      self.visit(arg)
    return super().visit_CallNode(node)

  def visit_StructInitializerNode(self, node):
    # Struct initializer constructor name
    self._add_span_token(node.name_span, "struct")
    for arg in node.type_args:
      self.visit(arg)
    return super().visit_StructInitializerNode(node)

  def visit_BasicTypeNode(self, node):
    # Type reference
    if node.name not in ("int", "float", "bool", "none", "void", "String"):
      resolved = self.symbol_table.lookup_type(node.name)
      if isinstance(resolved, TraitType):
        self._add_span_token(node.name_span, "interface")
      elif isinstance(resolved, EnumType):
        self._add_span_token(node.name_span, "enum")
      elif isinstance(resolved, GenericTypeParameter):
        self._add_span_token(node.name_span, "type")
      else:
        self._add_span_token(node.name_span, "struct")
    else:
      self._add_span_token(node.name_span, "type")

    for arg in node.type_args:  # pragma: no cover
      self.visit(arg)
    return None


def encode_semantic_tokens(
  raw_tokens: list[tuple[int, int, int, str, int]],
  doc_text: str | None = None,
) -> list[int]:
  """Converts absolute token coordinate tuples into delta-encoded LSP format."""
  lines = doc_text.splitlines() if isinstance(doc_text, str) else None

  # 1. Map absolute ANTLR coordinates (1-based lines, 0-based columns) to LSP
  # (0-based lines, UTF-16 cols)
  valid_tokens = []
  for line, col, length, type_str, mods in raw_tokens:
    if (
      line is not None
      and line > 0
      and col is not None
      and col >= 0
      and length is not None
      and length > 0
    ):
      lsp_line = line - 1
      lsp_col = col
      lsp_len = length
      if lines is not None and 0 <= lsp_line < len(lines):
        lsp_col, lsp_len = codepoint_span_to_utf16(lines[lsp_line], col, length)
      if lsp_len > 0:
        valid_tokens.append((lsp_line, lsp_col, lsp_len, type_str, mods))

  # 2. Sort tokens: primary key = line, secondary key = column
  valid_tokens.sort(key=lambda t: (t[0], t[1]))

  # 3. Deduplicate and drop overlapping tokens (LSP requires strictly
  # non-overlapping ranges)
  unique_tokens = []
  last_end: tuple[int, int] | None = None
  for t in valid_tokens:
    t_line, t_col, t_len = t[0], t[1], t[2]
    if last_end is not None and t_line == last_end[0] and t_col < last_end[1]:
      continue
    unique_tokens.append(t)
    last_end = (t_line, t_col + t_len)

  # 4. Generate delta-encoded array
  delta_tokens: list[int] = []
  last_line = 0
  last_col = 0

  for line, col, length, type_str, mods in unique_tokens:
    type_idx = TOKEN_TYPES.index(type_str) if type_str in TOKEN_TYPES else 0
    if line == last_line:
      delta_line = 0
      delta_start = col - last_col
    else:
      delta_line = line - last_line
      delta_start = col

    delta_tokens.extend([delta_line, delta_start, length, type_idx, mods])
    last_line = line
    last_col = col

  return delta_tokens


def find_node_at_position(
  node: ASTNode, line: int, col: int
) -> ASTNode | None:
  """Recursively finds the most specific AST node containing (line, col).

  Line is 1-based, col is 0-based (code-point offset; end_column is exclusive).
  """
  if node.start_line is None or node.end_line is None:
    return None

  # Check if line is within the node's line boundaries
  if node.start_line <= line <= node.end_line:
    # Check column boundary on start line
    if (
      node.start_column is not None
      and line == node.start_line
      and col < node.start_column
    ):
      return None
    # Check exclusive column boundary on end line
    if (
      node.end_column is not None
      and line == node.end_line
      and col >= node.end_column
    ):
      return None

    # Recursively check children for a tighter match
    for f in dataclass_fields(node):
      value = getattr(node, f.name)
      if isinstance(value, ASTNode):
        found = find_node_at_position(value, line, col)
        if found:
          return found
      elif isinstance(value, list):
        for item in value:
          if isinstance(item, ASTNode):
            found = find_node_at_position(item, line, col)
            if found:
              return found

    return node
  return None
