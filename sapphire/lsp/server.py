"""LSP server implementation for the Sapphire programming language.

This server provides diagnostics (syntax and semantic errors) and semantic
tokens for accurate syntax highlighting in Visual Studio Code.
"""

import asyncio
import contextlib
import os
from dataclasses import fields as dataclass_fields
from pathlib import Path
from typing import Any, override

from antlr4.error.ErrorListener import ErrorListener
from lsprotocol.types import (
  TEXT_DOCUMENT_CODE_ACTION,
  TEXT_DOCUMENT_COMPLETION,
  TEXT_DOCUMENT_DEFINITION,
  TEXT_DOCUMENT_DID_CHANGE,
  TEXT_DOCUMENT_DID_CLOSE,
  TEXT_DOCUMENT_DID_OPEN,
  TEXT_DOCUMENT_DID_SAVE,
  TEXT_DOCUMENT_DOCUMENT_SYMBOL,
  TEXT_DOCUMENT_HOVER,
  TEXT_DOCUMENT_PREPARE_RENAME,
  TEXT_DOCUMENT_RENAME,
  TEXT_DOCUMENT_SEMANTIC_TOKENS_FULL,
  TEXT_DOCUMENT_SIGNATURE_HELP,
  WORKSPACE_DID_CHANGE_WATCHED_FILES,
  CodeAction,
  CodeActionKind,
  CodeActionOptions,
  CodeActionParams,
  CompletionItem,
  CompletionList,
  CompletionOptions,
  CompletionParams,
  DefinitionParams,
  Diagnostic,
  DiagnosticRelatedInformation,
  DiagnosticSeverity,
  DiagnosticTag,
  DocumentSymbolParams,
  Hover,
  HoverParams,
  Location,
  Position,
  PrepareRenameParams,
  PrepareRenamePlaceholder,
  PublishDiagnosticsParams,
  Range,
  RenameOptions,
  RenameParams,
  SemanticTokens,
  SemanticTokensLegend,
  SemanticTokensParams,
  SignatureHelp,
  SignatureHelpOptions,
  SignatureHelpParams,
  WorkspaceEdit,
)
from pygls.lsp.server import LanguageServer

# Imports from compiler codebase
from sapphire.common.errors import SapphireSyntaxError
from sapphire.lsp.definition_provider import (
  DefinitionProvider,
)
from sapphire.lsp.definition_provider import (
  resolve_module_path as _resolve_module_path,
)
from sapphire.lsp.document_symbols import extract_document_symbols
from sapphire.lsp.hover_provider import (
  HoverProvider,
)
from sapphire.lsp.positions import codepoint_span_to_utf16
from sapphire.lsp.semantic_tokens import (
  TOKEN_MODIFIERS,
  TOKEN_TYPES,
  SemanticTokensTypeChecker,
  encode_semantic_tokens,
  find_node_at_position,
)
from sapphire.lsp.workspace_store import (
  NormalizedUriDict,
  WorkspaceStore,
  normalize_uri,
)
from sapphire.parser.ast import ASTNode, ProgramNode
from sapphire.parser.ast_builder import ASTBuilder
from sapphire.parser.parse_utils import parse_source

DEFAULT_DEBOUNCE_MS = 150.0
DEFAULT_DEPENDENT_DEBOUNCE_MS = 400.0


class SapphireLanguageServer(LanguageServer):
  """Language Server instance for Sapphire."""

  def __init__(
    self,
    *args,
    workspace: Any | None = None,
    debounce_ms: float = DEFAULT_DEBOUNCE_MS,
    dependent_debounce_ms: float = DEFAULT_DEPENDENT_DEBOUNCE_MS,
    **kwargs,
  ):
    super().__init__(*args, **kwargs)
    self._custom_workspace = workspace
    self.store = WorkspaceStore(lambda: self.workspace)
    self.debounce_ms: float = max(0.0, float(debounce_ms))
    self.dependent_debounce_ms: float = max(0.0, float(dependent_debounce_ms))
    self._pending_validation_timers: dict[str, asyncio.TimerHandle] = (
      NormalizedUriDict()
    )
    self._doc_generations: dict[str, int] = NormalizedUriDict()
    self._pending_dependent_timer: asyncio.TimerHandle | None = None
    self._pending_dependent_uris: set[str] = set()

  def bump_generation(self, uri: str) -> int:
    """Increments and returns the monotonic edit generation for *uri*."""
    next_gen = self._doc_generations.get(uri, 0) + 1
    self._doc_generations[uri] = next_gen
    return next_gen

  def cancel_pending_validation(self, uri: str) -> None:
    """Cancels any scheduled debounced validation timer for *uri*."""
    handle = self._pending_validation_timers.pop(uri, None)
    if handle is not None:
      handle.cancel()

  def cancel_pending_dependents(self) -> None:
    """Cancels any scheduled debounced dependent-revalidation timer."""
    if self._pending_dependent_timer is not None:
      self._pending_dependent_timer.cancel()
      self._pending_dependent_timer = None

  def cancel_all_pending_timers(self) -> None:
    """Cancels all pending validation and dependent timers."""
    for handle in list(self._pending_validation_timers.values()):
      handle.cancel()
    self._pending_validation_timers.clear()
    self.cancel_pending_dependents()
    self._pending_dependent_uris.clear()

  @property
  def tokens_cache(self) -> dict[str, list[int]]:
    return self.store.tokens_cache

  @property
  def ast_cache(self) -> dict[str, ProgramNode]:
    return self.store.ast_cache

  @property
  def node_types_cache(self) -> dict[str, dict[Any, Any]]:
    return self.store.node_types_cache

  @property
  def symbol_table_cache(self) -> dict[str, Any]:
    return self.store.symbol_table_cache

  @property
  def mtime_cache(self) -> dict[str, tuple[int, int]]:
    return self.store.mtime_cache

  @property
  @override
  def workspace(self):
    if self._custom_workspace is not None:
      return self._custom_workspace
    return super().workspace


class ANTLRDiagnosticListener(ErrorListener):
  """Listener to translate ANTLR parser/lexer errors to LSP Diagnostics."""

  def __init__(self, doc_text: str | None = None):
    super().__init__()
    self.diagnostics = []
    self._lines = doc_text.splitlines() if isinstance(doc_text, str) else None

  @override
  def syntaxError(self, recognizer, offendingSymbol, line, column, msg, e):
    from sapphire.parser.error_listener import rewrite_syntax_error

    custom_msg, err_line, err_col, len_override = rewrite_syntax_error(
      recognizer, offendingSymbol, line, column, msg
    )
    if len_override is not None:
      length = len_override
    elif (
      offendingSymbol is not None
      and offendingSymbol.text
      and offendingSymbol.text != "<EOF>"
    ):
      length = len(offendingSymbol.text)
    else:
      length = 1

    start_char = err_col
    end_char = err_col + length
    if self._lines is not None and 0 <= err_line - 1 < len(self._lines):
      start_char, u16_len = codepoint_span_to_utf16(
        self._lines[err_line - 1], err_col, length
      )
      end_char = start_char + u16_len

    # LSP Diagnostic structure
    diag = Diagnostic(
      range=Range(
        start=Position(line=max(0, err_line - 1), character=start_char),
        end=Position(line=max(0, err_line - 1), character=end_char),
      ),
      message=f"Syntax Error: {custom_msg}",
      severity=DiagnosticSeverity.Error,
      code="E_SYNTAX",
      source="sapphire-parser",
    )
    self.diagnostics.append(diag)


def _mark_file_uri(node: Any, uri: str) -> None:
  """Recursively tags every reachable ASTNode in *node* with *uri*."""
  visited: set[int] = set()

  def _walk(cur: Any) -> None:
    if not isinstance(cur, ASTNode):
      return
    obj_id = id(cur)
    if obj_id in visited:
      return
    visited.add(obj_id)
    cur.file_uri = uri
    for f in dataclass_fields(cur):
      val = getattr(cur, f.name)
      if isinstance(val, ASTNode):
        _walk(val)
      elif isinstance(val, (list, tuple)):
        for item in val:
          if isinstance(item, ASTNode):
            _walk(item)
      elif isinstance(val, dict):
        for item in val.values():
          if isinstance(item, ASTNode):
            _walk(item)

  _walk(node)


def _is_uri_open_in_workspace(ls: SapphireLanguageServer, uri: str) -> bool:
  """Returns True when *uri* is currently open in the editor workspace."""
  return ls.store.is_open(uri)


def _record_ast_dependencies(
  ls: SapphireLanguageServer,
  doc_uri: str,
  ast: ProgramNode,
  ws_root: str | None = None,
) -> list[tuple[str, str]]:
  """Records resolved import URIs for *doc_uri* and returns `(path, uri)`."""
  from pygls.uris import from_fs_path

  from sapphire.common.builtins import is_builtin_module

  resolved_mods: list[tuple[str, str]] = []
  imported_uris: list[str] = []
  has_unresolved = False
  for s_decl in ast.imports:
    if not s_decl.path:
      continue
    mod_path_fs = _resolve_module_path(doc_uri, s_decl.path, ws_root)
    if mod_path_fs and Path(mod_path_fs).is_file():
      abs_mod_path = str(Path(mod_path_fs).resolve())
      mod_uri = from_fs_path(abs_mod_path)
      if mod_uri:
        resolved_mods.append((abs_mod_path, mod_uri))
        imported_uris.append(mod_uri)
      else:
        has_unresolved = True
    elif not is_builtin_module(s_decl.path):
      has_unresolved = True
  ls.store.update_dependencies(
    doc_uri, imported_uris, has_unresolved=has_unresolved
  )
  return resolved_mods


def _preload_module_dependencies(
  ls: SapphireLanguageServer,
  doc_uri: str,
  ast: ProgramNode,
  ws_root: str | None = None,
  imported_sessions: dict[str, tuple[Any, str, Any]] | None = None,
) -> None:
  resolved_mods = _record_ast_dependencies(ls, doc_uri, ast, ws_root)
  for abs_mod_path, mod_uri in resolved_mods:
    # Do not clobber unsaved in-memory editor buffers with stale on-disk files.
    if ls.store.is_open(mod_uri) and mod_uri in ls.store.ast_cache:
      continue
    try:
      stat_res = Path(abs_mod_path).stat()
      mtime_key = (stat_res.st_mtime_ns, stat_res.st_size)
    except OSError:
      mtime_key = None

    cached_mtime = ls.store.mtime_cache.get(mod_uri)
    if mod_uri not in ls.store.ast_cache or (
      mtime_key is not None and cached_mtime != mtime_key
    ):
      session = (
        imported_sessions.get(abs_mod_path)
        if isinstance(imported_sessions, dict)
        else None
      )
      if session is not None and isinstance(session[0], ProgramNode):
        sess_ast, _sess_code, sess_checker = session
        if getattr(sess_ast, "file_uri", None) != mod_uri:
          _mark_file_uri(sess_ast, mod_uri)
        ls.store.update_analysis(
          mod_uri,
          sess_ast,
          sess_checker.node_types,
          sess_checker.symbol_table,
          mtime_key=mtime_key,
        )
        _preload_module_dependencies(
          ls, mod_uri, sess_ast, ws_root, imported_sessions=imported_sessions
        )
        continue
      try:
        with Path(abs_mod_path).open(encoding="utf-8") as f:
          sub_code = f.read()
        sub_tree = parse_source(sub_code).tree
        sub_ast = ASTBuilder().visit(sub_tree)
        if sub_ast:
          _mark_file_uri(sub_ast, mod_uri)
          sub_checker = SemanticTokensTypeChecker(
            sub_code,
            source_file_path=abs_mod_path,
            source_overrides=_collect_open_source_overrides(ls),
          )
          with contextlib.suppress(Exception):
            sub_checker.check(sub_ast)
          ls.store.update_analysis(
            mod_uri,
            sub_ast,
            sub_checker.node_types,
            sub_checker.symbol_table,
            mtime_key=mtime_key,
          )
          _preload_module_dependencies(
            ls, mod_uri, sub_ast, ws_root, imported_sessions=imported_sessions
          )
      except Exception:  # pragma: no cover
        pass


def _collect_open_source_overrides(
  ls: SapphireLanguageServer,
) -> dict[str, str]:
  """Builds a map of realpath -> unsaved source for all open workspace docs."""
  from pygls.uris import to_fs_path

  workspace = ls.workspace
  if workspace is None:
    return {}
  open_docs = getattr(workspace, "text_documents", None)
  if not isinstance(open_docs, dict):
    return {}
  overrides: dict[str, str] = {}
  for key, doc in open_docs.items():
    doc_uri = getattr(doc, "uri", None) or key
    source = getattr(doc, "source", None)
    if not isinstance(doc_uri, str) or not isinstance(source, str):
      continue
    fs_path = to_fs_path(doc_uri) if doc_uri.startswith("file://") else None
    if fs_path:
      overrides[os.path.realpath(fs_path)] = source
  return overrides


def _revalidate_open_dependents(
  ls: SapphireLanguageServer, changed_uris: list[str]
) -> None:
  """Re-validates open workspace buffers that depend on *changed_uris*."""
  workspace = ls.workspace
  if workspace is None:
    return
  open_docs = getattr(workspace, "text_documents", None)
  if not isinstance(open_docs, dict):
    return
  changed_norm = {normalize_uri(u) for u in changed_uris if u}
  dependents = ls.store.get_transitive_dependents(changed_norm)
  for key, doc in list(open_docs.items()):
    doc_uri = getattr(doc, "uri", None) or key
    source = getattr(doc, "source", None)
    if not isinstance(doc_uri, str) or not isinstance(source, str):
      continue
    norm_doc_uri = normalize_uri(doc_uri)
    if norm_doc_uri in changed_norm:
      continue
    # Only re-validate open buffers that transitively import a changed file,
    # have not yet been indexed, or previously had unresolved imports that a
    # newly created/updated file might now satisfy.
    if (
      norm_doc_uri not in dependents
      and ls.store.has_indexed_dependencies(norm_doc_uri)
      and not ls.store.has_unresolved_imports(norm_doc_uri)
    ):
      continue
    validate_source(ls, doc_uri, source)


_LSP_DIAGNOSTIC_TAG_MAP = {
  "unnecessary": DiagnosticTag.Unnecessary,
  "deprecated": DiagnosticTag.Deprecated,
}


def _build_lsp_related_info(
  raw_related: list[dict[str, Any]],
  doc_uri: str,
  source_file_path: str | None,
) -> list[DiagnosticRelatedInformation]:
  """Converts internal related-span entries into LSP related information."""
  related_info: list[DiagnosticRelatedInformation] = []
  for rel in raw_related:
    rel_fp = rel.get("file_path")
    if not rel_fp or rel_fp == source_file_path:
      rel_uri = doc_uri
    elif isinstance(rel_fp, str) and rel_fp.startswith("file://"):
      rel_uri = rel_fp
    else:
      try:
        rel_uri = Path(str(rel_fp)).resolve().as_uri()
      except Exception:  # pragma: no cover
        rel_uri = doc_uri
    rel_range = Range(
      start=Position(
        line=rel["range"]["start"]["line"],
        character=rel["range"]["start"]["character"],
      ),
      end=Position(
        line=rel["range"]["end"]["line"],
        character=rel["range"]["end"]["character"],
      ),
    )
    related_info.append(
      DiagnosticRelatedInformation(
        location=Location(uri=rel_uri, range=rel_range),
        message=rel["message"],
      )
    )
  return related_info


def _to_lsp_diagnostic(
  entry: dict[str, Any],
  severity: DiagnosticSeverity,
  doc_uri: str,
  source_file_path: str | None,
) -> Diagnostic:
  """Converts an internal LSP diagnostic entry dict into an LSP Diagnostic."""
  start_pos = Position(
    line=entry["range"]["start"]["line"],
    character=entry["range"]["start"]["character"],
  )
  end_pos = Position(
    line=entry["range"]["end"]["line"],
    character=entry["range"]["end"]["character"],
  )
  raw_related = entry.get("related")
  related_info = (
    _build_lsp_related_info(raw_related, doc_uri, source_file_path)
    if raw_related
    else None
  )
  raw_tags = entry.get("tags")
  lsp_tags: list[DiagnosticTag] | None = None
  if raw_tags:
    mapped = [
      _LSP_DIAGNOSTIC_TAG_MAP[t]
      for t in raw_tags
      if t in _LSP_DIAGNOSTIC_TAG_MAP
    ]
    if mapped:
      lsp_tags = mapped
  return Diagnostic(
    range=Range(start=start_pos, end=end_pos),
    message=entry["message"],
    severity=severity,
    code=entry.get("code"),
    source="sapphire-semantics",
    related_information=related_info,
    tags=lsp_tags,
    data=entry.get("data"),
  )


def _syntax_error_to_diagnostic(
  syn_err: SapphireSyntaxError, doc_text: str
) -> Diagnostic:
  """Converts a `SapphireSyntaxError` into an LSP `Diagnostic`."""
  err_line = max(1, syn_err.line or 1)
  err_col = max(0, syn_err.column or 0)
  err_len = 1
  lines = doc_text.splitlines()
  start_char = err_col
  end_char = err_col + err_len
  if 0 <= err_line - 1 < len(lines):
    start_char, u16_len = codepoint_span_to_utf16(
      lines[err_line - 1], err_col, err_len
    )
    end_char = start_char + max(1, u16_len)
  return Diagnostic(
    range=Range(
      start=Position(line=err_line - 1, character=start_char),
      end=Position(line=err_line - 1, character=end_char),
    ),
    message=f"Syntax Error: {syn_err.message}",
    severity=DiagnosticSeverity.Error,
    code="E_SYNTAX",
    source="sapphire-parser",
  )


def validate_source(
  ls: SapphireLanguageServer, doc_uri: str, doc_text: str
) -> None:
  """Run lexical, syntactic, and semantic validation on the source text."""
  listener = ANTLRDiagnosticListener(doc_text)

  # 1 & 2. Lexical and syntax validation (two-stage SLL -> LL)
  tree = parse_source(doc_text, error_listener=listener).tree

  # Publish parser/lexer diagnostics immediately so editor squiggles update
  # without waiting for partial semantic recovery, while still refreshing
  # partial declarations (e.g., new structs/functions) for completion & hints.
  published_syntax_early = bool(listener.diagnostics)
  if published_syntax_early:
    ls.store.set_syntax_errors(doc_uri, has_syntax_errors=True)
    ls.text_document_publish_diagnostics(
      PublishDiagnosticsParams(uri=doc_uri, diagnostics=listener.diagnostics)
    )

  ast = None
  ast_error = None
  from pygls.uris import to_fs_path

  doc_fs_path = (
    to_fs_path(doc_uri) if doc_uri.startswith("file://") else doc_uri
  )
  source_overrides = _collect_open_source_overrides(ls)
  if doc_fs_path and doc_uri.startswith("file://"):
    source_overrides[os.path.realpath(doc_fs_path)] = doc_text
  checker = SemanticTokensTypeChecker(
    doc_text,
    source_file_path=doc_fs_path,
    source_overrides=source_overrides or None,
  )
  try:
    builder = ASTBuilder()
    ast = builder.visit(tree)
    if ast:
      _mark_file_uri(ast, doc_uri)
      checker.check(ast)
  except SapphireSyntaxError as syn_err:
    listener.diagnostics.append(_syntax_error_to_diagnostic(syn_err, doc_text))
  except Exception as e:  # pragma: no cover
    ast_error = str(e)

  has_syntax_errors = bool(listener.diagnostics)
  ls.store.set_syntax_errors(doc_uri, has_syntax_errors=has_syntax_errors)
  has_usable_ast = bool(
    isinstance(ast, ProgramNode)
    and (
      not has_syntax_errors
      or ast.declarations
      or ast.imports
      or doc_uri not in ls.ast_cache
    )
  )
  # Preserve existing semantic tokens when syntax errors occur during typing,
  # skipping token encoding work altogether when a valid token cache exists.
  if ast and (not has_syntax_errors or doc_uri not in ls.tokens_cache):
    encoded = encode_semantic_tokens(checker.raw_tokens, doc_text=doc_text)
    ls.store.update_tokens(
      doc_uri, encoded, has_syntax_errors=has_syntax_errors
    )

  if has_usable_ast and isinstance(ast, ProgramNode):
    had_cached_ast = doc_uri in ls.ast_cache
    ls.store.update_analysis(
      doc_uri, ast, checker.node_types, checker.symbol_table
    )
    if not has_syntax_errors or not had_cached_ast:
      ws_root = (
        getattr(ls.workspace, "root_uri", None)
        if ls.workspace is not None
        else None
      )
      _preload_module_dependencies(
        ls,
        doc_uri,
        ast,
        ws_root,
        imported_sessions=checker._imported_module_sessions,
      )

  # If syntax errors are present, report them (unless already published early).
  if has_syntax_errors:
    if not published_syntax_early:
      ls.text_document_publish_diagnostics(
        PublishDiagnosticsParams(uri=doc_uri, diagnostics=listener.diagnostics)
      )
    return

  if ast_error and not ast:
    ls.text_document_publish_diagnostics(
      PublishDiagnosticsParams(
        uri=doc_uri,
        diagnostics=[
          Diagnostic(
            range=Range(
              start=Position(line=0, character=0),
              end=Position(line=0, character=1),
            ),
            message=f"Internal AST generation failure: {ast_error}",
            severity=DiagnosticSeverity.Error,
            source="sapphire-compiler",
          )
        ],
      )
    )
    return

  # Map custom diagnostics back to LSP Diagnostic types
  diagnostics = [
    _to_lsp_diagnostic(
      err, DiagnosticSeverity.Error, doc_uri, checker.source_file_path
    )
    for err in checker.lsp_errors
  ] + [
    _to_lsp_diagnostic(
      warn, DiagnosticSeverity.Warning, doc_uri, checker.source_file_path
    )
    for warn in checker.lsp_warnings
  ]

  ls.text_document_publish_diagnostics(
    PublishDiagnosticsParams(uri=doc_uri, diagnostics=diagnostics)
  )


def _get_running_loop() -> asyncio.AbstractEventLoop | None:
  """Returns the active asyncio event loop, or None in synchronous callers."""
  try:
    return asyncio.get_running_loop()
  except RuntimeError:
    return None


def _flush_pending_dependents(
  ls: SapphireLanguageServer, extra_uris: list[str] | None = None
) -> None:
  """Re-validates open dependents for accumulated + *extra_uris* immediately."""
  ls.cancel_pending_dependents()
  pending = list(ls._pending_dependent_uris)
  ls._pending_dependent_uris.clear()
  if extra_uris:
    pending.extend(extra_uris)
  if pending:
    _revalidate_open_dependents(ls, pending)


def _schedule_dependent_revalidation(
  ls: SapphireLanguageServer, changed_uris: list[str]
) -> None:
  """Coalesces dependent revalidation after *changed_uris* settle."""
  for uri in changed_uris:
    if uri:
      ls._pending_dependent_uris.add(normalize_uri(uri))
  if not ls._pending_dependent_uris:
    return
  ls.cancel_pending_dependents()
  loop = _get_running_loop()
  remaining_ms = max(0.0, ls.dependent_debounce_ms - ls.debounce_ms)
  if loop is not None and remaining_ms > 0.0:
    ls._pending_dependent_timer = loop.call_later(
      remaining_ms / 1000.0, _flush_pending_dependents, ls
    )
  else:
    _flush_pending_dependents(ls)


def _run_debounced_validation(
  ls: SapphireLanguageServer, doc_uri: str, expected_gen: int
) -> None:
  """Timer callback that validates *doc_uri* if no newer edit arrived."""
  ls._pending_validation_timers.pop(doc_uri, None)
  if ls._doc_generations.get(doc_uri, 0) != expected_gen:
    return
  if not ls.store.is_open(doc_uri):
    return
  try:
    doc = ls.workspace.get_text_document(doc_uri)
  except (OSError, KeyError):
    return
  validate_source(ls, doc.uri, doc.source)
  _schedule_dependent_revalidation(ls, [doc.uri])


def did_open(ls: SapphireLanguageServer, params):
  """Triggered when a document is opened in the editor."""
  doc = ls.workspace.get_text_document(params.text_document.uri)
  ls.bump_generation(doc.uri)
  ls.cancel_pending_validation(doc.uri)
  validate_source(ls, doc.uri, doc.source)


def did_change(ls: SapphireLanguageServer, params):
  """Triggered when a document is modified."""
  doc = ls.workspace.get_text_document(params.text_document.uri)
  ls.store.invalidate_mtime(doc.uri)
  gen = ls.bump_generation(doc.uri)
  ls.cancel_pending_validation(doc.uri)
  loop = _get_running_loop()
  if loop is not None and ls.debounce_ms > 0.0:
    # Delay dependent revalidation until this edit burst settles too.
    ls.cancel_pending_dependents()
    ls._pending_validation_timers[doc.uri] = loop.call_later(
      ls.debounce_ms / 1000.0, _run_debounced_validation, ls, doc.uri, gen
    )
    return
  validate_source(ls, doc.uri, doc.source)
  _revalidate_open_dependents(ls, [doc.uri])


def did_close(ls: SapphireLanguageServer, params):
  """Triggered when a document is closed in the editor."""
  uri = params.text_document.uri
  ls.bump_generation(uri)
  ls.cancel_pending_validation(uri)
  ls.store.evict(uri)
  ls.text_document_publish_diagnostics(
    PublishDiagnosticsParams(uri=uri, diagnostics=[])
  )


def did_save(ls: SapphireLanguageServer, params):
  """Triggered when a document is saved."""
  doc = ls.workspace.get_text_document(params.text_document.uri)
  ls.bump_generation(doc.uri)
  ls.cancel_pending_validation(doc.uri)
  ls.store.invalidate_mtime(doc.uri)
  validate_source(ls, doc.uri, doc.source)
  _flush_pending_dependents(ls, extra_uris=[doc.uri])


def did_change_watched_files(ls: SapphireLanguageServer, params):
  """Invalidates cached dependency metadata when watched .sp files change."""
  changes = getattr(params, "changes", None) or []
  changed_uris = [getattr(change, "uri", "") for change in changes]
  ls.store.invalidate_watched_files(changed_uris)
  if any(changed_uris):
    _flush_pending_dependents(ls, extra_uris=changed_uris)


def semantic_tokens_full(
  ls: SapphireLanguageServer, params: SemanticTokensParams
) -> SemanticTokens:
  """Returns the cached semantic tokens for the document."""
  uri = params.text_document.uri
  # Re-validate if document is not in cache (e.g. freshly opened or not
  # validated yet)
  if uri not in ls.tokens_cache:
    try:
      doc = ls.workspace.get_text_document(uri)
    except (OSError, KeyError):
      return SemanticTokens(data=[])
    validate_source(ls, uri, doc.source)

  tokens_data = ls.tokens_cache.get(uri, [])
  return SemanticTokens(data=tokens_data)


def document_symbol(
  ls: SapphireLanguageServer, params: DocumentSymbolParams
) -> list:
  """Triggered to populate the Outline pane, Breadcrumbs, and Go to Symbol in
  File.
  """
  uri = params.text_document.uri
  doc_text: str | None = None
  try:
    doc = ls.workspace.get_text_document(uri)
    if doc is not None and isinstance(doc.source, str):
      doc_text = doc.source
  except Exception:
    doc = None
  if uri not in ls.ast_cache and doc_text:
    validate_source(ls, uri, doc_text)

  ast = ls.ast_cache.get(uri)
  if not ast or not isinstance(ast, ProgramNode):
    return []

  return extract_document_symbols(ast, doc_text=doc_text)


def hover(ls: SapphireLanguageServer, params: HoverParams) -> Hover | None:
  """Triggered when user hovers over an identifier."""
  return HoverProvider.provide_hover(
    ls, params, find_node_fn=find_node_at_position
  )


def definition(
  ls: SapphireLanguageServer, params: DefinitionParams
) -> Location | None:
  """Triggered when user requests Go to Definition (F12 or Cmd+Click)."""
  return DefinitionProvider.provide_definition(
    ls, params, find_node_fn=find_node_at_position
  )


SIGNATURE_HELP_TRIGGER_CHARACTERS = ["(", ","]


def signature_help(
  ls: SapphireLanguageServer, params: SignatureHelpParams
) -> SignatureHelp | None:
  """Triggered when user types '(' or ',' or requests parameter hints."""
  from sapphire.lsp.signature_provider import SignatureProvider

  return SignatureProvider.provide_signature_help(ls, params)


TRIGGER_CHARACTERS = [".", ":", "@"]


def _get_scope_completion_items(
  ast,
  line: int,
  col: int,
  uri: str,
  ls: SapphireLanguageServer,
  node_types: dict,
) -> list[CompletionItem]:
  """Backward-compatible wrapper around
  completion_provider.get_scope_completion_items.
  """
  from sapphire.lsp.completion_provider import get_scope_completion_items

  return get_scope_completion_items(ast, line, col, uri, ls, node_types)


def completion(
  ls: SapphireLanguageServer, params: CompletionParams
) -> CompletionList:
  """Triggered when user requests completion (dot-access or scope-level
  identifier).
  """
  from sapphire.lsp.completion_provider import CompletionProvider

  return CompletionProvider.provide_completion(ls, params)


def code_action(
  ls: SapphireLanguageServer, params: CodeActionParams
) -> list[CodeAction]:
  """Provides Quick Fix code actions for Sapphire diagnostics."""
  from sapphire.lsp.code_action_provider import CodeActionProvider

  return CodeActionProvider.provide_code_actions(ls, params)


def prepare_rename(
  ls: SapphireLanguageServer, params: PrepareRenameParams
) -> PrepareRenamePlaceholder | None:
  """Validates whether the symbol under the cursor can be renamed."""
  from sapphire.lsp.rename_provider import RenameProvider

  return RenameProvider.prepare_rename(ls, params)


def rename(
  ls: SapphireLanguageServer, params: RenameParams
) -> WorkspaceEdit | None:
  """Computes a WorkspaceEdit renaming the symbol under the cursor."""
  from sapphire.lsp.rename_provider import RenameProvider

  return RenameProvider.provide_rename(ls, params)


def register_features(ls: SapphireLanguageServer) -> None:
  """Binds all Sapphire LSP feature handlers onto *ls*."""
  ls.feature(TEXT_DOCUMENT_DID_OPEN)(did_open)
  ls.feature(TEXT_DOCUMENT_DID_CHANGE)(did_change)
  ls.feature(TEXT_DOCUMENT_DID_CLOSE)(did_close)
  ls.feature(TEXT_DOCUMENT_DID_SAVE)(did_save)
  ls.feature(WORKSPACE_DID_CHANGE_WATCHED_FILES)(did_change_watched_files)
  ls.feature(
    TEXT_DOCUMENT_SEMANTIC_TOKENS_FULL,
    SemanticTokensLegend(
      token_types=TOKEN_TYPES, token_modifiers=TOKEN_MODIFIERS
    ),
  )(semantic_tokens_full)
  ls.feature(TEXT_DOCUMENT_DOCUMENT_SYMBOL)(document_symbol)
  ls.feature(TEXT_DOCUMENT_HOVER)(hover)
  ls.feature(TEXT_DOCUMENT_DEFINITION)(definition)
  ls.feature(
    TEXT_DOCUMENT_SIGNATURE_HELP,
    SignatureHelpOptions(trigger_characters=SIGNATURE_HELP_TRIGGER_CHARACTERS),
  )(signature_help)
  ls.feature(
    TEXT_DOCUMENT_COMPLETION,
    CompletionOptions(trigger_characters=TRIGGER_CHARACTERS),
  )(completion)
  ls.feature(
    TEXT_DOCUMENT_CODE_ACTION,
    CodeActionOptions(code_action_kinds=[CodeActionKind.QuickFix]),
  )(code_action)
  ls.feature(TEXT_DOCUMENT_PREPARE_RENAME)(prepare_rename)
  ls.feature(TEXT_DOCUMENT_RENAME, RenameOptions(prepare_provider=True))(rename)


def _get_server_version() -> str:
  """Returns the installed sapphire-lang version string for the LSP server."""
  from sapphire.cli.sapphire import _get_cli_version

  return f"v{_get_cli_version()}"


def create_server(
  name: str = "sapphire-lsp",
  version: str | None = None,
  *,
  workspace: Any | None = None,
  debounce_ms: float = DEFAULT_DEBOUNCE_MS,
  dependent_debounce_ms: float = DEFAULT_DEPENDENT_DEBOUNCE_MS,
) -> SapphireLanguageServer:
  """Creates a fresh SapphireLanguageServer with all LSP features registered."""
  resolved_version = _get_server_version() if version is None else version
  ls = SapphireLanguageServer(
    name,
    resolved_version,
    workspace=workspace,
    debounce_ms=debounce_ms,
    dependent_debounce_ms=dependent_debounce_ms,
  )
  register_features(ls)
  return ls


def main(
  debounce_ms: float = DEFAULT_DEBOUNCE_MS,
  dependent_debounce_ms: float = DEFAULT_DEPENDENT_DEBOUNCE_MS,
):  # pragma: no cover
  # Start the language server over standard I/O (stdio)
  create_server(
    debounce_ms=debounce_ms, dependent_debounce_ms=dependent_debounce_ms
  ).start_io()


if __name__ == "__main__":  # pragma: no cover
  main()
