"""Unit tests for ArenaChecker in src/semantics/arena_checker.py."""

import unittest

from sapphire.parser.ast import (
  BinaryOpNode,
  BlockNode,
  CallNode,
  CastExprNode,
  CloneNode,
  ExprStmtNode,
  IdentifierNode,
  LambdaNode,
  LambdaParamNode,
  LiteralNode,
  MapEntryNode,
  MapLiteralNode,
  MatchCaseNode,
  MatchExprNode,
  MemberAccessNode,
  MoveNode,
  ReturnNode,
  StructInitializerNode,
  TernaryExprNode,
  UnaryOpNode,
  VarDeclNode,
)
from sapphire.semantics.arena_checker import (
  ArenaChecker,
  ArenaDepEntry,
  _dedup_dep_entries,
)
from sapphire.semantics.symbol_table import (
  ArenaType,
  OptionalType,
  PrimitiveType,
  StructType,
  SymbolTable,
  TraitType,
  VariableSymbol,
)


class TestArenaChecker(unittest.TestCase):
  """Unit tests for arena dependency and lifetime scope checks."""

  def test_arena_dep_entry_fields_unpacking_and_dedup(self):
    sym_a1 = VariableSymbol("a", ArenaType(), is_mutable=False)
    sym_a2 = VariableSymbol("a", ArenaType(), is_mutable=False)
    e1 = ArenaDepEntry("a", 0, sym_a1)
    self.assertEqual(e1.name, "a")
    self.assertEqual(e1.generation, 0)
    self.assertIs(e1.symbol, sym_a1)
    # Transitional 3-tuple unpacking and indexing remain supported.
    name, gen, sym = e1
    self.assertEqual((name, gen, sym), ("a", 0, sym_a1))
    self.assertEqual((e1[0], e1[1], e1[2]), ("a", 0, sym_a1))
    # Deduplication preserves distinct shadowed symbols with identical names.
    deduped = _dedup_dep_entries([e1, ("a", 0, sym_a1), ("a", 0, sym_a2)])
    self.assertEqual(len(deduped), 2)
    self.assertIsInstance(deduped[1], ArenaDepEntry)
    self.assertIs(deduped[1].symbol, sym_a2)

  def test_get_arena_dependency_identifier(self):
    st = SymbolTable()
    sym = VariableSymbol("my_vec", PrimitiveType("int"), is_mutable=False)
    sym.arena_dependency = "arena_a"
    st.define("my_vec", sym)

    dep = ArenaChecker.get_arena_dependency(st, IdentifierNode("my_vec"))
    self.assertEqual(dep, "arena_a")

  def test_get_arena_dependency_struct_initializer(self):
    st = SymbolTable()
    init_node = StructInitializerNode(
      struct_name="Vector",
      fields=[],
      arena_expr=IdentifierNode("arena_b"),
    )
    dep = ArenaChecker.get_arena_dependency(st, init_node)
    self.assertEqual(dep, "arena_b")

  def test_get_arena_dependency_call_node(self):
    from sapphire.parser.ast import ArgumentNode
    from sapphire.semantics.symbol_table import ArenaType

    st = SymbolTable()
    st.define(
      "arena_call", VariableSymbol("arena_call", ArenaType(), is_mutable=True)
    )
    call_node = CallNode(
      callee=IdentifierNode("make_enemy"),
      arguments=[ArgumentNode(None, IdentifierNode("arena_call"))],
    )
    dep = ArenaChecker.get_arena_dependency(st, call_node)
    self.assertEqual(dep, "arena_call")

  def test_get_arena_dependency_clone_node(self):
    st = SymbolTable()
    clone_node = CloneNode(
      expr=IdentifierNode("my_var"),
      arena_expr=IdentifierNode("arena_c"),
    )
    dep = ArenaChecker.get_arena_dependency(st, clone_node)
    self.assertEqual(dep, "arena_c")

  def test_is_descendant_scope(self):
    st = SymbolTable()
    parent_scope = st.current_scope
    st.enter_scope()
    child_scope = st.current_scope

    self.assertTrue(ArenaChecker.is_descendant_scope(child_scope, parent_scope))
    self.assertFalse(
      ArenaChecker.is_descendant_scope(parent_scope, child_scope)
    )

  def test_validate_arena_escape(self):
    st = SymbolTable()
    parent_scope = st.current_scope
    arena_sym = VariableSymbol("arena_sub", ArenaType(), is_mutable=True)
    st.enter_scope()
    st.define("arena_sub", arena_sym)

    proto_t = StructType("Goblin", is_prototype=True)
    val_sym = VariableSymbol("val", proto_t, is_mutable=False)
    val_sym.arena_dep_records = [("arena_sub", 0)]
    val_sym.arena_dependency = "arena_sub"
    st.define("val", val_sym)

    target_sym = VariableSymbol("out", proto_t, is_mutable=False)
    target_sym.scope_defined = parent_scope

    errors = []
    ArenaChecker.validate_arena_escape(
      st, target_sym, IdentifierNode("val"), errors.append
    )
    self.assertEqual(len(errors), 1)
    self.assertIn(
      "cannot hold a reference to an object allocated in nested arena",
      errors[0],
    )

  def test_validate_arena_escape_no_dep_and_missing_sym(self):
    st = SymbolTable()
    proto_t = StructType("Goblin", is_prototype=True)
    target_sym = VariableSymbol("out", proto_t, is_mutable=False)
    errors = []

    # 1. No arena dependency on expression node
    sym_nodep = VariableSymbol("nodep", proto_t, is_mutable=False)
    st.define("nodep", sym_nodep)
    ArenaChecker.validate_arena_escape(
      st, target_sym, IdentifierNode("nodep"), errors.append
    )
    self.assertEqual(len(errors), 0)

    # 2. Arena dependency references missing symbol in symbol table
    val_sym = VariableSymbol("val", proto_t, is_mutable=False)
    val_sym.arena_dep_records = [("nonexistent_arena", 0)]
    val_sym.arena_dependency = "nonexistent_arena"
    st.define("val", val_sym)

    ArenaChecker.validate_arena_escape(
      st, target_sym, IdentifierNode("val"), errors.append
    )
    self.assertEqual(len(errors), 0)

  def test_same_scope_lifo_and_mutability_checks(self):
    from sapphire.semantics.types import FunctionType, StructField, StructMethod

    st = SymbolTable()
    proto_t = StructType("Goblin", is_prototype=True)
    # Plain destructor-less proto handle declared before Arena in the same
    # scope runs no user code on drop and is allowed.
    out_sym = VariableSymbol("out", OptionalType(proto_t), is_mutable=True)
    st.define("out", out_sym)
    # RAII wrapper defining __del__() runs user code after Arena drops and is
    # still rejected.
    wrapper_t = StructType("Watcher")
    wrapper_t.fields["target"] = StructField("target", proto_t, is_mutable=True)
    wrapper_t.methods["__del__"] = StructMethod(
      "__del__", FunctionType([], PrimitiveType("none")), None
    )
    watcher_sym = VariableSymbol(
      "watcher", OptionalType(wrapper_t), is_mutable=True
    )
    st.define("watcher", watcher_sym)
    late_arena = VariableSymbol("late_arena", ArenaType(), is_mutable=True)
    st.define("late_arena", late_arena)

    val_sym = VariableSymbol("val", proto_t, is_mutable=False)
    val_sym.arena_dep_records = [("late_arena", 0)]
    st.define("val", val_sym)

    ok_errors = []
    ArenaChecker.validate_arena_escape(
      st, out_sym, IdentifierNode("val"), ok_errors.append
    )
    self.assertEqual(len(ok_errors), 0)

    errors = []
    ArenaChecker.validate_arena_escape(
      st, watcher_sym, IdentifierNode("val"), errors.append
    )
    self.assertEqual(len(errors), 1)
    self.assertIn("later-declared arena", errors[0])

    # Immutable arena fails mutability validation
    immut_arena = VariableSymbol("immut_a", ArenaType(), is_mutable=False)
    st.define("immut_a", immut_arena)
    mut_errors = []
    ArenaChecker.validate_arena_mutability(
      st, IdentifierNode("immut_a"), mut_errors.append
    )
    self.assertEqual(len(mut_errors), 1)
    self.assertIn("immutable Arena 'immut_a'", mut_errors[0])

    # Primitive field cannot retain arena deps
    int_sym = VariableSymbol("count", PrimitiveType("int"), is_mutable=False)
    st.define("count", int_sym)
    int_errors = []
    ArenaChecker.validate_arena_escape(
      st, int_sym, IdentifierNode("val"), int_errors.append
    )
    self.assertEqual(len(int_errors), 0)
    self.assertEqual(int_sym.arena_dep_records, [])

  def test_validate_arena_mutability_variants(self):
    st = SymbolTable()
    # MoveNode arena target
    errs = []
    ArenaChecker.validate_arena_mutability(st, MoveNode("a"), errs.append)
    self.assertIn("moved Arena", errs[0])

    # Moved IdentifierNode
    moved_a = VariableSymbol("moved_a", ArenaType(), is_mutable=True)
    moved_a.is_moved = True
    st.define("moved_a", moved_a)
    errs = []
    ArenaChecker.validate_arena_mutability(
      st, IdentifierNode("moved_a"), errs.append
    )
    self.assertIn("moved Arena", errs[0])

    # MemberAccessNode without root identifier
    errs = []
    ArenaChecker.validate_arena_mutability(
      st, MemberAccessNode(LiteralNode(1, "int"), "arena", False), errs.append
    )
    self.assertIn("not a temporary expression", errs[0])

    # MemberAccessNode with moved root
    holder = VariableSymbol("holder", StructType("H"), is_mutable=True)
    holder.is_moved = True
    st.define("holder", holder)
    errs = []
    ArenaChecker.validate_arena_mutability(
      st,
      MemberAccessNode(IdentifierNode("holder"), "arena", False),
      errs.append,
    )
    self.assertIn("moved Arena owner", errs[0])

    # MemberAccessNode with immutable root
    immut_holder = VariableSymbol("immut_h", StructType("H"), is_mutable=False)
    st.define("immut_h", immut_holder)
    errs = []
    ArenaChecker.validate_arena_mutability(
      st,
      MemberAccessNode(IdentifierNode("immut_h"), "arena", False),
      errs.append,
    )
    self.assertIn("immutable binding", errs[0])

    # MemberAccessNode with immutable Arena field on mutable root
    box_t = StructType("Box")
    box_t.fields["arena"] = VariableSymbol(
      "arena", ArenaType(), is_mutable=False
    )
    mut_box = VariableSymbol("mut_box", box_t, is_mutable=True)
    st.define("mut_box", mut_box)
    recv = IdentifierNode("mut_box")
    fake_checker = type(
      "C",
      (),
      {
        "node_types": {recv: box_t},
        "has_shared_ref_base": lambda self, n: False,
      },
    )()
    errs = []
    ArenaChecker.validate_arena_mutability(
      st,
      MemberAccessNode(recv, "arena", False),
      errs.append,
      checker=fake_checker,
    )
    self.assertIn("immutable Arena field", errs[0])

    # Temporary expression
    errs = []
    ArenaChecker.validate_arena_mutability(
      st, LiteralNode(1, "int"), errs.append
    )
    self.assertIn("not a temporary expression", errs[0])

  def test_collect_arena_deps_compound_and_lambda_expressions(self):
    st = SymbolTable()
    proto_t = StructType("Goblin", is_prototype=True)
    v1 = VariableSymbol("v1", proto_t, is_mutable=False)
    v1.arena_dependency = "a1"
    st.define("v1", v1)

    v2 = VariableSymbol("v2", proto_t, is_mutable=False)
    v2.arena_dep_records = [("a2", 0)]
    st.define("v2", v2)

    # MapLiteralNode, TernaryExprNode, BinaryOpNode(??), UnaryOpNode, CastExprNode
    m = MapLiteralNode(
      [MapEntryNode(IdentifierNode("v1"), IdentifierNode("v2"))]
    )
    self.assertEqual(
      ArenaChecker.collect_arena_deps(st, m), [("a1", 0), ("a2", 0)]
    )
    tern = TernaryExprNode(
      LiteralNode(True, "bool"), IdentifierNode("v1"), IdentifierNode("v2")
    )
    self.assertEqual(
      ArenaChecker.collect_arena_deps(st, tern), [("a1", 0), ("a2", 0)]
    )
    coal = BinaryOpNode(IdentifierNode("v1"), "??", IdentifierNode("v2"))
    self.assertEqual(
      ArenaChecker.collect_arena_deps(st, coal), [("a1", 0), ("a2", 0)]
    )
    cast = CastExprNode(
      UnaryOpNode("-", IdentifierNode("v1")), PrimitiveType("int")
    )
    self.assertEqual(ArenaChecker.collect_arena_deps(st, cast), [("a1", 0)])

    # MatchExprNode with BlockNode cases: discarded ReturnNode/ExprStmtNode
    # do not yield values from the match expression (FP-14).
    match_discarded = MatchExprNode(
      LiteralNode(1, "int"),
      [
        MatchCaseNode(
          LiteralNode(1, "int"),
          BlockNode([ReturnNode([IdentifierNode("v1")])]),
        ),
        MatchCaseNode(
          LiteralNode(2, "int"),
          BlockNode([ExprStmtNode(IdentifierNode("v2"))]),
        ),
      ],
    )
    self.assertEqual(ArenaChecker.collect_arena_deps(st, match_discarded), [])
    match_expr = MatchExprNode(
      LiteralNode(1, "int"),
      [
        MatchCaseNode(LiteralNode(1, "int"), IdentifierNode("v1")),
        MatchCaseNode(LiteralNode(2, "int"), IdentifierNode("v2")),
      ],
    )
    self.assertEqual(
      ArenaChecker.collect_arena_deps(st, match_expr), [("a1", 0), ("a2", 0)]
    )

    # Lambda capturing IdentifierNode, MoveNode, VarDeclNode, and nested LambdaNode
    lam = LambdaNode(
      [LambdaParamNode("p")],
      None,
      BlockNode(
        [
          VarDeclNode(False, ["local_v"], exprs=IdentifierNode("v1")),
          ExprStmtNode(
            LambdaNode(
              [LambdaParamNode("inner_p")],
              None,
              MoveNode("v2"),
            )
          ),
        ]
      ),
    )
    self.assertEqual(
      ArenaChecker.collect_arena_deps(st, lam), [("a1", 0), ("a2", 0)]
    )

  def test_phase3_arena_and_stack_borrow_edge_cases(self):
    from sapphire.parser.ast import YieldNode
    from sapphire.semantics.borrow_checker import BorrowChecker
    from sapphire.semantics.symbol_table import SharedRefType

    st = SymbolTable()
    proto_t = StructType("Goblin", is_prototype=True)
    v1 = VariableSymbol("v1", proto_t, is_mutable=False)
    v1.arena_dep_records = [("a1", 0)]
    st.define("v1", v1)

    # 1. MatchExprNode with YieldNode inside block arm
    match_yield = MatchExprNode(
      LiteralNode(1, "int"),
      [
        MatchCaseNode(
          LiteralNode(1, "int"),
          BlockNode([YieldNode([IdentifierNode("v1")])]),
        )
      ],
    )
    self.assertEqual(
      ArenaChecker.collect_arena_deps(st, match_yield), [("a1", 0)]
    )

    # 2. MatchExprNode stack borrow collection
    cb = VariableSymbol("cb", PrimitiveType("none"), is_mutable=False)
    cb.stack_borrow_symbols = {"local_x"}
    st.define("cb", cb)
    match_sb = MatchExprNode(
      LiteralNode(1, "int"),
      [
        MatchCaseNode(
          LiteralNode(1, "int"),
          BlockNode([YieldNode([IdentifierNode("cb")])]),
        )
      ],
    )
    self.assertEqual(
      BorrowChecker.collect_stack_borrow_symbols(st, match_sb), {"local_x"}
    )

    # 3. Multi-var VarDeclNode in lambda captures second expr
    lam_multi = LambdaNode(
      [],
      None,
      BlockNode(
        [
          VarDeclNode(
            False,
            ["x", "y"],
            exprs=[LiteralNode(1, "int"), IdentifierNode("v1")],
          )
        ]
      ),
    )
    self.assertEqual(
      ArenaChecker.collect_arena_deps(st, lam_multi), [("a1", 0)]
    )

    # 4. CallNode with callable variable callee carrying arena dep
    fn_var = VariableSymbol("get_v1", PrimitiveType("none"), is_mutable=False)
    fn_var.arena_dep_records = [("a1", 0)]
    st.define("get_v1", fn_var)
    self.assertEqual(
      ArenaChecker.collect_arena_deps(
        st, CallNode(IdentifierNode("get_v1"), [])
      ),
      [("a1", 0)],
    )

    # 5. Intermediate immutable field in arena chain
    inner_t = StructType("Inner")
    inner_t.fields["arena"] = VariableSymbol(
      "arena", ArenaType(), is_mutable=True
    )
    outer_t = StructType("Outer")
    outer_t.fields["const_inner"] = VariableSymbol(
      "const_inner", inner_t, is_mutable=False
    )
    outer_sym = VariableSymbol("o", outer_t, is_mutable=True)
    st.define("o", outer_sym)
    o_id = IdentifierNode("o")
    o_inner = MemberAccessNode(o_id, "const_inner", False)
    o_arena = MemberAccessNode(o_inner, "arena", False)
    fake_checker = type(
      "C",
      (),
      {
        "node_types": {o_id: outer_t, o_inner: inner_t},
        "has_shared_ref_base": lambda self, n: False,
      },
    )()
    errs = []
    ArenaChecker.validate_arena_mutability(
      st, o_arena, errs.append, checker=fake_checker
    )
    self.assertTrue(errs)
    self.assertIn("immutable Arena field 'const_inner'", errs[0])

    # 6. SharedRef-backed arena rejected
    sr_sym = VariableSymbol("sr", SharedRefType(inner_t), is_mutable=True)
    st.define("sr", sr_sym)
    sr_arena = MemberAccessNode(IdentifierNode("sr"), "arena", False)
    fake_sr_checker = type(
      "C", (), {"node_types": {}, "has_shared_ref_base": lambda self, n: True}
    )()
    errs = []
    ArenaChecker.validate_arena_mutability(
      st, sr_arena, errs.append, checker=fake_sr_checker
    )
    self.assertTrue(errs)
    self.assertIn("SharedRef", errs[0])

  def test_local_trait_arena_safe_check(self):
    """Traits are heap-safe by default; @arena_safe marks arena-capable traits."""
    host_trait = TraitType("HostImage")
    struct_trait = TraitType("Drawable")
    arena_trait = TraitType("Combatant", is_arena_safe=True)

    # Normal traits are heap-safe locally without closed-world context
    self.assertFalse(
      ArenaChecker.type_can_hold_arena_ref(host_trait, is_box_check=True)
    )
    self.assertFalse(
      ArenaChecker.type_can_hold_arena_ref(struct_trait, is_box_check=True)
    )
    self.assertFalse(
      ArenaChecker.type_can_hold_arena_ref(struct_trait, is_box_check=False)
    )
    # @arena_safe traits may hold arena refs and cannot be heap-boxed
    self.assertTrue(
      ArenaChecker.type_can_hold_arena_ref(arena_trait, is_box_check=True)
    )
    self.assertTrue(
      ArenaChecker.type_can_hold_arena_ref(arena_trait, is_box_check=False)
    )

  def test_phase1_helpers_own_arena_params_and_stack_borrow_types(self):
    """Covers type_owns_arena, symbol_outlives param pair, and stack borrow types."""
    from sapphire.semantics.borrow_checker import BorrowChecker
    from sapphire.semantics.symbol_table import (
      CoroutineType,
      FunctionType,
      StructField,
    )

    # 1. type_owns_arena
    self.assertTrue(ArenaChecker.type_owns_arena(ArenaType()))
    self.assertTrue(ArenaChecker.type_owns_arena(OptionalType(ArenaType())))
    holder_t = StructType("World")
    holder_t.fields["arena"] = StructField(
      "arena", ArenaType(), is_mutable=True
    )
    self.assertTrue(ArenaChecker.type_owns_arena(holder_t))
    plain_t = StructType("Stats")
    plain_t.fields["total"] = StructField(
      "total", PrimitiveType("int"), is_mutable=True
    )
    self.assertFalse(ArenaChecker.type_owns_arena(plain_t))

    # 2. BorrowChecker.type_can_hold_stack_borrow
    self.assertFalse(
      BorrowChecker.type_can_hold_stack_borrow(PrimitiveType("int"))
    )
    self.assertFalse(BorrowChecker.type_can_hold_stack_borrow(plain_t))
    self.assertTrue(
      BorrowChecker.type_can_hold_stack_borrow(
        FunctionType([], PrimitiveType("int"))
      )
    )
    self.assertTrue(
      BorrowChecker.type_can_hold_stack_borrow(
        CoroutineType(PrimitiveType("int"))
      )
    )
    cb_holder = StructType("CbHolder")
    cb_holder.fields["cb"] = StructField(
      "cb", FunctionType([], PrimitiveType("int")), is_mutable=True
    )
    self.assertTrue(BorrowChecker.type_can_hold_stack_borrow(cb_holder))

    # 3. symbol_outlives does not compare decl_order across borrowed func inputs
    st = SymbolTable()
    st.enter_scope()
    p1 = VariableSymbol("out", plain_t, is_mutable=True, is_parameter=True)
    p2 = VariableSymbol("a", ArenaType(), is_mutable=True, is_parameter=True)
    local_a = VariableSymbol("local_a", ArenaType(), is_mutable=True)
    st.define("out", p1)
    st.define("a", p2)
    st.define("local_a", local_a)
    self.assertFalse(ArenaChecker.symbol_outlives(p1, p2))
    self.assertFalse(ArenaChecker.symbol_outlives(p2, p1))
    self.assertTrue(ArenaChecker.symbol_outlives(p1, local_a))

  def test_arena_checker_helper_edge_cases(self):
    """Covers ArenaChecker type-reachability, proto-value, clone-init, and
    return-escape helper branches.
    """
    from sapphire.parser.ast import (
      ArgumentNode,
      ArrayLiteralNode,
      AssignmentNode,
      BasicTypeNode,
      ForNode,
      IfNode,
      YieldNode,
    )
    from sapphire.semantics.symbol_table import (
      ArrayType,
      CoroutineType,
      FunctionType,
      InferredType,
      MapType,
      RefType,
      StructField,
      StructMethod,
    )

    proto_t = StructType("Goblin", is_prototype=True)
    plain_t = StructType("Point")
    plain_t.fields["x"] = StructField(
      "x", PrimitiveType("int"), is_mutable=True
    )
    holder_t = StructType("Squad")
    holder_t.fields["lead"] = StructField("lead", proto_t, is_mutable=True)
    cyc_t = StructType("Cyclic")
    cyc_t.fields["self_ref"] = StructField(
      "self_ref", OptionalType(cyc_t), is_mutable=True
    )

    # 1. type_contains_proto across all type kinds
    self.assertFalse(ArenaChecker.type_contains_proto(None))
    self.assertFalse(ArenaChecker.type_contains_proto(InferredType()))
    self.assertFalse(ArenaChecker.type_contains_proto(PrimitiveType("int")))
    self.assertTrue(ArenaChecker.type_contains_proto(FunctionType([], proto_t)))
    self.assertFalse(
      ArenaChecker.type_contains_proto(FunctionType([], PrimitiveType("int")))
    )
    self.assertTrue(ArenaChecker.type_contains_proto(OptionalType(proto_t)))
    self.assertTrue(ArenaChecker.type_contains_proto(ArrayType(proto_t)))
    self.assertTrue(
      ArenaChecker.type_contains_proto(MapType(PrimitiveType("int"), proto_t))
    )
    self.assertTrue(ArenaChecker.type_contains_proto(CoroutineType(proto_t)))
    self.assertTrue(ArenaChecker.type_contains_proto(RefType(proto_t)))
    self.assertTrue(ArenaChecker.type_contains_proto(holder_t))
    self.assertFalse(ArenaChecker.type_contains_proto(cyc_t))

    # 2. type_can_hold_arena_ref & types_can_transfer_arena_ref parent_names
    st = SymbolTable()
    st.define_type("Squad", holder_t)
    child_t = StructType("EliteSquad", parent_names=["Squad"])
    self.assertTrue(
      ArenaChecker.type_can_hold_arena_ref(
        child_t, is_box_check=True, symbol_table=st
      )
    )
    self.assertTrue(
      ArenaChecker.types_can_transfer_arena_ref(
        proto_t, child_t, symbol_table=st
      )
    )
    self.assertFalse(
      ArenaChecker.types_can_transfer_arena_ref(
        plain_t, child_t, receiver_cannot_rebind=True, symbol_table=st
      )
    )

    # 3. type_has_destructor across container, Arena, Ref, and cyclic types
    self.assertTrue(ArenaChecker.type_has_destructor(None))
    self.assertTrue(ArenaChecker.type_has_destructor(InferredType()))
    self.assertTrue(ArenaChecker.type_has_destructor(ArenaType()))
    self.assertTrue(
      ArenaChecker.type_has_destructor(
        MapType(PrimitiveType("int"), ArenaType())
      )
    )
    dtor_t = StructType("Res")
    dtor_t.methods["__del__"] = StructMethod(
      "__del__", FunctionType([], PrimitiveType("none")), None
    )
    self.assertTrue(ArenaChecker.type_has_destructor(RefType(dtor_t)))
    self.assertFalse(ArenaChecker.type_has_destructor(cyc_t))

    # 4. _collect_clone_init_dep_entries fallback AST walker
    st.enter_scope()
    a_sym = VariableSymbol("a", ArenaType(), is_mutable=True)
    g_sym = VariableSymbol("g", proto_t, is_mutable=False)
    g_sym.arena_dep_entries = [("a", 0, a_sym)]
    st.define("a", a_sym)
    st.define("g", g_sym)
    stmts = [
      BlockNode(
        [
          IfNode(
            LiteralNode(True, "bool"),
            BlockNode(
              [
                AssignmentNode(
                  [MemberAccessNode(IdentifierNode("self"), "ally", False)],
                  "=",
                  [IdentifierNode("g")],
                )
              ]
            ),
            None,
          ),
          ForNode(
            False,
            "i",
            ArrayLiteralNode([]),
            BlockNode(
              [
                ExprStmtNode(
                  CallNode(
                    MemberAccessNode(IdentifierNode("self"), "attach", False),
                    [ArgumentNode(None, IdentifierNode("g"))],
                  )
                ),
                ExprStmtNode(
                  CallNode(
                    IdentifierNode("helper"),
                    [
                      ArgumentNode(None, IdentifierNode("self")),
                      ArgumentNode(None, IdentifierNode("g")),
                    ],
                  )
                ),
              ]
            ),
          ),
        ]
      )
    ]
    clone_deps = ArenaChecker._collect_clone_init_dep_entries(st, stmts, None)
    self.assertTrue(any(d[0] == "a" for d in clone_deps))

    # 5. _expr_may_carry_param_arena_ref across ternary, ??, unary, match
    p_sym = VariableSymbol("pg", proto_t, is_mutable=False, is_parameter=True)
    p_sym.has_param_arena_ref = True
    st.define("pg", p_sym)
    self.assertTrue(
      ArenaChecker._expr_may_carry_param_arena_ref(
        st,
        TernaryExprNode(
          LiteralNode(True, "bool"),
          LiteralNode(None, "none"),
          IdentifierNode("pg"),
        ),
      )
    )
    self.assertTrue(
      ArenaChecker._expr_may_carry_param_arena_ref(
        st, BinaryOpNode(LiteralNode(None, "none"), "??", IdentifierNode("pg"))
      )
    )
    self.assertFalse(
      ArenaChecker._expr_may_carry_param_arena_ref(
        st, BinaryOpNode(LiteralNode(1, "int"), "+", LiteralNode(2, "int"))
      )
    )
    self.assertTrue(
      ArenaChecker._expr_may_carry_param_arena_ref(
        st, UnaryOpNode("!", IdentifierNode("pg"))
      )
    )
    self.assertTrue(
      ArenaChecker._expr_may_carry_param_arena_ref(
        st,
        MatchExprNode(
          LiteralNode(1, "int"),
          [
            MatchCaseNode(
              [LiteralNode(1, "int")],
              BlockNode([YieldNode([IdentifierNode("pg")])]),
            )
          ],
        ),
      )
    )
    self.assertTrue(
      ArenaChecker._expr_may_carry_param_arena_ref(
        st,
        MatchExprNode(
          LiteralNode(1, "int"),
          [
            MatchCaseNode(
              [LiteralNode(1, "int")],
              BlockNode([ReturnNode([IdentifierNode("pg")])]),
            )
          ],
        ),
      )
    )
    self.assertTrue(
      ArenaChecker._expr_may_carry_param_arena_ref(
        st,
        MatchExprNode(
          LiteralNode(1, "int"),
          [
            MatchCaseNode(
              [LiteralNode(1, "int")],
              BlockNode([ExprStmtNode(IdentifierNode("pg"))]),
            )
          ],
        ),
      )
    )
    self.assertTrue(
      ArenaChecker._expr_may_carry_param_arena_ref(
        st,
        MatchExprNode(
          LiteralNode(1, "int"),
          [MatchCaseNode([LiteralNode(1, "int")], IdentifierNode("pg"))],
        ),
      )
    )

    # 6. _expr_may_contain_proto_value across literals, containers, ternary, ??
    self.assertFalse(ArenaChecker._expr_may_contain_proto_value(st, None))
    self.assertFalse(
      ArenaChecker._expr_may_contain_proto_value(st, LiteralNode(None, "none"))
    )
    self.assertFalse(
      ArenaChecker._expr_may_contain_proto_value(st, ArrayLiteralNode([]))
    )
    self.assertFalse(
      ArenaChecker._expr_may_contain_proto_value(
        st,
        MapLiteralNode(
          [MapEntryNode(LiteralNode("k", "String"), LiteralNode(None, "none"))]
        ),
      )
    )
    self.assertTrue(
      ArenaChecker._expr_may_contain_proto_value(
        st,
        StructInitializerNode("Goblin", [], arena_expr=IdentifierNode("a")),
      )
    )
    self.assertFalse(
      ArenaChecker._expr_may_contain_proto_value(
        st,
        StructInitializerNode(
          "Squad", [ArgumentNode("lead", LiteralNode(None, "none"))]
        ),
      )
    )
    self.assertFalse(
      ArenaChecker._expr_may_contain_proto_value(
        st,
        TernaryExprNode(
          LiteralNode(True, "bool"),
          LiteralNode(None, "none"),
          LiteralNode(None, "none"),
        ),
      )
    )
    self.assertFalse(
      ArenaChecker._expr_may_contain_proto_value(
        st,
        BinaryOpNode(
          LiteralNode(None, "none"), "??", LiteralNode(None, "none")
        ),
      )
    )
    self.assertFalse(
      ArenaChecker._expr_may_contain_proto_value(
        st, CastExprNode(LiteralNode(None, "none"), BasicTypeNode("int"))
      )
    )

    # 7. validate_return_escape on TernaryExprNode, ??, and reassigned arena
    a_sym.arena_generation = 1
    errs: list[str] = []
    ArenaChecker.validate_return_escape(
      st,
      st.current_scope,
      TernaryExprNode(
        LiteralNode(True, "bool"),
        IdentifierNode("g"),
        BinaryOpNode(IdentifierNode("g"), "??", IdentifierNode("g")),
      ),
      lambda msg, _node=None: errs.append(msg),
      is_local_scope_fn=lambda _sc: True,
    )
    self.assertTrue(any("moved or reassigned Arena" in e for e in errs))

  def _parse(self, source: str):
    from antlr4 import CommonTokenStream, InputStream

    from sapphire.parser.ast_builder import ASTBuilder
    from sapphire.parser.gen.SapphireLexer import SapphireLexer
    from sapphire.parser.gen.SapphireParser import SapphireParser

    stream = CommonTokenStream(SapphireLexer(InputStream(source)))
    parser = SapphireParser(stream)
    tree = parser.program()
    self.assertEqual(parser.getNumberOfSyntaxErrors(), 0)
    return ASTBuilder().visit(tree)

  def _check_source(self, source: str) -> None:
    from sapphire.semantics.type_checker import TypeChecker

    ast = self._parse(source)
    TypeChecker().check(ast)

  def _expect_source_error(self, source: str, expected_substr: str) -> None:
    from sapphire.semantics.type_checker import SemanticError

    with self.assertRaises(SemanticError) as ctx:
      self._check_source(source)
    self.assertIn(expected_substr, str(ctx.exception))

  def test_sem9_match_block_arm_local_bindings_and_loops_arena_escape(self):
    self._expect_source_error(
      """
      proto Goblin { var hp: int = 10; }
      func escape(flag: bool): Goblin {
        var a = Arena();
        return match flag {
          true -> { let g = Goblin { hp = 1 } in a; yield g; },
          false -> { let g = Goblin { hp = 2 } in a; yield g; },
        };
      }
      """,
      "local arena 'a'",
    )

    self._expect_source_error(
      """
      proto Goblin { var hp: int = 10; }
      func escape_while(flag: bool): Goblin {
        var a = Arena();
        let g = Goblin { hp = 1 } in a;
        return match flag {
          true -> { while true { yield g; } yield g; },
          false -> g,
        };
      }
      """,
      "local arena 'a'",
    )

    self._expect_source_error(
      """
      proto Goblin { var hp: int = 10; }
      func escape_guard(flag: bool, opt: Goblin?): Goblin {
        var a = Arena();
        return match flag {
          true -> {
            let fallback = Goblin { hp = 1 } in a;
            guard let g ?= opt else { yield fallback; }
            yield g;
          },
          false -> Goblin { hp = 2 } in a,
        };
      }
      """,
      "local arena 'a'",
    )

    self._expect_source_error(
      """
      proto Goblin { var hp: int = 10; }
      func escape_arm_arena(flag: bool): Goblin {
        var outer_a = Arena();
        let out = match flag {
          true -> {
            var arm_a = Arena();
            let g = Goblin { hp = 1 } in arm_a;
            yield g;
          },
          false -> Goblin { hp = 2 } in outer_a,
        };
        return out;
      }
      """,
      "arm_a",
    )

  def test_sem10_lambda_param_arena_and_function_param_escapes(self):
    self._expect_source_error(
      """
      proto Goblin { var hp: int = 10; }
      var global_cb: (() -> int)? = none;
      func leak(g: Goblin) {
        global_cb = () -> g.hp;
      }
      """,
      "module-level global 'global_cb'",
    )

    self._expect_source_error(
      """
      proto Goblin { var hp: int = 10; }
      func leak(g: Goblin) {
        let r = Ref(() -> g.hp);
        let _ = r;
      }
      """,
      "Ref",
    )

    self._expect_source_error(
      """
      var global_fn: (() -> int)? = none;
      func stash(f: () -> int) {
        global_fn = f;
      }
      """,
      "module-level global 'global_fn'",
    )

    self._expect_source_error(
      """
      func stash(f: () -> int) {
        let r = Ref(f);
        let _ = r;
      }
      """,
      "Ref",
    )

    # Stateless functions and non-capturing lambdas remain allowed in Ref
    self._check_source(
      """
      func top(): int { return 42; }
      func ok() {
        let r1 = Ref(top);
        let r2 = Ref(() -> 42);
      }
      """
    )

  def test_sem11_ternary_rvo_mixed_arena_owners_and_frozen_arena_alloc(self):
    self._expect_source_error(
      """
      proto Goblin { var hp: int = 10; }
      struct Holder { var arena: Arena; var g: Goblin? = none; }
      func bad(cond: bool): Holder {
        var h1 = Holder { arena = Arena() };
        var h2 = Holder { arena = Arena() };
        h2.g = Goblin { hp = 1 } in h1.arena;
        return cond ? move h1 : move h2;
      }
      """,
      "Arena 'h1'",
    )

    # Independent self-owned arenas on both ternary branches remain valid
    self._check_source(
      """
      proto Goblin { var hp: int = 10; }
      struct Holder { var arena: Arena; var g: Goblin? = none; }
      func ok(cond: bool): Holder {
        var h1 = Holder { arena = Arena() };
        var h2 = Holder { arena = Arena() };
        h1.g = Goblin { hp = 1 } in h1.arena;
        h2.g = Goblin { hp = 2 } in h2.arena;
        return cond ? move h1 : move h2;
      }
      """
    )

    self._expect_source_error(
      """
      proto Goblin { var hp: int = 10; }
      func bad() {
        var arenas: [Arena] = [Arena()];
        for a in arenas {
          let g = Goblin { hp = 1 } in arenas[0];
          let _ = g.hp;
        }
      }
      """,
      "frozen",
    )

  def test_match_arm_local_arena_escapes_across_expr_and_stmt_forms(self):
    """Arm-local arenas cannot escape `match` through expressions or control flow."""
    prelude = """
    proto Goblin { var hp: int = 10; }
    struct Squad { var lead: Goblin; }
    func pick_first(items: [Goblin]): Goblin { return items[0]; }
    """
    escape_arms = [
      # Direct struct-wrapped, cloned, ternary, coalesce, array, map, call
      """
      var local_pool = Arena();
      let local_goblin = Goblin { hp = 1 } in local_pool;
      yield clone local_goblin in local_pool;
      """,
      """
      var local_pool = Arena();
      let local_goblin = Goblin { hp = 1 } in local_pool;
      let flag = true;
      yield flag ? local_goblin : outer_goblin;
      """,
      """
      var local_pool = Arena();
      let maybe_goblin: Goblin? = Goblin { hp = 1 } in local_pool;
      yield maybe_goblin ?? outer_goblin;
      """,
      """
      var local_pool = Arena();
      let local_goblin = Goblin { hp = 1 } in local_pool;
      yield pick_first([local_goblin]);
      """,
      # Reassignment and container push inside match arm
      """
      var local_pool = Arena();
      var chosen = outer_goblin;
      chosen = Goblin { hp = 1 } in local_pool;
      yield chosen;
      """,
      """
      var local_pool = Arena();
      var roster: [Goblin] = [];
      roster.push(Goblin { hp = 1 } in local_pool);
      yield roster[0];
      """,
      # Control flow inside match arm: if-let, guard-let, while, for, nested match
      """
      var local_pool = Arena();
      let maybe_goblin: Goblin? = Goblin { hp = 1 } in local_pool;
      if let found ?= maybe_goblin {
        yield found;
      }
      yield outer_goblin;
      """,
      """
      var local_pool = Arena();
      let maybe_goblin: Goblin? = Goblin { hp = 1 } in local_pool;
      guard let found ?= maybe_goblin else { yield outer_goblin; }
      yield found;
      """,
      """
      var local_pool = Arena();
      let local_goblin = Goblin { hp = 1 } in local_pool;
      var step = 0;
      while step < 1 {
        step += 1;
        yield local_goblin;
      }
      yield outer_goblin;
      """,
      """
      var local_pool = Arena();
      let wave = [Goblin { hp = 1 } in local_pool];
      for unit in wave {
        yield unit;
      }
      yield outer_goblin;
      """,
      """
      var local_pool = Arena();
      let local_goblin = Goblin { hp = 1 } in local_pool;
      let inner = match 1 {
        1 -> { yield local_goblin; },
        ... -> { yield outer_goblin; },
      };
      yield inner;
      """,
    ]
    for idx, arm_body in enumerate(escape_arms):
      with self.subTest(case=idx):
        self._expect_source_error(
          f"""
          {prelude}
          func bad(tag: int) {{
            var outer_pool = Arena();
            let outer_goblin = Goblin {{ hp = 5 }} in outer_pool;
            let escaped = match tag {{
              1 -> {{ {arm_body} }},
              ... -> {{ yield outer_goblin; }},
            }};
            let _ = escaped.hp;
          }}
          """,
          "local_pool",
        )

    # Valid: arm yields a prototype allocated in the outer arena.
    self._check_source(
      f"""
      {prelude}
      func ok(tag: int) {{
        var outer_pool = Arena();
        let outer_goblin = Goblin {{ hp = 5 }} in outer_pool;
        let kept = match tag {{
          1 -> {{
            let cloned = clone outer_goblin in outer_pool;
            yield cloned;
          }},
          ... -> {{ yield outer_goblin; }},
        }};
        let _ = kept.hp;
      }}
      """
    )

  def test_param_arena_ref_taint_escapes_via_match_arms_rejected(self):
    """Param-tainted prototypes yielded from `match` cannot be boxed in `Ref`."""
    taint_arms = [
      """
      let alias = incoming;
      yield alias;
      """,
      """
      var slot = fallback;
      slot = incoming;
      yield slot;
      """,
      """
      let maybe_in: Goblin? = incoming;
      if let found ?= maybe_in {
        yield found;
      }
      yield fallback;
      """,
      """
      let maybe_in: Goblin? = incoming;
      guard let found ?= maybe_in else { yield fallback; }
      yield found;
      """,
      """
      var count = 0;
      while count < 1 {
        count += 1;
        yield incoming;
      }
      yield fallback;
      """,
      """
      for unit in [incoming] {
        yield unit;
      }
      yield fallback;
      """,
      """
      let nested = match 1 {
        1 -> { yield incoming; },
        ... -> { yield fallback; },
      };
      yield nested;
      """,
    ]
    for idx, arm_body in enumerate(taint_arms):
      with self.subTest(case=idx):
        self._expect_source_error(
          f"""
          proto Goblin {{ var hp: int = 10; }}
          func bad(tag: int, incoming: Goblin, fallback: Goblin) {{
            let picked = match tag {{
              1 -> {{ {arm_body} }},
              ... -> {{ yield fallback; }},
            }};
            let boxed = Ref(picked);
            let _ = boxed;
          }}
          """,
          "Ref",
        )

    # Valid: boxing a plain non-arena struct yielded from a match expression.
    self._check_source(
      """
      struct Plain { var hp: int; }
      func ok(tag: int, incoming: Plain, fallback: Plain) {
        let picked = match tag {
          1 -> { yield copy incoming; },
          ... -> { yield copy fallback; },
        };
        let boxed = Ref(picked);
        let _ = boxed.hp;
      }
      """
    )

  def test_lambda_param_arena_escape_across_control_flow(self):
    # Lambdas capturing an arena-backed param through nested blocks, if/else,
    # guard, for, local var, and nested lambda must be rejected when returned.
    escape_bodies = [
      """
      let opt: int? = 1;
      if let v ?= opt; v > 0 {
        return incoming.hp;
      } else {
        return 0;
      }
      """,
      """
      let opt: int? = 1;
      guard let v ?= opt; v > 0 else {
        return 0;
      }
      return incoming.hp + v;
      """,
      """
      var total = 0;
      let m: [String: int] = {"a": 1};
      for k, v in m {
        total += v + incoming.hp;
      }
      return total;
      """,
      """
      let inner = (x: int) -> int {
        let local_copy = x;
        return incoming.hp + local_copy;
      };
      return inner(1);
      """,
    ]
    for idx, body in enumerate(escape_bodies):
      with self.subTest(case=idx):
        self._expect_source_error(
          f"""
          proto Goblin {{ var hp: int = 10; }}
          func bad(incoming: Goblin) {{
            let boxed = Ref(() -> int {{
              {body}
            }});
            let _ = boxed;
          }}
          """,
          "Ref",
        )

    # Shadowing parameter name inside lambda control flow does not capture param
    self._check_source(
      """
      proto Goblin { var hp: int = 10; }
      func ok(incoming: Goblin) {
        let boxed = Ref(() -> int {
          let incoming = 42;
          let opt: int? = 1;
          if let x ?= opt {
            return incoming + x;
          } else {
            return incoming;
          }
        });
        let _ = move boxed;
      }
      """
    )

    # Also verify AST-walk fallback (checker=None) across all control-flow forms
    from sapphire.parser.ast import LambdaNode, VarDeclNode
    from sapphire.semantics.arena_checker import ArenaChecker
    from sapphire.semantics.type_checker import TypeChecker

    def _find_first_lambda(node):
      if isinstance(node, LambdaNode):
        return node
      if isinstance(node, list):
        for item in node:
          res = _find_first_lambda(item)
          if res is not None:
            return res
      elif hasattr(node, "__dataclass_fields__"):
        for fname in node.__dataclass_fields__:
          res = _find_first_lambda(getattr(node, fname))
          if res is not None:
            return res
      return None

    for idx, body in enumerate(escape_bodies):
      with self.subTest(fallback_case=idx):
        src = f"""
        proto Goblin {{ var hp: int = 10; }}
        func f(incoming: Goblin) {{
          let cb = () -> int {{
            {body}
          }};
          let _ = cb();
        }}
        """
        ast = self._parse(src)
        checker = TypeChecker()
        checker.check(ast)
        lam = _find_first_lambda(ast)
        self.assertIsNotNone(lam)
        assert lam is not None
        # Bind incoming in root scope as a param symbol so lookup finds it
        fn_decl = ast.declarations[1]
        param_sym = VariableSymbol(
          "incoming",
          checker.symbol_table.lookup_type("Goblin"),
          is_mutable=False,
          is_parameter=True,
        )
        checker.symbol_table.define("incoming", param_sym)
        self.assertTrue(
          ArenaChecker._lambda_may_carry_param_arena_ref(
            checker.symbol_table, lam, checker=None
          )
        )
        self.assertTrue(
          ArenaChecker._lambda_may_carry_param_arena_ref(
            checker.symbol_table,
            lam,
            checker=None,
            local_tainted={"incoming"},
          )
        )
        _ = fn_decl

    # Shadowed param returns False in AST-walk fallback
    shadow_src = """
    proto Goblin { var hp: int = 10; }
    func f(incoming: Goblin) {
      let cb = (incoming: int) -> int {
        let local_v = incoming;
        return local_v;
      };
      let _ = cb(1);
    }
    """
    ast_sh = self._parse(shadow_src)
    checker_sh = TypeChecker()
    checker_sh.check(ast_sh)
    lam_sh = _find_first_lambda(ast_sh)
    assert lam_sh is not None
    checker_sh.symbol_table.define(
      "incoming",
      VariableSymbol(
        "incoming",
        checker_sh.symbol_table.lookup_type("Goblin"),
        is_mutable=False,
        is_parameter=True,
      ),
    )
    self.assertFalse(
      ArenaChecker._lambda_may_carry_param_arena_ref(
        checker_sh.symbol_table, lam_sh, checker=None
      )
    )
    _ = VarDeclNode

  def test_phase4_self_contained_arena_move_immutable_targets_and_match(self):
    """Covers self-contained Arena-owning struct move, immutable Arenas, and match arms."""
    from sapphire.common.errors import SemanticError
    from sapphire.semantics.type_checker import TypeChecker

    # 1. Self-contained Arena-owning struct can be moved/returned safely
    ok_move = """
    proto Node { var v: int = 1; }
    struct World {
      var pool: Arena;
      var root: Node? = none;
    }
    func make_world(): World {
      var w = World { pool = Arena() };
      w.root = Node { v = 42 } in w.pool;
      return move w;
    }
    func main(): int {
      let w = make_world();
      if let r ?= w.root {
        return r.v;
      }
      return 0;
    }
    """
    TypeChecker(source_content=ok_move).check(self._parse(ok_move))

    # 2. Allocating into immutable (let / param / Optional / Ref) Arenas rejected
    bad_arenas = [
      """
      proto Node { var v: int = 1; }
      func main() {
        let a = Arena();
        let _ = Node {} in a;
      }
      """,
      """
      proto Node { var v: int = 1; }
      func f(a: Arena) {
        let _ = Node {} in a;
      }
      """,
      """
      proto Node { var v: int = 1; }
      func main() {
        var opt_a: Arena? = Arena();
        let _ = Node {} in opt_a;
      }
      """,
      """
      proto Node { var v: int = 1; }
      func main() {
        let r = Ref(Arena());
        let _ = Node {} in r;
      }
      """,
    ]
    for src in bad_arenas:
      with self.assertRaises(SemanticError, msg=src):
        TypeChecker(source_content=src).check(self._parse(src))

    # 3. Match-arm arena tracking detects escape from inner arena
    match_escape = """
    proto Node { var v: int = 1; }
    func pick(flag: bool): Node {
      var a = Arena();
      return match flag {
        true -> Node { v = 1 } in a,
        false -> Node { v = 2 } in a
      };
    }
    """
    with self.assertRaises(SemanticError) as ctx_m:
      TypeChecker(source_content=match_escape).check(self._parse(match_escape))
    self.assertIn("Arena", str(ctx_m.exception))


