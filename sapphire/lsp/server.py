"""LSP server implementation for the Sapphire programming language.

This server provides diagnostics (syntax and semantic errors) and semantic
tokens for accurate syntax highlighting in Visual Studio Code.
"""

import os
from dataclasses import fields as dataclass_fields
from pathlib import Path
from typing import Any

from antlr4 import CommonTokenStream, InputStream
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
  DocumentSymbolParams,
  Hover,
  HoverParams,
  Location,
  Position,
  PublishDiagnosticsParams,
  Range,
  SemanticTokens,
  SemanticTokensLegend,
  SemanticTokensParams,
  SignatureHelp,
  SignatureHelpOptions,
  SignatureHelpParams,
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
from sapphire.lsp.semantic_tokens import (
  TOKEN_MODIFIERS,
  TOKEN_TYPES,
  SemanticTokensTypeChecker,
  codepoint_span_to_utf16,
  encode_semantic_tokens,
  find_node_at_position,
)
from sapphire.lsp.workspace_store import WorkspaceStore
from sapphire.parser.ast import ASTNode, ProgramNode
from sapphire.parser.ast_builder import ASTBuilder
from sapphire.parser.gen.SapphireLexer import SapphireLexer
from sapphire.parser.gen.SapphireParser import SapphireParser


class SapphireLanguageServer(LanguageServer):
  """Language Server instance for Sapphire."""

  def __init__(self, *args, workspace: Any | None = None, **kwargs):
    super().__init__(*args, **kwargs)
    self._custom_workspace = workspace
    self.store = WorkspaceStore(lambda: self.workspace)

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


def _preload_module_dependencies(
  ls: SapphireLanguageServer,
  doc_uri: str,
  ast: ProgramNode,
  ws_root: str | None = None,
) -> None:
  from pygls.uris import from_fs_path

  for s_decl in ast.imports:
    if s_decl.path:
      mod_path_fs = _resolve_module_path(doc_uri, s_decl.path, ws_root)
      if mod_path_fs and os.path.isfile(mod_path_fs):
        abs_mod_path = os.path.abspath(mod_path_fs)
        mod_uri = from_fs_path(abs_mod_path)
        if not mod_uri:
          continue
        # Do not clobber unsaved in-memory editor buffers with stale on-disk
        # files.
        if ls.store.is_open(mod_uri) and mod_uri in ls.store.ast_cache:
          continue
        try:
          stat_res = os.stat(abs_mod_path)
          mtime_key = (stat_res.st_mtime_ns, stat_res.st_size)
        except OSError:
          mtime_key = None

        cached_mtime = ls.store.mtime_cache.get(mod_uri)
        if mod_uri not in ls.store.ast_cache or (
          mtime_key is not None and cached_mtime != mtime_key
        ):
          try:
            with open(mod_path_fs, encoding="utf-8") as f:
              sub_code = f.read()
            sub_stream = InputStream(sub_code)
            sub_lexer = SapphireLexer(sub_stream)
            sub_lexer.removeErrorListeners()
            sub_parser = SapphireParser(CommonTokenStream(sub_lexer))
            sub_parser.removeErrorListeners()
            sub_tree = sub_parser.program()
            sub_ast = ASTBuilder().visit(sub_tree)
            if sub_ast:
              _mark_file_uri(sub_ast, mod_uri)
              sub_checker = SemanticTokensTypeChecker(
                sub_code,
                source_file_path=mod_path_fs,
                source_overrides=_collect_open_source_overrides(ls),
              )
              try:
                sub_checker.check(sub_ast)
              except Exception:
                pass
              ls.store.update_analysis(
                mod_uri,
                sub_ast,
                sub_checker.node_types,
                sub_checker.symbol_table,
                mtime_key=mtime_key,
              )
              _preload_module_dependencies(ls, mod_uri, sub_ast, ws_root)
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
  """Re-validates open workspace buffers that may depend on *changed_uris*."""
  from sapphire.lsp.workspace_store import normalize_uri

  workspace = ls.workspace
  if workspace is None:
    return
  open_docs = getattr(workspace, "text_documents", None)
  if not isinstance(open_docs, dict):
    return
  changed_norm = {normalize_uri(u) for u in changed_uris if u}
  for key, doc in list(open_docs.items()):
    doc_uri = getattr(doc, "uri", None) or key
    source = getattr(doc, "source", None)
    if not isinstance(doc_uri, str) or not isinstance(source, str):
      continue
    if normalize_uri(doc_uri) in changed_norm:
      continue
    validate_source(ls, doc_uri, source)


def validate_source(
  ls: SapphireLanguageServer, doc_uri: str, doc_text: str
) -> None:
  """Run lexical, syntactic, and semantic validation on the source text."""
  input_stream = InputStream(doc_text)
  listener = ANTLRDiagnosticListener(doc_text)

  # 1. Lexical validation
  lexer = SapphireLexer(input_stream)
  lexer.removeErrorListeners()
  lexer.addErrorListener(listener)
  token_stream = CommonTokenStream(lexer)

  # 2. Syntax validation
  parser = SapphireParser(token_stream)
  parser.removeErrorListeners()
  parser.addErrorListener(listener)
  tree = parser.program()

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
    listener.diagnostics.append(
      Diagnostic(
        range=Range(
          start=Position(line=err_line - 1, character=start_char),
          end=Position(line=err_line - 1, character=end_char),
        ),
        message=f"Syntax Error: {syn_err.message}",
        severity=DiagnosticSeverity.Error,
        code="E_SYNTAX",
        source="sapphire-parser",
      )
    )
  except Exception as e:  # pragma: no cover
    ast_error = str(e)

  has_syntax_errors = bool(listener.diagnostics)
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
  # while still keeping partial AST/symbol caches fresh when declarations exist,
  # and clearing stale caches when the document becomes validly empty.
  if ast:
    encoded = encode_semantic_tokens(checker.raw_tokens, doc_text=doc_text)
    ls.store.update_tokens(
      doc_uri, encoded, has_syntax_errors=has_syntax_errors
    )

  if has_usable_ast and isinstance(ast, ProgramNode):
    ls.store.update_analysis(
      doc_uri, ast, checker.node_types, checker.symbol_table
    )

    # Process imports and pre-load dependency ASTs for definition navigation
    ws_root = (
      getattr(ls.workspace, "root_uri", None)
      if ls.workspace is not None
      else None
    )
    _preload_module_dependencies(ls, doc_uri, ast, ws_root)

  # If syntax errors are present, report them immediately
  if has_syntax_errors:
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

  def _to_lsp_diagnostic(
    entry: dict[str, Any], severity: DiagnosticSeverity
  ) -> Diagnostic:
    start_pos = Position(
      line=entry["range"]["start"]["line"],
      character=entry["range"]["start"]["character"],
    )
    end_pos = Position(
      line=entry["range"]["end"]["line"],
      character=entry["range"]["end"]["character"],
    )
    related_info: list[DiagnosticRelatedInformation] | None = None
    raw_related = entry.get("related")
    if raw_related:
      related_info = []
      for rel in raw_related:
        rel_fp = rel.get("file_path")
        if not rel_fp or rel_fp == checker.source_file_path:
          rel_uri = doc_uri
        elif isinstance(rel_fp, str) and rel_fp.startswith("file://"):
          rel_uri = rel_fp
        else:
          try:
            rel_uri = Path(os.path.abspath(str(rel_fp))).as_uri()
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
    return Diagnostic(
      range=Range(start=start_pos, end=end_pos),
      message=entry["message"],
      severity=severity,
      code=entry.get("code"),
      source="sapphire-semantics",
      related_information=related_info,
    )

  # Map custom diagnostics back to LSP Diagnostic types
  diagnostics = [
    _to_lsp_diagnostic(err, DiagnosticSeverity.Error)
    for err in checker.lsp_errors
  ] + [
    _to_lsp_diagnostic(warn, DiagnosticSeverity.Warning)
    for warn in checker.lsp_warnings
  ]

  ls.text_document_publish_diagnostics(
    PublishDiagnosticsParams(uri=doc_uri, diagnostics=diagnostics)
  )


def did_open(ls: SapphireLanguageServer, params):
  """Triggered when a document is opened in the editor."""
  doc = ls.workspace.get_text_document(params.text_document.uri)
  validate_source(ls, doc.uri, doc.source)


def did_change(ls: SapphireLanguageServer, params):
  """Triggered when a document is modified."""
  doc = ls.workspace.get_text_document(params.text_document.uri)
  ls.store.invalidate_mtime(doc.uri)
  validate_source(ls, doc.uri, doc.source)
  _revalidate_open_dependents(ls, [doc.uri])


def did_close(ls: SapphireLanguageServer, params):
  """Triggered when a document is closed in the editor."""
  uri = params.text_document.uri
  ls.store.evict(uri)
  ls.text_document_publish_diagnostics(
    PublishDiagnosticsParams(uri=uri, diagnostics=[])
  )


def did_save(ls: SapphireLanguageServer, params):
  """Triggered when a document is saved."""
  doc = ls.workspace.get_text_document(params.text_document.uri)
  ls.store.invalidate_mtime(doc.uri)
  validate_source(ls, doc.uri, doc.source)
  _revalidate_open_dependents(ls, [doc.uri])


def did_change_watched_files(ls: SapphireLanguageServer, params):
  """Invalidates cached dependency metadata when watched .sp files change."""
  changes = getattr(params, "changes", None) or []
  changed_uris = [getattr(change, "uri", "") for change in changes]
  ls.store.invalidate_watched_files(changed_uris)
  if any(changed_uris):
    _revalidate_open_dependents(ls, changed_uris)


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


TRIGGER_CHARACTERS = [
  ".",
  ":",
  "@",
  "a",
  "b",
  "c",
  "d",
  "e",
  "f",
  "g",
  "h",
  "i",
  "j",
  "k",
  "l",
  "m",
  "n",
  "o",
  "p",
  "q",
  "r",
  "s",
  "t",
  "u",
  "v",
  "w",
  "x",
  "y",
  "z",
  "A",
  "B",
  "C",
  "D",
  "E",
  "F",
  "G",
  "H",
  "I",
  "J",
  "K",
  "L",
  "M",
  "N",
  "O",
  "P",
  "Q",
  "R",
  "S",
  "T",
  "U",
  "V",
  "W",
  "X",
  "Y",
  "Z",
  "_",
]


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


def create_server(
  name: str = "sapphire-lsp",
  version: str = "v0.1.0",
  *,
  workspace: Any | None = None,
) -> SapphireLanguageServer:
  """Creates a fresh SapphireLanguageServer with all LSP features registered.
  """
  ls = SapphireLanguageServer(name, version, workspace=workspace)
  register_features(ls)
  return ls


def main():  # pragma: no cover
  # Start the language server over standard I/O (stdio)
  create_server().start_io()


if __name__ == "__main__":  # pragma: no cover
  main()
