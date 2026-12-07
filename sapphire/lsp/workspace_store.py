"""Centralized document cache and invalidation store for the Sapphire LSP."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from sapphire.parser.ast import ProgramNode


class WorkspaceStore:
  """Owns per-URI AST, type, symbol, token, and mtime caches for the LSP."""

  def __init__(self, workspace_getter: Callable[[], Any]) -> None:
    self._get_workspace = workspace_getter
    self.tokens_cache: dict[str, list[int]] = {}
    self.ast_cache: dict[str, ProgramNode] = {}
    self.node_types_cache: dict[str, dict[Any, Any]] = {}
    self.symbol_table_cache: dict[str, Any] = {}
    self.mtime_cache: dict[str, tuple[int, int]] = {}

  def is_open(self, uri: str) -> bool:
    """Returns True when *uri* is currently open in the editor workspace."""
    workspace = self._get_workspace()
    if workspace is None:
      return False
    open_docs = getattr(workspace, "text_documents", None)
    return isinstance(open_docs, dict) and uri in open_docs

  def invalidate_mtime(self, uri: str) -> None:
    """Clears the on-disk stat cache entry for *uri*."""
    self.mtime_cache.pop(uri, None)

  def evict(self, uri: str) -> None:
    """Removes all cached metadata for *uri* (e.g. on `did_close`)."""
    self.tokens_cache.pop(uri, None)
    self.ast_cache.pop(uri, None)
    self.node_types_cache.pop(uri, None)
    self.symbol_table_cache.pop(uri, None)
    self.mtime_cache.pop(uri, None)

  def invalidate_watched_files(self, uris: Iterable[str]) -> None:
    """Invalidates on-disk dependency caches without clobbering open buffers."""
    for uri in uris:
      if not uri:
        continue
      self.mtime_cache.pop(uri, None)
      if not self.is_open(uri):
        self.evict(uri)

  def update_tokens(
    self,
    uri: str,
    encoded: list[int],
    *,
    has_syntax_errors: bool,
  ) -> None:
    """Updates semantic tokens while preserving valid tokens across syntax
    errors during typing.
    """
    if not has_syntax_errors or uri not in self.tokens_cache:
      self.tokens_cache[uri] = encoded

  def update_analysis(
    self,
    uri: str,
    ast: ProgramNode,
    node_types: dict[Any, Any],
    symbol_table: Any,
    *,
    mtime_key: tuple[int, int] | None = None,
  ) -> None:
    """Stores parsed AST, inferred node types, and symbol table for *uri*."""
    self.ast_cache[uri] = ast
    self.node_types_cache[uri] = node_types
    self.symbol_table_cache[uri] = symbol_table
    if mtime_key is not None:
      self.mtime_cache[uri] = mtime_key
