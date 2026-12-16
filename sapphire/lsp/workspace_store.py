"""Centralized document cache and invalidation store for the Sapphire LSP."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any, override
from urllib.parse import unquote

from pygls.uris import from_fs_path, to_fs_path

from sapphire.parser.ast import ProgramNode


def normalize_uri(uri: str) -> str:
  """Normalizes file:// URIs so percent-encoded and unquoted forms match."""
  if not isinstance(uri, str) or not uri:
    return uri
  if uri.startswith("file://"):
    fs_path = to_fs_path(uri)
    if fs_path:
      # Normalize Windows drive letters (e.g. c:\ -> C:\) and path separators.
      if len(fs_path) >= 2 and fs_path[1] == ":" and fs_path[0].isalpha():
        fs_path = fs_path[0].upper() + fs_path[1:]
      canonical = from_fs_path(fs_path)
      if canonical:
        return canonical
    return unquote(uri)
  return uri


class NormalizedUriDict[V](dict[str, V]):
  """Dictionary keyed by canonicalized document URIs."""

  @override
  def __getitem__(self, key: str) -> V:
    return super().__getitem__(normalize_uri(key))

  @override
  def __setitem__(self, key: str, value: V) -> None:
    super().__setitem__(normalize_uri(key), value)

  @override
  def __delitem__(self, key: str) -> None:
    super().__delitem__(normalize_uri(key))

  @override
  def __contains__(self, key: object) -> bool:
    if isinstance(key, str):
      return super().__contains__(normalize_uri(key))
    return False

  @override
  def get(self, key: str, default: Any = None) -> Any:
    return super().get(normalize_uri(key), default)

  @override
  def pop(self, key: str, *args: Any) -> Any:
    return super().pop(normalize_uri(key), *args)

  @override
  def setdefault(self, key: str, default: Any = None) -> Any:
    return super().setdefault(normalize_uri(key), default)

  @override
  def update(self, other: Any = (), /, **kwargs: V) -> None:
    if hasattr(other, "keys"):
      for k in other:
        self[k] = other[k]
    else:
      for k, v in other:
        self[k] = v
    for k, v in kwargs.items():
      self[k] = v


class WorkspaceStore:
  """Owns per-URI AST, type, symbol, token, and mtime caches for the LSP."""

  def __init__(self, workspace_getter: Callable[[], Any]) -> None:
    self._get_workspace = workspace_getter
    self.tokens_cache: dict[str, list[int]] = NormalizedUriDict()
    self.ast_cache: dict[str, ProgramNode] = NormalizedUriDict()
    self.node_types_cache: dict[str, dict[Any, Any]] = NormalizedUriDict()
    self.symbol_table_cache: dict[str, Any] = NormalizedUriDict()
    self.mtime_cache: dict[str, tuple[int, int]] = NormalizedUriDict()

  def is_open(self, uri: str) -> bool:
    """Returns True when *uri* is currently open in the editor workspace."""
    workspace = self._get_workspace()
    if workspace is None:
      return False
    open_docs = getattr(workspace, "text_documents", None)
    if not isinstance(open_docs, dict):
      return False
    if uri in open_docs:
      return True
    target = normalize_uri(uri)
    return any(
      normalize_uri(doc_key) == target
      or normalize_uri(getattr(doc, "uri", "")) == target
      for doc_key, doc in open_docs.items()
    )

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
