"""LSP Rename Symbol (`prepareRename` and `rename`) provider for Sapphire."""

from __future__ import annotations

import contextlib
import re
from pathlib import Path
from typing import Any

from lsprotocol.types import (
  Position,
  PrepareRenameParams,
  PrepareRenamePlaceholder,
  Range,
  RenameParams,
  TextEdit,
  WorkspaceEdit,
)
from pygls.exceptions import JsonRpcInvalidParams
from pygls.uris import from_fs_path, to_fs_path

from sapphire.lsp.positions import (
  codepoint_span_to_utf16,
  get_doc_line,
)
from sapphire.lsp.reference_collector import (
  LOCAL_ONLY_KINDS,
  collect_references_in_doc,
  find_enclosing_callable,
)
from sapphire.lsp.semantic_tokens import SemanticTokensTypeChecker
from sapphire.lsp.symbol_resolver import (
  BUILTIN_TYPE_NAMES,
  RESERVED_SPECIAL_NAMES,
  SAPPHIRE_KEYWORDS,
  SymbolKind,
  SymbolTarget,
  resolve_symbol_at_position,
)
from sapphire.lsp.symbol_target import workspace_root_paths
from sapphire.lsp.workspace_store import iter_workspace_sp_paths, normalize_uri
from sapphire.parser.ast import (
  ASTNode,
  BlockNode,
  EnumDeclNode,
  ForNode,
  FuncDeclNode,
  GuardStmtNode,
  HeaderBindingNode,
  IfNode,
  LambdaNode,
  ProgramNode,
  SourceSpan,
  StructDeclNode,
  TraitDeclNode,
  TraitMemberNode,
  VarDeclNode,
)
from sapphire.parser.ast_builder import ASTBuilder
from sapphire.parser.ast_walker import iter_child_nodes
from sapphire.parser.parse_utils import parse_source
from sapphire.semantics.symbol_table import StructType

_IDENTIFIER_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")
_MAX_SCAN_FILE_BYTES = 1_048_576


def validate_new_name(new_name: str) -> None:
  """Validates a requested rename target identifier.

  Raises `JsonRpcInvalidParams` with a human-readable message if *new_name* is
  not a legal, non-reserved Sapphire identifier.
  """
  if not new_name or not _IDENTIFIER_RE.match(new_name):
    raise JsonRpcInvalidParams(
      f"Cannot rename to '{new_name}': not a valid Sapphire identifier."
    )
  if new_name in SAPPHIRE_KEYWORDS:
    raise JsonRpcInvalidParams(
      f"Cannot rename to '{new_name}': reserved Sapphire keyword."
    )
  if new_name in RESERVED_SPECIAL_NAMES:
    raise JsonRpcInvalidParams(
      f"Cannot rename to '{new_name}': reserved special identifier."
    )
  if new_name in BUILTIN_TYPE_NAMES:
    raise JsonRpcInvalidParams(
      f"Cannot rename to '{new_name}': reserved built-in type name."
    )


def span_to_utf16_range(
  span: SourceSpan, line_text: str | None
) -> Range | None:
  """Converts a single-line code-point `SourceSpan` to an LSP UTF-16 `Range`."""
  if (
    span.start_line is None
    or span.start_column is None
    or span.length is None
    or span.start_line <= 0
    or span.length <= 0
  ):
    return None
  lsp_line = span.start_line - 1
  if line_text is not None:
    start_u16, len_u16 = codepoint_span_to_utf16(
      line_text, span.start_column, span.length
    )
  else:
    start_u16, len_u16 = span.start_column, span.length
  return Range(
    start=Position(line=lsp_line, character=start_u16),
    end=Position(line=lsp_line, character=start_u16 + len_u16),
  )


def _get_doc_lines(ls: Any, uri: str) -> list[str] | None:
  """Returns current lines for *uri*, preferring open buffers over disk."""
  workspace = getattr(ls, "workspace", None)
  if workspace is not None and ls.store.is_open(uri):
    try:
      doc = workspace.get_text_document(uri)
      source = getattr(doc, "source", None)
      if isinstance(source, str):
        return source.splitlines()
    except Exception:  # pragma: no cover
      pass
  if uri.startswith("file://"):
    fs_path = to_fs_path(uri)
    if fs_path and Path(fs_path).is_file():
      try:
        return Path(fs_path).read_text(encoding="utf-8").splitlines()
      except OSError:  # pragma: no cover
        return None
  return None


def _build_verified_edits(
  spans: list[SourceSpan],
  lines: list[str] | None,
  old_name: str,
  new_name: str,
) -> list[TextEdit]:
  """Deduplicates, verifies exact source slice, and converts spans to UTF-16."""
  unique_spans: list[tuple[int, int, int, SourceSpan]] = []
  seen: set[tuple[int, int, int]] = set()
  for span in spans:
    if (
      span.start_line is None
      or span.start_column is None
      or span.length is None
      or span.start_line <= 0
      or span.length <= 0
    ):
      continue
    key = (span.start_line, span.start_column, span.length)
    if key in seen:
      continue
    # Guard against stale AST spans by confirming the live source slice matches
    # the symbol's current identifier before emitting an edit.
    if lines is not None:
      line_idx = span.start_line - 1
      if not (0 <= line_idx < len(lines)):
        continue
      line_text = lines[line_idx]
      actual = line_text[span.start_column : span.start_column + span.length]
      if actual != old_name:
        continue
    seen.add(key)
    unique_spans.append((*key, span))

  unique_spans.sort(key=lambda item: (item[0], item[1]))
  edits: list[TextEdit] = []
  last_end: tuple[int, int] | None = None
  for start_line, start_col, length, span in unique_spans:
    if (
      last_end is not None
      and start_line == last_end[0]
      and start_col < last_end[1]
    ):
      continue
    line_text = (
      lines[start_line - 1]
      if lines is not None and 0 <= start_line - 1 < len(lines)
      else None
    )
    utf16_range = span_to_utf16_range(span, line_text)
    if utf16_range is not None:
      edits.append(TextEdit(range=utf16_range, new_text=new_name))
      last_end = (start_line, start_col + length)
  return edits


def _collect_block_bound_names(stmts: list[Any]) -> set[str]:
  """Returns names bound directly in *stmts* (same block, excluding nested)."""
  bound: set[str] = set()
  for stmt in stmts:
    if isinstance(stmt, VarDeclNode):
      bound.update(stmt.names)
    elif isinstance(stmt, GuardStmtNode):
      for b in stmt.bindings:
        bound.update(b.let_names or ([b.let_name] if b.let_name else []))
  return bound


def _find_containing_stmts(
  stmts: list[Any], target_decl: ASTNode
) -> list[Any] | None:
  """Finds the statement list directly containing *target_decl*."""
  for stmt in stmts:
    if stmt is target_decl:
      return stmts
    if isinstance(stmt, GuardStmtNode) and any(
      b is target_decl for b in stmt.bindings
    ):
      return stmts
    for child in iter_child_nodes(stmt):
      if isinstance(child, BlockNode):
        found = _find_containing_stmts(child.statements, target_decl)
        if found is not None:
          return found
      elif isinstance(child, IfNode | GuardStmtNode | ForNode | LambdaNode):
        sub_blocks = [
          sub for sub in iter_child_nodes(child) if isinstance(sub, BlockNode)
        ]
        for blk in sub_blocks:
          found = _find_containing_stmts(blk.statements, target_decl)
          if found is not None:
            return found
  return None


def _check_local_collision(
  ast: ProgramNode, target: SymbolTarget, new_name: str
) -> None:
  """Raises `JsonRpcInvalidParams` on direct same-scope local/param collision.
  """
  if target.kind == SymbolKind.LAMBDA_PARAM and isinstance(
    target.owner_decl, LambdaNode
  ):
    if any(p.name == new_name for p in target.owner_decl.parameters):
      raise JsonRpcInvalidParams(
        f"Cannot rename '{target.name}' to '{new_name}': "
        "a parameter with that name already exists in this lambda."
      )
    return

  owner_fn = (
    target.owner_decl
    if isinstance(target.owner_decl, FuncDeclNode | TraitMemberNode)
    else find_enclosing_callable(ast, target.decl_node)
  )
  if owner_fn is None:
    return

  if target.kind == SymbolKind.PARAMETER:
    if any(p.name == new_name for p in owner_fn.parameters):
      raise JsonRpcInvalidParams(
        f"Cannot rename '{target.name}' to '{new_name}': "
        "a parameter with that name already exists."
      )
    if owner_fn.body is not None and new_name in _collect_block_bound_names(
      owner_fn.body.statements
    ):
      raise JsonRpcInvalidParams(
        f"Cannot rename '{target.name}' to '{new_name}': "
        "a local variable with that name already exists in this function."
      )
    return

  # LOCAL_VAR: check sibling bindings on the same node and same statement block.
  decl = target.decl_node
  if isinstance(decl, ForNode) and new_name in (
    decl.key_var,
    decl.val_var,
    decl.loop_var,
  ):
    raise JsonRpcInvalidParams(
      f"Cannot rename '{target.name}' to '{new_name}': "
      "loop variable already exists in this 'for' statement."
    )
  if isinstance(decl, HeaderBindingNode) and new_name in decl.let_names:
    raise JsonRpcInvalidParams(
      f"Cannot rename '{target.name}' to '{new_name}': "
      "binding already exists in this header."
    )
  if owner_fn.body is not None:
    stmts = _find_containing_stmts(owner_fn.body.statements, decl)
    if stmts is not None:
      if new_name in _collect_block_bound_names(stmts):
        raise JsonRpcInvalidParams(
          f"Cannot rename '{target.name}' to '{new_name}': "
          "a variable with that name already exists in this scope."
        )
      if stmts is owner_fn.body.statements and any(
        p.name == new_name for p in owner_fn.parameters
      ):
        raise JsonRpcInvalidParams(
          f"Cannot rename '{target.name}' to '{new_name}': "
          "a parameter with that name already exists in this function."
        )


def _top_level_names(ast: ProgramNode) -> set[str]:
  names: set[str] = set()
  for imp in ast.imports:
    names.add(imp.alias or imp.path.split(".")[-1])
  for decl in ast.declarations:
    if isinstance(decl, VarDeclNode):
      names.update(decl.names)
    elif isinstance(
      decl, FuncDeclNode | StructDeclNode | EnumDeclNode | TraitDeclNode
    ):
      names.add(decl.name)
  return names


def _check_member_collision(
  sym_table: Any, target: SymbolTarget, new_name: str
) -> None:
  """Checks field, method, trait-member, and enum-member name collisions."""
  kind = target.kind
  if kind in (SymbolKind.STRUCT_FIELD, SymbolKind.STRUCT_METHOD):
    # Check AST fields on generic StructDeclNodes as well as resolved
    # StructType fields/methods, because un-instantiated generics do not
    # populate `StructType.fields`.
    if isinstance(target.owner_decl, StructDeclNode) and any(
      f.name == new_name for f in target.owner_decl.fields
    ):
      raise JsonRpcInvalidParams(
        f"Cannot rename '{target.name}' to '{new_name}': "
        f"struct '{target.owner_decl.name}' already defines '{new_name}'."
      )
    st = (
      sym_table.lookup_type(target.owner_name)
      if sym_table is not None and target.owner_name
      else None
    )
    if isinstance(st, StructType) and (
      new_name in st.fields
      or new_name in st.methods
      or st.get_static_field(new_name, sym_table) is not None
    ):
      raise JsonRpcInvalidParams(
        f"Cannot rename '{target.name}' to '{new_name}': "
        f"struct '{st.name}' already defines member '{new_name}'."
      )
    return

  if kind == SymbolKind.TRAIT_METHOD and isinstance(
    target.owner_decl, TraitDeclNode
  ):
    if any(m.name == new_name for m in target.owner_decl.members):
      raise JsonRpcInvalidParams(
        f"Cannot rename '{target.name}' to '{new_name}': "
        f"trait '{target.owner_decl.name}' already defines '{new_name}'."
      )
    return

  if kind == SymbolKind.ENUM_MEMBER and isinstance(
    target.owner_decl, EnumDeclNode
  ) and any(m.name == new_name for m in target.owner_decl.members):
    raise JsonRpcInvalidParams(
      f"Cannot rename '{target.name}' to '{new_name}': "
      f"enum '{target.owner_decl.name}' already defines '{new_name}'."
    )


def check_rename_collisions(
  ls: Any, target: SymbolTarget, new_name: str
) -> None:
  """Raises `JsonRpcInvalidParams` if *new_name* collides in *target*'s scope.
  """
  ast = ls.ast_cache.get(target.defining_uri)
  sym_table = ls.symbol_table_cache.get(target.defining_uri)
  if ast is None:
    return

  # Dispatch by symbol category so each scope checks only same-scope siblings.
  kind = target.kind
  if kind in (
    SymbolKind.LOCAL_VAR,
    SymbolKind.LAMBDA_PARAM,
    SymbolKind.PARAMETER,
  ):
    _check_local_collision(ast, target, new_name)
    return
  if kind == SymbolKind.TYPE_PARAM:
    if new_name in getattr(target.owner_decl, "type_params", ()):
      raise JsonRpcInvalidParams(
        f"Cannot rename '{target.name}' to '{new_name}': "
        "generic type parameter already exists."
      )
    return
  if kind in (
    SymbolKind.IMPORT_ALIAS,
    SymbolKind.GLOBAL_VAR,
    SymbolKind.FUNCTION,
    SymbolKind.STRUCT,
    SymbolKind.ENUM,
    SymbolKind.TRAIT,
  ):
    if new_name in _top_level_names(ast):
      raise JsonRpcInvalidParams(
        f"Cannot rename '{target.name}' to '{new_name}': "
        "a top-level symbol with that name already exists in this module."
      )
    return
  if kind == SymbolKind.EXPORT_ALIAS:
    if ast.export_block is not None and any(
      s.exported_name == new_name for s in ast.export_block.specifiers
    ):
      raise JsonRpcInvalidParams(
        f"Cannot rename '{target.name}' to '{new_name}': "
        "an export with that name already exists."
      )
    return
  _check_member_collision(sym_table, target, new_name)


class RenameProvider:
  """Provides `textDocument/prepareRename` and `textDocument/rename`."""

  @classmethod
  def prepare_rename(
    cls, ls: Any, params: PrepareRenameParams
  ) -> PrepareRenamePlaceholder | None:
    """Validates whether the symbol at *params.position* can be renamed."""
    uri = params.text_document.uri
    target = resolve_symbol_at_position(ls, uri, params.position)
    if target is None:
      return None
    line_num = target.cursor_span.start_line
    line_text = (
      get_doc_line(ls, uri, line_num) if line_num is not None else None
    )
    utf16_range = span_to_utf16_range(target.cursor_span, line_text)
    if utf16_range is None:
      return None
    return PrepareRenamePlaceholder(range=utf16_range, placeholder=target.name)

  @classmethod
  def provide_rename(
    cls, ls: Any, params: RenameParams
  ) -> WorkspaceEdit | None:
    """Computes a `WorkspaceEdit` renaming the symbol at *params.position*."""
    uri = params.text_document.uri
    target = resolve_symbol_at_position(ls, uri, params.position)
    if target is None:
      return None
    validate_new_name(params.new_name)
    if params.new_name == target.name:
      return WorkspaceEdit(changes={})

    check_rename_collisions(ls, target, params.new_name)

    candidate_uris = cls._candidate_uris_for_target(ls, uri, target)
    changes: dict[str, list[TextEdit]] = {}
    for cand_uri in candidate_uris:
      spans = collect_references_in_doc(ls, cand_uri, target)
      if not spans:
        continue
      lines = _get_doc_lines(ls, cand_uri)
      edits = _build_verified_edits(spans, lines, target.name, params.new_name)
      if edits:
        changes[cand_uri] = edits
    return WorkspaceEdit(changes=changes)

  @classmethod
  def _analyze_closed_file(
    cls,
    ls: Any,
    file_uri: str,
    fs_path: Path,
    source: str,
    mtime_key: tuple[int, int] | None,
  ) -> bool:
    """Parses and type-checks a closed workspace `.sp` file into `ls.store`.

    Always honors open editor buffers via `source_overrides` and never
    overwrites open buffers from disk.
    """
    from sapphire.lsp.server import (
      _collect_open_source_overrides,
      _mark_file_uri,
      _preload_module_dependencies,
    )

    try:
      parse_res = parse_source(source)
      tree = parse_res.tree
      if parse_res.parser.getNumberOfSyntaxErrors() > 0:
        return False
      ast = ASTBuilder().visit(tree)
      if not isinstance(ast, ProgramNode):
        return False
      _mark_file_uri(ast, file_uri)
      checker = SemanticTokensTypeChecker(
        source,
        source_file_path=str(fs_path),
        source_overrides=_collect_open_source_overrides(ls) or None,
      )
      with contextlib.suppress(Exception):
        checker.check(ast)
      ls.store.update_analysis(
        file_uri,
        ast,
        checker.node_types,
        checker.symbol_table,
        mtime_key=mtime_key,
      )
      ws_root = (
        getattr(ls.workspace, "root_uri", None)
        if ls.workspace is not None
        else None
      )
      _preload_module_dependencies(ls, file_uri, ast, ws_root)
      return True
    except Exception:  # pragma: no cover
      return False

  @classmethod
  def _candidate_uris_for_target(
    cls, ls: Any, request_uri: str, target: SymbolTarget
  ) -> list[str]:
    """Returns normalized URIs to scan for references to *target*."""
    defining_uri = normalize_uri(target.defining_uri)
    if target.kind in LOCAL_ONLY_KINDS:
      return [defining_uri]

    token_re = re.compile(
      rf"(?<![a-zA-Z0-9_]){re.escape(target.name)}(?![a-zA-Z0-9_])"
    )
    uris: list[str] = [defining_uri]
    seen: set[str] = {defining_uri}

    def _add(uri: str) -> None:
      norm = normalize_uri(uri)
      if norm not in seen:
        seen.add(norm)
        uris.append(norm)

    _add(request_uri)

    # 1. Inspect all currently open workspace buffers (skipping broken ones).
    workspace = getattr(ls, "workspace", None)
    open_docs = (
      getattr(workspace, "text_documents", None)
      if workspace is not None
      else None
    )
    if isinstance(open_docs, dict):
      for key, doc in open_docs.items():
        doc_uri = getattr(doc, "uri", None) or key
        source = getattr(doc, "source", None)
        if not isinstance(doc_uri, str) or not isinstance(source, str):
          continue
        if ls.store.has_syntax_errors(doc_uri):
          continue
        if token_re.search(source):
          _add(doc_uri)

    # 2. Scan workspace `.sp` files on disk for closed reverse-importers.
    roots = workspace_root_paths(ls)
    if not roots and defining_uri.startswith("file://"):
      def_fs = to_fs_path(defining_uri)
      if def_fs:
        def_path = Path(def_fs)
        # Only fall back to the file's directory when the file actually exists
        # on disk and is not directly under a filesystem root.
        if def_path.is_file():
          def_parent = def_path.resolve().parent
          if def_parent.is_dir() and def_parent != def_parent.parent:
            roots = [def_parent]

    for sp_path in iter_workspace_sp_paths(roots):
      cand_uri = from_fs_path(str(sp_path))
      if not cand_uri:
        continue
      norm_cand = normalize_uri(cand_uri)
      if norm_cand in seen or ls.store.is_open(norm_cand):
        continue
      try:
        stat_res = sp_path.stat()
        if stat_res.st_size > _MAX_SCAN_FILE_BYTES:
          continue
        text = sp_path.read_text(encoding="utf-8")
      except (OSError, UnicodeDecodeError):  # pragma: no cover
        continue
      if not token_re.search(text):
        continue
      mtime_key = (stat_res.st_mtime_ns, stat_res.st_size)
      if cls._analyze_closed_file(ls, norm_cand, sp_path, text, mtime_key):
        _add(norm_cand)

    return uris
