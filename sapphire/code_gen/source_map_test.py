"""Unit tests for Source Map generation and Base64 VLQ encoding."""

import json
import unittest

from sapphire.code_gen.source_map import SourceMapBuilder, encode_vlq


class TestSourceMap(unittest.TestCase):

  def test_encode_vlq(self):
    """Tests Base64 VLQ encoding against standard specification examples."""
    # 0 -> 'A'
    self.assertEqual(encode_vlq(0), "A")
    # 1 -> 'C'
    self.assertEqual(encode_vlq(1), "C")
    # -1 -> 'D'
    self.assertEqual(encode_vlq(-1), "D")
    # 16 -> 'gB'
    self.assertEqual(encode_vlq(16), "gB")

  def test_source_map_builder_v3_json(self):
    """Tests generating a standard V3 Source Map JSON structure."""
    source_code = "let x = 10;\nlet y = 20;\nlet z = x + y;"
    builder = SourceMapBuilder("test.sp", source_code)

    builder.add_mapping(
        gen_line=1, gen_col=0, source_file="test.sp", orig_line=1, orig_col=0
    )
    builder.add_mapping(
        gen_line=2, gen_col=0, source_file="test.sp", orig_line=2, orig_col=0
    )
    builder.add_mapping(
        gen_line=3, gen_col=0, source_file="test.sp", orig_line=3, orig_col=0
    )

    v3_json_str = builder.to_v3_json("test.lua")
    v3_dict = json.loads(v3_json_str)

    self.assertEqual(v3_dict["version"], 3)
    self.assertEqual(v3_dict["file"], "test.lua")
    self.assertEqual(v3_dict["sources"], ["test.sp"])
    self.assertEqual(v3_dict["sourcesContent"], [source_code])
    self.assertTrue(isinstance(v3_dict["mappings"], str))

  def test_to_lua_line_map_table(self):
    """Tests generating the Lua inline lookup table with code snippets."""
    source_code = "let x = 10;\nlet y = 20;\nlet z = x + y;"
    builder = SourceMapBuilder("main.sp", source_code)

    builder.add_mapping(
        gen_line=10, gen_col=0, source_file="main.sp", orig_line=1, orig_col=0
    )
    builder.add_mapping(
        gen_line=11, gen_col=0, source_file="main.sp", orig_line=2, orig_col=0
    )

    lua_table = builder.to_lua_line_map_table()
    self.assertIn('_SP_LINE_MAP = {', lua_table)
    self.assertIn('[10] = { file = "main.sp", line = 1, col = 0, text = "let x = 10;" }', lua_table)
    self.assertIn('[11] = { file = "main.sp", line = 2, col = 0, text = "let y = 20;" }', lua_table)

  def test_symbol_name_mapping(self):
    """Tests mappings containing symbol names."""
    builder = SourceMapBuilder("main.sp", "func foo() {}")
    builder.add_mapping(
        gen_line=1, gen_col=0, source_file="main.sp", orig_line=1, orig_col=0, symbol_name="foo"
    )
    v3_dict = builder.to_v3_dict("main.lua")
    self.assertEqual(v3_dict["names"], ["foo"])
    self.assertTrue(len(v3_dict["mappings"]) > 0)

  def test_add_source_and_content(self):
    """Tests adding additional source files and contents dynamically."""
    builder = SourceMapBuilder("main.sp", "let x = 1;")
    idx = builder.add_source("helper.sp", "let y = 2;")
    self.assertEqual(idx, 1)
    self.assertEqual(builder.sources, ["main.sp", "helper.sp"])
    self.assertEqual(builder.sources_content["helper.sp"], "let y = 2;")

  def test_non_positive_gen_line_ignored_and_missing_content_is_none(self):
    """Verifies gen_line <= 0 does not corrupt VLQ lines and missing content emits None."""
    builder = SourceMapBuilder("main.sp")
    builder.add_mapping(
        gen_line=0, gen_col=0, source_file="main.sp", orig_line=1, orig_col=0
    )
    builder.add_mapping(
        gen_line=-3, gen_col=0, source_file="main.sp", orig_line=1, orig_col=0
    )
    builder.add_mapping(
        gen_line=2, gen_col=0, source_file="main.sp", orig_line=1, orig_col=0
    )
    v3_dict = builder.to_v3_dict("main.lua")
    self.assertEqual(v3_dict["sourcesContent"], [None])
    # Line 1 has no mappings, line 2 has one mapping => starts with ';'
    self.assertTrue(v3_dict["mappings"].startswith(";"))
    self.assertEqual(v3_dict["mappings"].count(";"), 1)

  def test_orig_line_non_positive_and_lua_table_newline_escaping(self):
    """PYG-21: orig_line <= 0 is skipped in VLQ and newlines in source_file are escaped."""
    builder = SourceMapBuilder("a\nb.sp")
    builder.add_mapping(
      gen_line=1, gen_col=0, source_file="a\nb.sp", orig_line=0, orig_col=0
    )
    builder.add_mapping(
      gen_line=2, gen_col=0, source_file="a\nb.sp", orig_line=1, orig_col=0
    )
    vlq = builder.generate_vlq_mappings()
    self.assertNotIn("AADA", vlq)
    self.assertEqual(vlq, ";AAAA")
    lua_table = builder.to_lua_line_map_table()
    self.assertIn('file = "a\\nb.sp"', lua_table)
    # orig_line <= 0 must also be omitted from _SP_LINE_MAP.
    self.assertNotIn("[1] =", lua_table)
    self.assertIn("[2] =", lua_table)

  def test_vlq_roundtrip_negative_deltas_multi_segment_and_multi_source(self):
    """Decodes VLQ mappings with multi-segment lines, negative deltas, and 2 sources."""
    b64 = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
    b64_val = {c: i for i, c in enumerate(b64)}

    def decode_segment(seg: str) -> list[int]:
      vals: list[int] = []
      idx = 0
      while idx < len(seg):
        shift = 0
        res = 0
        while True:
          digit = b64_val[seg[idx]]
          idx += 1
          res |= (digit & 31) << shift
          shift += 5
          if not (digit & 32):
            break
        vals.append(-(res >> 1) if (res & 1) else (res >> 1))
      return vals

    builder = SourceMapBuilder("a.sp", "line1\nline2\nline3\nline4\nline5")
    builder.add_source("b.sp", "b1\nb2")
    # Two segments on gen_line=1 switching source forward, then gen_line=2
    # jumping backwards in source index, orig_line, orig_col, and name_idx.
    builder.add_mapping(1, 0, "a.sp", 5, 10, symbol_name="zeta")
    builder.add_mapping(1, 8, "b.sp", 2, 4, symbol_name="alpha")
    builder.add_mapping(2, 2, "a.sp", 1, 0, symbol_name="zeta")
    # Duplicate gen_line=2 mapping with later gen_col for dedup test.
    builder.add_mapping(2, 9, "a.sp", 3, 2)

    v3 = builder.to_v3_dict("out.lua")
    lines = v3["mappings"].split(";")
    self.assertEqual(len(lines), 2)
    decoded: list[tuple[int, int, int, int, int, int | None]] = []
    src_i = orig_l = orig_c = name_i = 0
    for g_line_idx, line_str in enumerate(lines, start=1):
      g_col = 0
      for seg in line_str.split(","):
        if not seg:
          continue
        fields = decode_segment(seg)
        g_col += fields[0]
        src_i += fields[1]
        orig_l += fields[2]
        orig_c += fields[3]
        nm = None
        if len(fields) == 5:
          name_i += fields[4]
          nm = name_i
        decoded.append((g_line_idx, g_col, src_i, orig_l + 1, orig_c, nm))

    self.assertEqual(
      decoded,
      [
        (1, 0, 0, 5, 10, 0),
        (1, 8, 1, 2, 4, 1),
        (2, 2, 0, 1, 0, 0),
        (2, 9, 0, 3, 2, None),
      ],
    )
    # to_lua_line_map_table deduplicates same gen_line, keeping earliest gen_col.
    lua_tbl = builder.to_lua_line_map_table()
    self.assertEqual(lua_tbl.count("[1] ="), 1)
    self.assertEqual(lua_tbl.count("[2] ="), 1)
    self.assertIn('[2] = { file = "a.sp", line = 1, col = 0', lua_tbl)


if __name__ == "__main__":
  unittest.main()
