"""Unit tests for IntrinsicRegistry in src/code_gen/intrinsics.py."""

import unittest
from unittest.mock import MagicMock

from sapphire.code_gen.intrinsics import IntrinsicRegistry, is_builtin_module
from sapphire.parser.ast import CallNode, IdentifierNode, MemberAccessNode


class TestIntrinsicRegistry(unittest.TestCase):
  """Unit tests for intrinsic registry and built-in module detection."""

  def test_is_builtin_module(self):
    self.assertTrue(is_builtin_module("std.math"))
    self.assertTrue(is_builtin_module("std.math.special"))
    self.assertTrue(is_builtin_module("std.testing"))
    self.assertTrue(is_builtin_module("std.os"))
    self.assertTrue(is_builtin_module("std.fs"))
    self.assertTrue(is_builtin_module("std.time"))
    self.assertFalse(is_builtin_module("entities.character"))
    self.assertFalse(is_builtin_module("custom_math"))

  def test_unhandled_call_returns_false(self):
    mock_transpiler = MagicMock()
    custom_call = CallNode(callee=IdentifierNode("custom_function"), arguments=[])
    self.assertFalse(IntrinsicRegistry.try_emit("python", mock_transpiler, custom_call))
    self.assertFalse(IntrinsicRegistry.try_emit("lua", mock_transpiler, custom_call))

  def test_string_size_dispatch(self):
    from sapphire.semantics.semantic_context import MemberResolution

    mock_transpiler = MagicMock()
    member = MemberAccessNode(IdentifierNode("str_var"), "size", False)
    mock_transpiler.get_member_resolution.return_value = MemberResolution(
        is_string_method=True
    )
    call = CallNode(callee=member, arguments=[])

    handled_py = IntrinsicRegistry.try_emit("python", mock_transpiler, call)
    self.assertTrue(handled_py)
    mock_transpiler.emit.assert_any_call("_sp_builtins.len(")

    mock_transpiler.reset_mock()
    mock_transpiler.get_member_resolution.return_value = MemberResolution(
        is_string_method=True
    )
    handled_lua = IntrinsicRegistry.try_emit("lua", mock_transpiler, call)
    self.assertTrue(handled_lua)
    mock_transpiler.emit.assert_any_call("_SP_RT._sapphire_string_size(")

  def test_range_python_named_and_positional_variants(self):
    from sapphire.code_gen.python_transpiler import PythonTranspiler
    from sapphire.parser.ast import ArgumentNode, LiteralNode

    def emit_range(args):
      t = PythonTranspiler()
      call = CallNode(callee=IdentifierNode("range"), arguments=args)
      self.assertTrue(IntrinsicRegistry.try_emit("python", t, call))
      return t.get_output()

    # 1 positional arg: range(10)
    self.assertEqual(
        emit_range([ArgumentNode(None, LiteralNode(10, "int"))]),
        "_sp_builtins.range(10)",
    )
    # 1 positional + named stop: range(1, stop=10)
    self.assertEqual(
        emit_range([
            ArgumentNode(None, LiteralNode(1, "int")),
            ArgumentNode("stop", LiteralNode(10, "int")),
        ]),
        "_sp_builtins.range(1, 10)",
    )
    # Named start and stop: range(start=2, stop=8)
    self.assertEqual(
        emit_range([
            ArgumentNode("start", LiteralNode(2, "int")),
            ArgumentNode("stop", LiteralNode(8, "int")),
        ]),
        "_sp_builtins.range(2, 8)",
    )
    # Named stop and step without start (defaults start to 0): range(stop=10, step=2)
    self.assertEqual(
        emit_range([
            ArgumentNode("stop", LiteralNode(10, "int")),
            ArgumentNode("step", LiteralNode(2, "int")),
        ]),
        "_sp_builtins.range(0, 10, 2)",
    )
    # 2 positional args + named step: range(1, 10, step=3)
    self.assertEqual(
        emit_range([
            ArgumentNode(None, LiteralNode(1, "int")),
            ArgumentNode(None, LiteralNode(10, "int")),
            ArgumentNode("step", LiteralNode(3, "int")),
        ]),
        "_sp_builtins.range(1, 10, 3)",
    )
    # 3 positional args + 1 named arg so len(node.arguments) == 4 and len(pos_args) == 3
    self.assertEqual(
        emit_range([
            ArgumentNode(None, LiteralNode(0, "int")),
            ArgumentNode(None, LiteralNode(10, "int")),
            ArgumentNode(None, LiteralNode(2, "int")),
            ArgumentNode("start", LiteralNode(0, "int")),
        ]),
        "_sp_builtins.range(0, 10, 2)",
    )

  def test_optional_chaining_on_intrinsics_python_and_lua(self):
    from sapphire.code_gen.lua_transpiler import LuaTranspiler
    from sapphire.code_gen.python_transpiler import PythonTranspiler
    from sapphire.semantics.semantic_context import SemanticContext

    ctx = SemanticContext()
    member = MemberAccessNode(IdentifierNode("opt_s"), "upper", True)
    ctx.get_or_create_member(member).is_string_method = True
    call = CallNode(callee=member, arguments=[])

    py_t = PythonTranspiler(semantic_context=ctx)
    self.assertTrue(IntrinsicRegistry.try_emit("python", py_t, call))
    py_out = py_t.get_output()
    self.assertIn("is not None else None", py_out)
    self.assertIn(".upper()", py_out)
    # AST receiver must remain unmodified
    self.assertIsInstance(member.receiver, IdentifierNode)
    self.assertEqual(member.receiver.name, "opt_s")

    lua_t = LuaTranspiler(semantic_context=ctx)
    self.assertTrue(IntrinsicRegistry.try_emit("lua", lua_t, call))
    lua_out = lua_t.get_output()
    self.assertIn("~= nil then return _SP_RT._str_upper(", lua_out)
    self.assertEqual(member.receiver.name, "opt_s")

  def test_reordered_named_intrinsic_preserves_call_order(self):
    from sapphire.code_gen.lua_transpiler import LuaTranspiler
    from sapphire.code_gen.python_transpiler import PythonTranspiler
    from sapphire.parser.ast import ArgumentNode
    from sapphire.semantics.semantic_context import SemanticContext

    ctx = SemanticContext()
    member = MemberAccessNode(IdentifierNode("arr"), "insert", False)
    m_res = ctx.get_or_create_member(member)
    m_res.is_array_method = True
    m_res.array_method = "insert"
    call = CallNode(
        callee=member,
        arguments=[
            ArgumentNode("element", CallNode(IdentifierNode("first"), [])),
            ArgumentNode("index", CallNode(IdentifierNode("second"), [])),
        ],
    )

    py_t = PythonTranspiler(semantic_context=ctx)
    self.assertTrue(IntrinsicRegistry.try_emit("python", py_t, call))
    py_out = py_t.get_output()
    self.assertLess(py_out.index("first()"), py_out.index("second()"))

    lua_t = LuaTranspiler(semantic_context=ctx)
    self.assertTrue(IntrinsicRegistry.try_emit("lua", lua_t, call))
    lua_out = lua_t.get_output()
    self.assertLess(lua_out.index("first()"), lua_out.index("second()"))

  def test_python_assert_and_string_contains_helpers(self):
    from sapphire.code_gen.python_transpiler import PythonTranspiler
    from sapphire.parser.ast import ArgumentNode, LiteralNode
    from sapphire.semantics.semantic_context import SemanticContext

    py_t = PythonTranspiler()
    assert_call = CallNode(
        callee=IdentifierNode("assert"),
        arguments=[ArgumentNode(None, LiteralNode(True, "bool"))],
    )
    self.assertTrue(IntrinsicRegistry.try_emit("python", py_t, assert_call))
    self.assertEqual(py_t.get_output(), '_sapphire_assert(True, "assertion failed")')

    ctx = SemanticContext()
    py_t2 = PythonTranspiler(semantic_context=ctx)
    member = MemberAccessNode(CallNode(IdentifierNode("get_s"), []), "contains", False)
    ctx.get_or_create_member(member).is_string_method = True
    contains_call = CallNode(
        callee=member,
        arguments=[ArgumentNode(None, CallNode(IdentifierNode("get_sub"), []))],
    )
    self.assertTrue(IntrinsicRegistry.try_emit("python", py_t2, contains_call))
    self.assertEqual(py_t2.get_output(), "_sapphire_string_contains(get_s(), get_sub())")

    # PYG-9: Identifier receiver + non-trivial arg must still evaluate recv first.
    py_t3 = PythonTranspiler(semantic_context=ctx)
    member2 = MemberAccessNode(IdentifierNode("s"), "contains", False)
    ctx.get_or_create_member(member2).is_string_method = True
    contains_call2 = CallNode(
        callee=member2,
        arguments=[ArgumentNode(None, CallNode(IdentifierNode("mutate_s"), []))],
    )
    self.assertTrue(IntrinsicRegistry.try_emit("python", py_t3, contains_call2))
    self.assertEqual(py_t3.get_output(), "_sapphire_string_contains(s, mutate_s())")

  def test_lua_intrinsics_use_localized_sp_rt_helpers(self):
    from sapphire.code_gen.lua_transpiler import LuaTranspiler
    from sapphire.parser.ast import ArgumentNode, LiteralNode
    from sapphire.semantics.semantic_context import SemanticContext

    ctx = SemanticContext()

    lua_assert = LuaTranspiler(semantic_context=ctx)
    self.assertTrue(
        IntrinsicRegistry.try_emit(
            "lua",
            lua_assert,
            CallNode(
                callee=IdentifierNode("assert"),
                arguments=[ArgumentNode(None, LiteralNode(True, "bool"))],
            ),
        )
    )
    self.assertEqual(
        lua_assert.get_output(), '_SP_RT._assert(true, "assertion failed")'
    )

    lua_from = LuaTranspiler(semantic_context=ctx)
    from_member = MemberAccessNode(IdentifierNode("String"), "from", False)
    ctx.get_or_create_member(from_member).is_string_from = True
    self.assertTrue(
        IntrinsicRegistry.try_emit(
            "lua",
            lua_from,
            CallNode(
                callee=from_member,
                arguments=[ArgumentNode(None, LiteralNode(42, "int"))],
            ),
        )
    )
    self.assertEqual(lua_from.get_output(), "_SP_RT._tostring(42)")

    lua_contains = LuaTranspiler(semantic_context=ctx)
    c_member = MemberAccessNode(IdentifierNode("s"), "contains", False)
    ctx.get_or_create_member(c_member).is_string_method = True
    self.assertTrue(
        IntrinsicRegistry.try_emit(
            "lua",
            lua_contains,
            CallNode(
                callee=c_member,
                arguments=[ArgumentNode(None, LiteralNode("a", "string"))],
            ),
        )
    )
    self.assertEqual(
        lua_contains.get_output(), '(_SP_RT._str_find(s, "a", 1, true) ~= nil)'
    )


if __name__ == "__main__":
  unittest.main()
