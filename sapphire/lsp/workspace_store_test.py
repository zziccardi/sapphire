"""Unit tests for sapphire.lsp.workspace_store."""

import unittest

from sapphire.lsp.workspace_store import WorkspaceStore
from sapphire.parser.ast import ProgramNode
from testing.test_utils import FakeWorkspace


class WorkspaceStoreTest(unittest.TestCase):
  def test_is_open_handles_none_and_open_documents(self):
    store_none = WorkspaceStore(lambda: None)
    self.assertFalse(store_none.is_open("file:///a.sp"))

    ws = FakeWorkspace({"file:///open.sp": "func main() {}"})
    store = WorkspaceStore(lambda: ws)
    self.assertTrue(store.is_open("file:///open.sp"))
    self.assertFalse(store.is_open("file:///closed.sp"))

  def test_update_tokens_preserves_valid_tokens_across_syntax_errors(self):
    store = WorkspaceStore(lambda: None)
    uri = "file:///a.sp"

    # Initial broken doc populates tokens when absent
    store.update_tokens(uri, [0, 0, 1, 0, 0], has_syntax_errors=True)
    self.assertEqual(store.tokens_cache[uri], [0, 0, 1, 0, 0])

    # Valid parse replaces tokens
    store.update_tokens(uri, [0, 0, 4, 1, 0], has_syntax_errors=False)
    self.assertEqual(store.tokens_cache[uri], [0, 0, 4, 1, 0])

    # Subsequent transient syntax error preserves prior valid tokens
    store.update_tokens(uri, [], has_syntax_errors=True)
    self.assertEqual(store.tokens_cache[uri], [0, 0, 4, 1, 0])

    # Validly empty doc clears tokens
    store.update_tokens(uri, [], has_syntax_errors=False)
    self.assertEqual(store.tokens_cache[uri], [])

  def test_evict_and_invalidate_watched_files(self):
    open_uri = "file:///open.sp"
    dep_uri = "file:///dep.sp"
    ws = FakeWorkspace({open_uri: "func main() {}"})
    store = WorkspaceStore(lambda: ws)

    ast_open = ProgramNode([], [], [])
    ast_dep = ProgramNode([], [], [])
    store.update_analysis(open_uri, ast_open, {}, object(), mtime_key=(1, 10))
    store.update_analysis(dep_uri, ast_dep, {}, object(), mtime_key=(2, 20))
    store.update_tokens(open_uri, [1, 2, 3, 4, 5], has_syntax_errors=False)
    store.update_tokens(dep_uri, [5, 4, 3, 2, 1], has_syntax_errors=False)

    # Watched-file change evicts closed dependency, preserves open buffer AST
    store.invalidate_watched_files(["", open_uri, dep_uri])
    self.assertIn(open_uri, store.ast_cache)
    self.assertNotIn(open_uri, store.mtime_cache)
    self.assertNotIn(dep_uri, store.ast_cache)
    self.assertNotIn(dep_uri, store.tokens_cache)

    # Explicit evict (did_close) clears all caches for open_uri
    store.evict(open_uri)
    self.assertNotIn(open_uri, store.ast_cache)
    self.assertNotIn(open_uri, store.tokens_cache)
    self.assertNotIn(open_uri, store.node_types_cache)
    self.assertNotIn(open_uri, store.symbol_table_cache)

  def test_percent_encoded_uri_normalization(self):
    raw_uri = "file:///tmp/my folder/a.sp"
    enc_uri = "file:///tmp/my%20folder/a.sp"
    ws = FakeWorkspace({raw_uri: "func main() {}"})
    store = WorkspaceStore(lambda: ws)

    self.assertTrue(store.is_open(raw_uri))
    self.assertTrue(store.is_open(enc_uri))

    ast = ProgramNode([], [], [])
    store.update_analysis(enc_uri, ast, {}, object(), mtime_key=(1, 10))
    self.assertIn(raw_uri, store.ast_cache)
    self.assertIs(store.ast_cache.get(raw_uri), ast)
    self.assertNotIn(123, store.ast_cache)  # type: ignore[operator]
    self.assertIs(store.ast_cache.setdefault(raw_uri, ProgramNode([], [], [])), ast)
    del store.ast_cache[raw_uri]
    self.assertNotIn(enc_uri, store.ast_cache)

    from sapphire.lsp.workspace_store import normalize_uri

    self.assertEqual(normalize_uri(""), "")
    self.assertEqual(normalize_uri("untitled:Untitled-1"), "untitled:Untitled-1")
    self.assertEqual(
      normalize_uri("file:///c:/proj/a%20b.sp"),
      normalize_uri("file:///C:/proj/a b.sp"),
    )

  def test_normalized_uri_dict_update_and_invalidate_mtime(self):
    from sapphire.lsp.workspace_store import NormalizedUriDict

    d: NormalizedUriDict[int] = NormalizedUriDict()
    d.update({"file:///tmp/my%20dir/a.sp": 1})
    self.assertEqual(d["file:///tmp/my dir/a.sp"], 1)
    d.update([("file:///tmp/my%20dir/b.sp", 2)])
    self.assertEqual(d["file:///tmp/my dir/b.sp"], 2)

    raw_uri = "file:///tmp/my dir/a.sp"
    enc_uri = "file:///tmp/my%20dir/a.sp"
    ws = FakeWorkspace({raw_uri: "func main() {}"})
    store = WorkspaceStore(lambda: ws)
    store.update_analysis(enc_uri, ProgramNode([], [], []), {}, object(), mtime_key=(10, 20))
    self.assertIn(raw_uri, store.mtime_cache)
    store.invalidate_mtime(raw_uri)
    self.assertNotIn(enc_uri, store.mtime_cache)


if __name__ == "__main__":
  unittest.main()
