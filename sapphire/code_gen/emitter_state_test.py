"""Unit tests for EmitterState, OutputBuffer, and scoped buffer management."""

import unittest

from sapphire.code_gen.emitter_state import EmitterState, OutputBuffer
from sapphire.code_gen.lua_transpiler import LuaTranspiler
from sapphire.code_gen.python_transpiler import PythonTranspiler
from sapphire.parser.ast import IdentifierNode


class TestEmitterStateAndBuffers(unittest.TestCase):
  """Tests OutputBuffer, EmitterState, and BaseTranspiler scoped buffers."""

  def test_output_buffer_emit_indent_dedent(self):
    buf = OutputBuffer()
    self.assertEqual(buf.indent_level, 0)
    buf.dedent()
    self.assertEqual(buf.indent_level, 0)
    buf.indent()
    buf.indent()
    self.assertEqual(buf.indent_level, 2)
    buf.dedent()
    self.assertEqual(buf.indent_level, 1)
    buf.emit("a")
    buf.emit("b")
    self.assertEqual(buf.get_output(), "ab")

  def test_emitter_state_defaults_are_isolated_per_instance(self):
    s1 = EmitterState(test_mode=True)
    s2 = EmitterState()
    s1.moved_vars.add("x")
    s1.unwrap_writebacks["k"] = ("attr", "obj", "f")
    self.assertTrue(s1.test_mode)
    self.assertFalse(s2.test_mode)
    self.assertNotIn("x", s2.moved_vars)
    self.assertEqual(s2.unwrap_writebacks, {})
    self.assertIn("Arena", s2.structs_with_destructor)

  def test_push_pop_and_scoped_buffer_isolation_python(self):
    pt = PythonTranspiler()
    self.assertTrue(pt.is_root_buffer)
    pt.emit("root_a")
    pt.newline()
    self.assertEqual(pt._py_lineno, 2)

    pt.push_buffer()
    self.assertFalse(pt.is_root_buffer)
    pt.emit("nested")
    pt.newline()
    # Captured buffer newlines must not advance root line numbering
    self.assertEqual(pt._py_lineno, 2)
    captured = pt.pop_buffer()
    self.assertEqual(captured, "nested\n")
    self.assertTrue(pt.is_root_buffer)
    self.assertEqual(pt.get_output(), "root_a\n")

    with self.assertRaises(RuntimeError):
      pt.pop_buffer()

  def test_scoped_buffer_restores_on_exception(self):
    lt = LuaTranspiler()
    lt.emit("prefix")
    with self.assertRaises(ValueError):
      with lt.scoped_buffer():
        lt.emit("partial")
        raise ValueError("boom")
    self.assertTrue(lt.is_root_buffer)
    self.assertEqual(lt.get_output(), "prefix")

  def test_capture_expr_shares_state_across_backends(self):
    pt = PythonTranspiler()
    pt._identifier_map["x"] = "_x_1"
    self.assertEqual(pt.capture_expr(IdentifierNode("x")), "_x_1")

    lt = LuaTranspiler()
    lt._identifier_map["y"] = "_y_1"
    self.assertEqual(lt.capture_expr(IdentifierNode("y")), "_y_1")

  def test_get_inferred_type_uses_semantic_context_and_fallback(self):
    from sapphire.semantics.semantic_context import SemanticContext
    from sapphire.semantics.types import PrimitiveType

    ctx = SemanticContext()
    node = IdentifierNode("v")
    int_t = PrimitiveType("int")
    ctx.record_type(node, int_t)

    pt = PythonTranspiler(semantic_context=ctx)
    self.assertIsNone(pt.get_inferred_type(None))
    self.assertEqual(pt.get_inferred_type(node), int_t)

    # Unrecorded node returns None when not in SemanticContext
    other = IdentifierNode("w")
    self.assertIsNone(pt.get_inferred_type(other))
    ctx.record_type(other, PrimitiveType("bool"))
    self.assertEqual(pt.get_inferred_type(other), PrimitiveType("bool"))

  def test_scoped_branch_state_restores_on_exit_and_exception(self):
    lt = LuaTranspiler()
    lt._lifted_short_circuits[1] = "_sc_1"
    lt._lifted_matches[2] = "_m_2"
    lt._identifier_map["x"] = "_MOD.x"

    with lt.scoped_branch_state():
      lt._lifted_short_circuits[99] = "_sc_inner"
      lt._lifted_matches[88] = "_m_inner"
      lt._identifier_map["x"] = "local_x"

    self.assertEqual(lt._lifted_short_circuits, {1: "_sc_1"})
    self.assertEqual(lt._lifted_matches, {2: "_m_2"})
    self.assertEqual(lt._identifier_map, {"x": "_MOD.x"})

    with self.assertRaises(RuntimeError):
      with lt.scoped_branch_state():
        lt._lifted_short_circuits[77] = "_sc_boom"
        raise RuntimeError("boom")
    self.assertEqual(lt._lifted_short_circuits, {1: "_sc_1"})

  def test_scoped_function_state_resets_and_restores_lua(self):
    lt = LuaTranspiler()
    lt.destructor_stack = [["a"]]
    lt.moved_vars = {"m"}
    lt._in_del_repeat = True
    lt._loop_stack = [True]
    lt._plain_local_containers = {"arr"}

    with lt.scoped_function_state():
      self.assertEqual(lt.destructor_stack, [])
      self.assertEqual(lt.moved_vars, set())
      self.assertFalse(lt._in_del_repeat)
      self.assertEqual(lt._loop_stack, [])
      self.assertEqual(lt._plain_local_containers, set())
      lt.destructor_stack = [["inner"]]
      lt._in_del_repeat = True

    self.assertEqual(lt.destructor_stack, [["a"]])
    self.assertEqual(lt.moved_vars, {"m"})
    self.assertTrue(lt._in_del_repeat)
    self.assertEqual(lt._loop_stack, [True])
    self.assertEqual(lt._plain_local_containers, {"arr"})

  def test_shadow_local_names_pops_and_restores(self):
    pt = PythonTranspiler()
    pt._identifier_map = {"a": "_MOD.a", "b": "_MOD.b"}
    with pt.shadow_local_names(["a", "missing"]):
      self.assertEqual(pt._identifier_map, {"b": "_MOD.b"})
    self.assertEqual(pt._identifier_map, {"a": "_MOD.a", "b": "_MOD.b"})

  def test_function_frame_isolates_pending_destroy_and_match_node(self):
    pt = PythonTranspiler()
    sentinel = object()
    pt.state.pending_destroy_moved_vars = ["r"]
    pt.state.current_match_node = sentinel

    with pt.scoped_function_state():
      self.assertEqual(pt.state.pending_destroy_moved_vars, [])
      self.assertIsNone(pt.state.current_match_node)
      pt.state.pending_destroy_moved_vars = ["inner_r"]
      pt.state.current_match_node = object()

    self.assertEqual(pt.state.pending_destroy_moved_vars, ["r"])
    self.assertIs(pt.state.current_match_node, sentinel)


if __name__ == "__main__":
  unittest.main()
