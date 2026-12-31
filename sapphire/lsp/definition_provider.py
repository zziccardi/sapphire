"""LSP Go to Definition provider for Sapphire.

Finds symbol definitions, declaration locations, imported module targets,
and struct/trait members from cursor position.
"""

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from lsprotocol.types import (
  DefinitionParams,
  Location,
  Position,
  Range,
)
from pygls.uris import from_fs_path, to_fs_path

from sapphire.lsp.positions import (
  codepoint_to_utf16,
  get_doc_line,
  utf16_to_codepoint,
)
from sapphire.lsp.semantic_tokens import find_node_at_position
from sapphire.parser.ast import (
  ASTNode,
  BasicTypeNode,
  BlockNode,
  CallNode,
  EnumDeclNode,
  EnumMemberNode,
  ForNode,
  FuncDeclNode,
  GuardStmtNode,
  HeaderBindingNode,
  IdentifierNode,
  IfNode,
  ImplBlockNode,
  ImplMemberNode,
  ImportStmtNode,
  LambdaNode,
  MatchExprNode,
  MemberAccessNode,
  MoveNode,
  ParameterNode,
  ProgramNode,
  StructDeclNode,
  StructFieldNode,
  StructInitializerNode,
  TraitDeclNode,
  TraitMemberNode,
  VarDeclNode,
  WhileNode,
)
from sapphire.semantics.module_resolver import (
  resolve_module_path as sem_resolve_module_path,
)
from sapphire.semantics.symbol_table import (
  EnumType,
  ModuleSymbol,
  ModuleType,
  OptionalType,
  RefType,
  SharedRefType,
  StructMethod,
  StructType,
  Symbol,
  TraitType,
  Type,
)


def resolve_module_path(
  doc_uri: str, mod_path: str, workspace_root: str | None = None
) -> str | None:
  """Resolves a dot-separated Sapphire import path to an absolute file path on
  disk.
  """
  doc_path = to_fs_path(doc_uri) if doc_uri.startswith("file://") else doc_uri
  res = sem_resolve_module_path(mod_path, source_file_path=doc_path)
  if res and Path(res).is_file():
    return res

  doc_dir = str(Path(doc_path).parent) if doc_path else ""

  rel_parts = mod_path.split(".")
  candidates = [
    Path(*rel_parts).with_suffix(".sp"),
    Path(*rel_parts, "mod.sp"),
    Path(*rel_parts, "index.sp"),
  ]

  search_dirs = [doc_dir]
  if workspace_root:
    ws_path = (
      to_fs_path(workspace_root)
      if workspace_root.startswith("file://")
      else workspace_root
    )
    if ws_path and ws_path not in search_dirs:
      search_dirs.append(ws_path)

  for base in search_dirs:
    if not base:
      continue
    for cand in candidates:
      target = Path(base) / cand
      if target.is_file():
        return str(target.resolve())

  return None


def _line_in_node_span(node: ASTNode, line: int) -> bool:
  """Returns True if 1-based *line* lies within *node*'s [start_line, end_line].
  """
  s_start = node.start_line
  s_end = node.end_line
  if s_start is not None and line < s_start:
    return False
  return not (s_end is not None and line > s_end)


def _find_decl_in_expr(node: Any, name: str, line: int) -> ASTNode | None:
  """Searches enclosing match arms and lambda parameters/bodies for *name*."""
  if not isinstance(node, ASTNode) or not _line_in_node_span(node, line):
    return None
  if isinstance(node, MatchExprNode):
    for case in node.cases:
      body = case.body
      if isinstance(body, BlockNode) and _line_in_node_span(body, line):
        nested = _find_decl_in_stmts(body.statements, name, line)
        if nested is not None:
          return nested
      else:
        nested = _find_decl_in_expr(body, name, line)
        if nested is not None:
          return nested
    return _find_decl_in_expr(node.subject, name, line)
  if isinstance(node, LambdaNode):
    body = node.body
    if isinstance(body, BlockNode) and _line_in_node_span(body, line):
      nested = _find_decl_in_stmts(body.statements, name, line)
      if nested is not None:
        return nested
    else:
      nested = _find_decl_in_expr(body, name, line)
      if nested is not None:
        return nested
    for p in node.parameters:
      if p.name == name:
        return p
    return None
  if isinstance(node, BlockNode):
    return _find_decl_in_stmts(node.statements, name, line)
  for _, val in node.iter_fields():
    if isinstance(val, ASTNode):
      res = _find_decl_in_expr(val, name, line)
      if res is not None:
        return res
    elif isinstance(val, list):
      for item in val:
        res = _find_decl_in_expr(item, name, line)
        if res is not None:
          return res
  return None


def _find_decl_in_stmts(
  stmts: Sequence[ASTNode], name: str, line: int
) -> ASTNode | None:
  """Searches statements (including containing nested blocks) for local decl."""
  found_in_block: ASTNode | None = None
  for stmt in stmts:
    st_start = stmt.start_line
    if st_start is not None and st_start > line:
      continue
    if isinstance(stmt, VarDeclNode):
      if _line_in_node_span(stmt, line):
        for expr in stmt.exprs:
          nested_expr = _find_decl_in_expr(expr, name, line)
          if nested_expr is not None:
            return nested_expr
      if stmt.name == name or name in stmt.names:
        found_in_block = stmt
    elif isinstance(stmt, GuardStmtNode):
      else_block = stmt.else_block
      if else_block is not None and _line_in_node_span(else_block, line):
        nested_found = _find_decl_in_stmts(else_block.statements, name, line)
        if nested_found is not None:
          return nested_found
        # Only skip guard bindings once strictly past the guard header line,
        # because `guard let x ?= ...; let y ?= x else {` shares start_line.
        if else_block.start_line is not None and line > else_block.start_line:
          continue
      for b in stmt.bindings:
        b_names = b.let_names or ([b.let_name] if b.let_name else [])
        if name in b_names:
          found_in_block = b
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
        nested_found = _find_decl_in_stmts(else_stmts, name, line)
        if nested_found is not None:
          return nested_found
      else:
        if then_block is not None and _line_in_node_span(then_block, line):
          nested_found = _find_decl_in_stmts(then_block.statements, name, line)
          if nested_found is not None:
            return nested_found
        for b in stmt.bindings:
          b_names = b.let_names or ([b.let_name] if b.let_name else [])
          if name in b_names:
            return b
    elif isinstance(stmt, ForNode):
      if not _line_in_node_span(stmt, line):
        continue
      if stmt.block is not None and _line_in_node_span(stmt.block, line):
        nested_found = _find_decl_in_stmts(stmt.block.statements, name, line)
        if nested_found is not None:
          return nested_found
      if (
        stmt.key_var == name
        or stmt.val_var == name
        or stmt.loop_var == name
      ):
        return stmt
    elif isinstance(stmt, (WhileNode, BlockNode)):
      if not _line_in_node_span(stmt, line):
        continue
      nested = (
        stmt.statements
        if isinstance(stmt, BlockNode)
        else (stmt.block.statements if stmt.block is not None else [])
      )
      nested_found = _find_decl_in_stmts(nested, name, line)
      if nested_found is not None:
        return nested_found
    elif _line_in_node_span(stmt, line):
      nested_expr = _find_decl_in_expr(stmt, name, line)
      if nested_expr is not None:
        return nested_expr
  return found_in_block


def find_local_decl(ast: Any, name: str, line: int) -> ASTNode | None:
  """Finds local variable or parameter declaration in AST containing line."""
  declarations = ast.declarations if isinstance(ast, ProgramNode) else []
  top_level_match: ASTNode | None = None
  for decl in declarations:
    if isinstance(decl, FuncDeclNode):
      s_start = decl.start_line
      s_end = decl.end_line
      if (
        s_start is not None
        and s_start <= line
        and (s_end is None or line <= s_end)
      ):
        stmts = decl.body.statements if decl.body is not None else []
        found = _find_decl_in_stmts(stmts, name, line)
        if found:
          return found
        for p in decl.parameters:
          if p.name == name:
            return p
    elif isinstance(decl, ImplBlockNode):
      for member in decl.members:
        func_decl = member.func_decl
        if func_decl is not None:
          f_start = func_decl.start_line
          f_end = func_decl.end_line
          if (
            f_start is not None
            and f_start <= line
            and (f_end is None or line <= f_end)
          ):
            stmts = (
              func_decl.body.statements if func_decl.body is not None else []
            )
            found = _find_decl_in_stmts(stmts, name, line)
            if found:
              return found
            for p in func_decl.parameters:
              if p.name == name:
                return p  # pragma: no cover
    elif (
      isinstance(decl, VarDeclNode)
      and top_level_match is None
      and (decl.name == name or name in decl.names)
    ):
      top_level_match = decl  # pragma: no cover
  return top_level_match


def _decl_name(node: ASTNode) -> str | None:
  """Returns the declared name of a declaration/member AST node, if any."""
  if isinstance(
    node,
    (
      FuncDeclNode,
      StructDeclNode,
      EnumDeclNode,
      TraitDeclNode,
      StructFieldNode,
      EnumMemberNode,
      TraitMemberNode,
      VarDeclNode,
      ParameterNode,
    ),
  ):
    return node.name
  return None


class DefinitionProvider:
  """Resolves Go to Definition locations for Sapphire AST nodes."""

  @classmethod
  def _extract_decl_ast(cls, sym: Symbol | Type | None) -> ASTNode | None:
    """Extracts the underlying AST declaration node from a symbol or type."""
    if sym is None:
      return None
    if isinstance(sym, Symbol):
      if sym.ast_decl is not None:
        return sym.ast_decl
      if sym.symbol_type is not None and sym.symbol_type.ast_decl is not None:
        return sym.symbol_type.ast_decl
      return None
    if isinstance(sym, Type):
      return sym.ast_decl
    return None

  @classmethod
  def _resolve_module_export_ast(
    cls, ls: Any, mod_sym: ModuleSymbol, member_name: str
  ) -> ASTNode | None:
    """Resolves an exported symbol from a ModuleSymbol, falling back to cached
    symbol tables.
    """
    target_sym = mod_sym.lookup_export(member_name)
    target_ast = cls._extract_decl_ast(target_sym)

    mod_file_path = mod_sym.file_path
    if mod_file_path:
      mod_uri = from_fs_path(str(Path(mod_file_path).resolve()))
      if (
        not target_ast and mod_uri in ls.symbol_table_cache
      ):  # pragma: no cover
        sub_sym_table = ls.symbol_table_cache[mod_uri]
        exp_sym = sub_sym_table.lookup(
          member_name
        ) or sub_sym_table.lookup_type(member_name)
        target_ast = cls._extract_decl_ast(exp_sym)
      if target_ast is not None and not getattr(target_ast, "file_uri", None):
        target_ast.file_uri = mod_uri
    return target_ast

  @classmethod
  def _resolve_member_definition(
    cls, ls: Any, node: MemberAccessNode, sym_table: Any, node_types: Any
  ) -> ASTNode | None:
    """Resolves Go to Definition for a MemberAccessNode (module, field, method,
    enum).
    """
    target_ast: ASTNode | None = None
    receiver_type = node_types.get(node.receiver)
    if isinstance(node.receiver, IdentifierNode) and (
      receiver_type is None or isinstance(receiver_type, ModuleType)
    ):
      sym = sym_table.lookup(node.receiver.name)
      if isinstance(sym, ModuleSymbol):
        target_ast = cls._resolve_module_export_ast(ls, sym, node.member)
    if (
      not target_ast
      and not receiver_type
      and isinstance(node.receiver, IdentifierNode)
    ):  # pragma: no cover
      sym = sym_table.lookup(node.receiver.name)
      if sym is not None:  # pragma: no cover
        receiver_type = sym.symbol_type
      if not receiver_type:  # pragma: no cover
        receiver_type = sym_table.lookup_type(node.receiver.name)

    if not receiver_type:
      return target_ast

    if isinstance(receiver_type, OptionalType):
      receiver_type = receiver_type.base_type
    if isinstance(receiver_type, (SharedRefType, RefType)):
      receiver_type = receiver_type.inner_type

    if (
      isinstance(receiver_type, StructType)
      and isinstance(receiver_type.ast_decl, StructDeclNode)
    ):
      for field in receiver_type.ast_decl.fields:
        if field.name == node.member:
          target_ast = field
          break

    # Fall back to inherited parent struct fields transitively when not found on
    # child.
    if (
      not target_ast
      and isinstance(receiver_type, StructType)
      and receiver_type.parent_names
    ):
      visited_parents: set[str] = set()
      queue = list(receiver_type.parent_names)
      while queue and not target_ast:
        p_name = queue.pop(0)
        if p_name in visited_parents:
          continue
        visited_parents.add(p_name)
        p_type = sym_table.lookup_type(p_name)
        if isinstance(p_type, StructType):
          if isinstance(p_type.ast_decl, StructDeclNode):
            for field in p_type.ast_decl.fields:
              if field.name == node.member:
                target_ast = field
                break
          if not target_ast and p_type.parent_names:
            queue.extend(p_type.parent_names)

    if not target_ast and isinstance(receiver_type, (StructType, TraitType)):
      method = (
        receiver_type.get_method(node.member, sym_table)
        if isinstance(receiver_type, StructType)
        else receiver_type.methods.get(node.member)
      )
      if isinstance(method, StructMethod) and method.ast_decl is not None:
        target_ast = method.ast_decl

    if not target_ast and isinstance(receiver_type, (EnumType, TraitType)):
      ast_decl = receiver_type.ast_decl
      if isinstance(ast_decl, (EnumDeclNode, TraitDeclNode)):
        for member in ast_decl.members:
          if member.name == node.member:
            target_ast = member
            break

    return target_ast

  @classmethod
  def _extract_node_range(
    cls,
    target_ast: ASTNode,
    node: ASTNode,
    line: int | None = None,
    col: int | None = None,
  ) -> Range | None:
    """Computes the LSP Range (code-point offsets) for a target AST declaration
    or
    binding.
    """
    target_decl: ASTNode = (
      target_ast.func_decl
      if isinstance(target_ast, ImplMemberNode)
      else target_ast
    )
    span = target_decl.name_span

    if isinstance(target_decl, (HeaderBindingNode, VarDeclNode)):
      binding_spans = target_decl.binding_spans
      matched_info = None
      if binding_spans:
        if isinstance(node, (IdentifierNode, MoveNode)):
          matched_info = next(
            (info for info in binding_spans if info.name == node.name),
            None,
          )
        elif node is target_decl and line is not None and col is not None:
          matched_info = next(
            (info for info in binding_spans if info.span.contains(line, col)),
            None,
          )
        if matched_info is None:
          matched_info = binding_spans[0]
      if matched_info is not None:
        span = matched_info.span
      elif isinstance(target_decl, HeaderBindingNode):
        span = target_decl.let_name_span
    elif isinstance(target_decl, ForNode) and isinstance(
      node, (IdentifierNode, MoveNode)
    ):
      if node.name == target_decl.key_var:
        span = target_decl.key_var_span or span
      else:
        span = target_decl.val_var_span or target_decl.loop_var_span or span

    if (
      span is not None
      and span.line is not None
      and span.column is not None
      and span.length is not None
    ):
      return Range(
        start=Position(line=span.line - 1, character=span.column),
        end=Position(line=span.line - 1, character=span.column + span.length),
      )
    if target_ast.start_line is not None:
      s_line = target_ast.start_line - 1
      s_col = target_ast.start_column or 0
      e_line = (target_ast.end_line - 1) if target_ast.end_line else s_line
      e_col = (
        target_ast.end_column
        if target_ast.end_column is not None
        else s_col + 1
      )
      return Range(
        start=Position(line=s_line, character=s_col),
        end=Position(line=e_line, character=e_col),
      )
    return None  # pragma: no cover

  @classmethod
  def _locate_in_ast_cache(
    cls, ls: Any, target_decl: ASTNode
  ) -> tuple[str, Range] | None:
    """Searches cached ASTs when `target_ast.file_uri` is not directly
    populated.
    """
    target_name = _decl_name(target_decl)

    def _search_ast(ast_node: Any, match_by_name: bool) -> ASTNode | None:
      declarations = (
        ast_node.declarations if isinstance(ast_node, ProgramNode) else []
      )
      for c_decl in declarations:
        if c_decl is target_decl or (
          match_by_name
          and type(c_decl) is type(target_decl)
          and target_name
          and _decl_name(c_decl) == target_name
        ):  # pragma: no cover
          return c_decl
        if isinstance(c_decl, (TraitDeclNode, EnumDeclNode)):
          for m in c_decl.members:
            if m is target_decl or (
              match_by_name
              and type(m) is type(target_decl)
              and target_name
              and m.name == target_name
            ):
              return m
        elif isinstance(c_decl, StructDeclNode):
          for f in c_decl.fields:
            if f is target_decl or (
              match_by_name
              and type(f) is type(target_decl)
              and target_name
              and f.name == target_name
            ):
              return f
        elif isinstance(c_decl, ImplBlockNode):
          for m in c_decl.members:
            fn = m.func_decl
            if fn is target_decl or (
              match_by_name
              and type(fn) is type(target_decl)
              and target_name
              and fn.name == target_name
            ):  # pragma: no cover
              return fn
      return None

    # Pass 1: exact AST node identity across all cached files.
    for c_uri, c_ast in ls.ast_cache.items():
      matched_node = _search_ast(c_ast, match_by_name=False)
      if matched_node is not None:
        target_uri = (
          c_ast.file_uri
          if isinstance(c_ast, ASTNode) and c_ast.file_uri
          else c_uri
        )
        matched_range = cls._extract_node_range(matched_node, matched_node)
        if matched_range is not None:
          return target_uri, matched_range

    # Pass 2: fallback to same-type name match only if identity wasn't found.
    if not target_name:
      return None
    for c_uri, c_ast in ls.ast_cache.items():
      matched_node = _search_ast(c_ast, match_by_name=True)
      if not matched_node:
        continue
      target_uri = (
        c_ast.file_uri
        if isinstance(c_ast, ASTNode) and c_ast.file_uri
        else c_uri
      )
      matched_range = cls._extract_node_range(matched_node, matched_node)
      if matched_range is not None:
        return target_uri, matched_range
    return None

  @staticmethod
  def _range_to_utf16(ls: Any, target_uri: str, loc_range: Range) -> Range:
    """Converts code-point character offsets in *loc_range* to LSP UTF-16
    offsets.
    """
    start_line_text = get_doc_line(ls, target_uri, loc_range.start.line + 1)
    end_line_text = (
      start_line_text
      if loc_range.end.line == loc_range.start.line
      else get_doc_line(ls, target_uri, loc_range.end.line + 1)
    )
    start_char = (
      codepoint_to_utf16(start_line_text, loc_range.start.character)
      if start_line_text is not None
      else loc_range.start.character
    )
    end_char = (
      codepoint_to_utf16(end_line_text, loc_range.end.character)
      if end_line_text is not None
      else loc_range.end.character
    )
    return Range(
      start=Position(line=loc_range.start.line, character=start_char),
      end=Position(line=loc_range.end.line, character=end_char),
    )

  @staticmethod
  def _resolve_import_location(
    ls: Any, uri: str, node: ImportStmtNode, line: int, col: int
  ) -> Location | None:
    """Resolves Go-to-Definition on an `import` path to the target file."""
    p_span = node.path_span
    path_line = p_span.line if p_span is not None else node.start_line
    path_col = p_span.column if p_span is not None else node.start_column
    path_len = p_span.length if p_span is not None else node.length
    if not (
      path_line is not None
      and path_col is not None
      and path_len is not None
      and path_line == line
      and path_col <= col < path_col + path_len
    ):
      return None
    ws_root = (
      getattr(ls.workspace, "root_uri", None)
      if ls.workspace is not None
      else None
    )
    target_fs = resolve_module_path(uri, node.path, ws_root)
    if not target_fs:
      return None
    target_uri = from_fs_path(str(Path(target_fs).resolve()))
    if not target_uri:
      return None
    return Location(
      uri=target_uri,
      range=Range(
        start=Position(line=0, character=0),
        end=Position(line=0, character=0),
      ),
    )

  @classmethod
  def _resolve_named_type_ast(
    cls, ls: Any, sym_table: Any, type_name: str
  ) -> ASTNode | None:
    """Resolves a possibly module-qualified type name to its declaring AST."""
    if "." in type_name:
      mod_name, export_name = type_name.split(".", 1)
      sym = sym_table.lookup(mod_name)
      if isinstance(sym, ModuleSymbol):
        target = cls._resolve_module_export_ast(ls, sym, export_name)
        if target is not None:
          return target
    type_obj = sym_table.lookup_type(type_name)
    if type_obj is not None and type_obj.ast_decl is not None:
      return type_obj.ast_decl
    return None

  @classmethod
  def _resolve_identifier_definition(
    cls, ast: Any, sym_table: Any, name: str, line: int
  ) -> Location | ASTNode | None:
    """Resolves an identifier/move node to a local decl, module file, or AST."""
    # Resolve local declarations (parameters, let/var, unwrap/loop bindings)
    # before globals so shadowing locals jump to their enclosing declaration.
    target_ast = find_local_decl(ast, name, line)
    if target_ast is not None:
      return target_ast
    sym = sym_table.lookup(name)
    if isinstance(sym, ModuleSymbol) and sym.file_path:
      mod_uri = from_fs_path(str(Path(sym.file_path).resolve()))
      if mod_uri:
        return Location(
          uri=mod_uri,
          range=Range(
            start=Position(line=0, character=0),
            end=Position(line=0, character=0),
          ),
        )
    target_ast = cls._extract_decl_ast(sym)
    if target_ast is not None:
      return target_ast
    type_obj = sym_table.lookup_type(name)
    if type_obj is not None and type_obj.ast_decl is not None:
      return type_obj.ast_decl  # pragma: no cover
    return None

  @classmethod
  def provide_definition(
    cls,
    ls: Any,
    params: DefinitionParams,
    find_node_fn: Any | None = None,
  ) -> Location | None:
    """Triggered when user requests Go to Definition."""
    uri = params.text_document.uri
    if uri not in ls.ast_cache or uri not in ls.symbol_table_cache:
      return None

    ast = ls.ast_cache[uri]
    sym_table = ls.symbol_table_cache[uri]
    node_types = ls.node_types_cache.get(uri, {})

    line = params.position.line + 1
    line_text = get_doc_line(ls, uri, line)
    col = (
      utf16_to_codepoint(line_text, params.position.character)
      if line_text is not None
      else params.position.character
    )

    if find_node_fn is None:
      find_node_fn = find_node_at_position
    node = find_node_fn(ast, line, col)
    if not node:
      return None

    if isinstance(node, CallNode):  # pragma: no cover
      node = node.callee

    target_ast: ASTNode | None = None
    match node:
      case ImportStmtNode():
        loc = cls._resolve_import_location(ls, uri, node, line, col)
        if loc is not None:
          return loc
      case IdentifierNode(name=name) | MoveNode(name=name):
        resolved = cls._resolve_identifier_definition(
          ast, sym_table, name, line
        )
        if isinstance(resolved, Location):
          return resolved
        target_ast = resolved
      case StructInitializerNode(struct_name=s_name):
        target_ast = cls._resolve_named_type_ast(ls, sym_table, s_name)
      case MemberAccessNode():
        target_ast = cls._resolve_member_definition(
          ls, node, sym_table, node_types
        )
      case BasicTypeNode(name=t_name):
        target_ast = cls._resolve_named_type_ast(ls, sym_table, t_name)
      case StructDeclNode():
        for info in node.parent_spans:
          if info.span.contains(line, col):
            parent_type = sym_table.lookup_type(info.name)
            if parent_type is not None and parent_type.ast_decl is not None:
              target_ast = parent_type.ast_decl
              break
        if not target_ast:
          target_ast = node
      case ImplBlockNode():
        t_span = node.trait_name_span
        if (
          node.trait_name and t_span is not None and t_span.contains(line, col)
        ):
          trait_type = sym_table.lookup_type(node.trait_name)
          if trait_type is not None and trait_type.ast_decl is not None:
            target_ast = trait_type.ast_decl
        if not target_ast:
          struct_type = sym_table.lookup_type(node.struct_name)
          if struct_type is not None and struct_type.ast_decl is not None:
            target_ast = struct_type.ast_decl
      case (
        FuncDeclNode()
        | VarDeclNode()
        | HeaderBindingNode()
        | ParameterNode()
        | EnumDeclNode()
        | EnumMemberNode()
        | TraitDeclNode()
        | StructFieldNode()
      ):
        target_ast = node

    if not target_ast:  # pragma: no cover
      return None

    loc_range = cls._extract_node_range(target_ast, node, line=line, col=col)
    if loc_range is None:  # pragma: no cover
      return None

    target_uri = target_ast.file_uri
    if not target_uri:
      target_decl: ASTNode = (
        target_ast.func_decl
        if isinstance(target_ast, ImplMemberNode)
        else target_ast
      )
      cached = cls._locate_in_ast_cache(ls, target_decl)
      if cached:
        target_uri, loc_range = cached
    if not target_uri:
      target_uri = uri

    loc_range = cls._range_to_utf16(ls, target_uri, loc_range)
    return Location(uri=target_uri, range=loc_range)
