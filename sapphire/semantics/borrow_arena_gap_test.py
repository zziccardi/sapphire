"""Gap-filling tests for borrow_checker.py and arena_checker.py.

Each test compiles a small Sapphire program and asserts the exact semantic
diagnostic (or a clean check) produced by the borrow and arena checkers.
"""

import unittest
from typing import Any

from sapphire.parser.ast import (
  CallNode,
  IdentifierNode,
  IndexExprNode,
  LiteralNode,
  MemberAccessNode,
)
from sapphire.semantics.arena_checker import ArenaChecker
from sapphire.semantics.symbol_table import (
  ArenaType,
  ModuleSymbol,
  OptionalType,
  RefType,
  StructField,
  StructType,
  SymbolTable,
  VariableSymbol,
)
from sapphire.semantics.type_checker import SemanticError
from testing.test_utils import TypeCheckerTestBase


class TestBorrowArenaGaps(TypeCheckerTestBase, unittest.TestCase):
  """Exercises rarely-hit borrow/arena checker paths via real source."""

  def _expect_error(self, code: str, message: str) -> None:
    """Asserts that checking `code` fails with `message` in the error."""
    with self.assertRaises(SemanticError) as context:
      self._check(code)
    self.assertIn(message, str(context.exception))

  def test_match_arm_block_statement_walkers_track_closure_escape(self):
    """Closure borrows flow through every statement kind in a match arm."""
    prelude = "struct Box { var v: int; }\n"
    arm_bodies = [
      # Assignment to a tracked local.
      "var g = () -> 0; g = () -> b.v; yield g;",
      # If/else statement.
      "let f = () -> b.v; if flag { yield f; } else { yield () -> 0; }",
      # Guard binding.
      "let o: (() -> int)? = () -> b.v;"
      " guard let f ?= o else { return () -> 0; } yield f;",
      # Collection element + for loop.
      "var fs: [() -> int] = []; fs.push(() -> b.v);"
      " for f in fs { yield f; } yield () -> 0;",
      # If-let binding.
      "let o: (() -> int)? = () -> b.v;"
      " if let f ?= o { yield f; } yield () -> 0;",
      # Nested match expression.
      "yield match flag { true -> () -> b.v, false -> () -> 0 };",
    ]
    for body in arm_bodies:
      code = (
        prelude
        + "func esc(flag: bool): () -> int {\n"
        + "  let b = Box { v = 42 };\n"
        + "  return match flag {\n"
        + f"    true -> {{ {body} }},\n"
        + "    false -> () -> 0,\n"
        + "  };\n"
        + "}\n"
      )
      with self.subTest(body=body):
        self._expect_error(code, "capturing local variable 'b'")

  def test_boxing_escape_and_arena_lifetime_errors(self):
    """Rejects arena/stack-borrow escapes through boxes, sinks, and returns."""
    cases = [
      (
        """
        proto Node { var v: int = 0; }
        func f() {
          var a = Arena();
          let n = Node { v = 1 } in a;
          let r = Ref(n);
        }
        """,
        "Cannot box arena-dependent value from 'a' inside 'Ref'",
      ),
      (
        """
        proto Node { var v: int = 0; }
        func f() {
          var a = Arena();
          let n = Node { v = 1 } in a;
          let r = SharedRef(n);
        }
        """,
        "Cannot box arena-dependent value from 'a' inside 'SharedRef'",
      ),
      (
        """
        struct Box { var v: int; }
        func f() {
          var x = Box { v = 1 };
          let g = () -> x.v;
          let r = Ref(g);
        }
        """,
        "capturing local stack borrow 'x' inside 'Ref'",
      ),
      (
        """
        func f() {
          var x = 1;
          let g = () -> x;
          let r = SharedRef(g);
        }
        """,
        "capturing local stack borrow 'x' inside 'SharedRef'",
      ),
      (
        """
        proto Node { var v: int = 0; }
        struct Holder { var n: Node; }
        func f() {
          var a = Arena();
          let n = Node { v = 1 } in a;
          let h = Holder { n = n };
          let r = Ref(h);
        }
        """,
        "Cannot box arena-dependent value from 'a' inside 'Ref'",
      ),
      (
        """
        proto Node { var v: int = 0; }
        func f() {
          var outer: [Node] = [];
          if true {
            var a = Arena();
            outer.push(Node { v = 1 } in a);
          }
        }
        """,
        "cannot hold a reference to an object allocated in nested arena 'a'",
      ),
      (
        """
        proto Node { var v: int = 0; }
        func f() {
          var outer = Arena();
          var inner = Arena();
          let n = Node { v = 1 } in inner;
          let m = clone n in outer;
        }
        """,
        "Cannot clone prototype from shorter-lived Arena 'inner'",
      ),
      (
        """
        proto Node { var v: int = 0; var next: Node?; }
        func f() {
          var a = Arena();
          var n = Node { v = 1 } in a;
          if true {
            var b = Arena();
            let m = Node { v = 2 } in b;
            n.next = m;
          }
        }
        """,
        "cannot hold a reference to an object allocated in nested arena 'b'",
      ),
      (
        """
        proto Node { var v: int = 0; }
        func make(var a: Arena): Node { return Node { v = 1 } in a; }
        func f(): Node {
          var a = Arena();
          return make(a);
        }
        """,
        "Cannot return a reference to an object allocated in local arena 'a'",
      ),
      (
        """
        proto Node { var v: int = 0; }
        func f(): Node {
          var a = Arena();
          let n = Node { v = 1 } in a;
          return n;
        }
        """,
        "Cannot return a reference to an object allocated in local arena 'a'",
      ),
      (
        """
        proto Node { var v: int = 0; }
        func f(): [Node] {
          var a = Arena();
          let n = Node { v = 1 } in a;
          return [n];
        }
        """,
        "Cannot return a reference to an object allocated in local arena 'a'",
      ),
      (
        """
        proto Node { var v: int = 0; }
        func f(): Node? {
          var a = Arena();
          let n = Node { v = 1 } in a;
          return match true { true -> n, false -> n };
        }
        """,
        "Cannot return a reference to an object allocated in local arena 'a'",
      ),
      (
        """
        proto Node { var v: int = 0; }
        func f(var out: [Node]) {
          var a = Arena();
          out.push(Node { v = 1 } in a);
        }
        """,
        "cannot hold a reference to an object allocated in nested arena 'a'",
      ),
    ]
    for code, message in cases:
      with self.subTest(message=message, code=code.strip().splitlines()[1]):
        self._expect_error(code, message)

  def test_valid_arena_stores_are_accepted(self):
    """Accepts map keys stored in outer maps and param-backed pushes."""
    cases = [
      """
        proto Node { var v: int = 0; }
        func f() {
          var outer: [Node: int] = {};
          if true {
            var a = Arena();
            let n = Node { v = 1 } in a;
            outer[n] = 1;
          }
        }
      """,
      """
        proto Node { var v: int = 0; }
        func f(var out: [Node], n: Node) {
          out.push(n);
        }
      """,
      """
        proto Node { var v: int = 0; }
        func f(var out: [Node], var a: Arena) {
          out.push(Node { v = 1 } in a);
        }
      """,
    ]
    for code in cases:
      with self.subTest(code=code.strip().splitlines()[1]):
        self._check(code)

  def test_mutating_method_and_prototype_alias_conflicts(self):
    """Rejects non-lvalue mutators and proto/clone aliasing in one call."""
    cases = [
      (
        """
        struct Counter { var n: int; }
        impl Counter { var func bump() { self.n += 1; } }
        func mk(): Counter { return Counter { n = 1 }; }
        func f() {
          mk().bump();
        }
        """,
        "on non-lvalue temporary expression",
      ),
      (
        """
        proto Base { var v: int = 0; }
        func both(var a: Base, b: Base) {}
        func f() {
          var a = Arena();
          var p = Base { v = 1 } in a;
          var c = clone p in a;
          both(a = p, b = c);
        }
        """,
        "prototype 'p' is mutably borrowed while its cloned descendant 'c'",
      ),
      (
        """
        proto Base { var v: int = 0; }
        func both(a: Base, var b: Base) {}
        func f() {
          var a = Arena();
          var p = Base { v = 1 } in a;
          var c = clone p in a;
          both(a = c, b = p);
        }
        """,
        "prototype 'p' is mutably borrowed while its cloned descendant 'c'",
      ),
      (
        """
        proto Base { var v: int = 0; }
        func both(var a: Base, b: Base) {}
        func f(flag: bool) {
          var a = Arena();
          var p = Base { v = 1 } in a;
          let c = flag ? clone p in a : clone p in a;
          both(a = p, b = c);
        }
        """,
        "prototype 'p' is mutably borrowed while its cloned descendant 'c'",
      ),
      (
        """
        func two(var a: [[int]], b: [int]) {}
        func f() {
          var xs: [[int]] = [[1], [2]];
          two(a = xs, b = xs[1]);
        }
        """,
        "Aliasing conflict: variable 'xs' (or a sub-field)",
      ),
    ]
    for code, message in cases:
      with self.subTest(message=message, code=code.strip().splitlines()[1]):
        self._expect_error(code, message)
    valid = [
      """
      struct Counter { var n: int; }
      impl Counter { var func bump() { self.n += 1; } }
      struct W { var c: Counter?; }
      func f(var w: W) {
        w.c?.bump();
      }
      """,
      """
      proto Node { var v: int = 0; var kids: [Node] = []; }
      func f() {
        var a = Arena();
        var p = Node { v = 1 } in a;
        var c = clone p in a;
        var holder: [Node] = [clone c in a];
        var g = [c, p];
        var m: [int: Node] = { 1: c };
        var o = true ? c : p;
      }
      """,
      """
      func use(var f: () -> void) {}
      func f() {
        var n = 0;
        var fs: [() -> void] = [];
        fs.push(() -> { n += 1; });
        let t = (true ? () -> n : () -> n);
      }
      """,
    ]
    for code in valid:
      with self.subTest(code=code.strip().splitlines()[1]):
        self._check(code)

  def test_arena_moves_clone_blocks_and_nested_allocations(self):
    """Rejects stale/moved/shorter-lived arena references across clones and calls."""
    cases = [
      (
        """
        proto Node { var v: int = 0; }
        func f() {
          var a = Arena();
          let n = Node { v = 1 } in a;
          var b = Arena();
          b = move a;
          let m = clone n in b;
        }
        """,
        "Cannot use 'n' because its Arena 'a' has been moved.",
      ),
      (
        """
        proto Node { var v: int = 0; }
        struct Plain { var count: int; var n: Node; }
        func f() {
          var a = Arena();
          var p = Plain { count = 1, n = Node { v = 1 } in a };
          if true {
            var b = Arena();
            p = Plain { count = 2, n = Node { v = 2 } in b };
          }
        }
        """,
        "cannot hold a reference to an object allocated in nested arena 'b'",
      ),
      (
        """
        proto Node { var v: int = 0; var kids: [Node] = []; }
        func f() {
          var a = Arena();
          let n = Node { v = 1 } in a;
          if true {
            var b = Arena();
            let m = clone n {
              var x = Node { v = 3 } in b;
              self.kids.push(x);
              if true { self.kids.push(x); }
              for k in self.kids { self.kids.push(x); }
            } in a;
          }
        }
        """,
        "Cannot store reference from shorter-lived Arena 'b' inside object tied to Arena 'a'",
      ),
      (
        """
        proto Node { var v: int = 0; }
        func mk(var a: Arena): Node { return Node { v = 1 } in a; }
        func f() {
          var a = Arena();
          var outer: [Node] = [];
          if true {
            var b = Arena();
            outer.push(mk(b));
          }
        }
        """,
        "nested arena 'b'",
      ),
      (
        """
        proto Node { var v: int = 0; }
        func f() {
          var a = Arena();
          let h = (() -> Node { return Node { v = 1 } in a; })();
          var b = Arena();
          var outer: [Node] = [];
          if true {
            var c = Arena();
            outer.push((() -> Node { return Node { v = 1 } in c; })());
          }
        }
        """,
        "nested arena 'c'",
      ),
      (
        """
        proto Node { var v: int = 0; }
        struct Wrap { var n: Node; }
        func f() {
          var outer: [Wrap] = [];
          if true {
            var c = Arena();
            let w = Wrap { n = Node { v = 1 } in c };
            outer.push(w);
          }
        }
        """,
        "nested arena 'c'",
      ),
      (
        """
        proto Node { var v: int = 0; }
        func f() {
          var a = Arena();
          var x = Node { v = 1 } in a;
          var b = move a;
          var y = x;
          a = Arena();
          y = x;
        }
        """,
        "Cannot use 'x' because its Arena 'a' has been moved.",
      ),
    ]
    for code, message in cases:
      with self.subTest(message=message, code=code.strip().splitlines()[1]):
        self._expect_error(code, message)
    valid = [
      """
      proto Node { var v: int = 0; var other: Node?; }
      func f() {
        var a = Arena();
        var b = Arena();
        let n = Node { v = 1 } in a;
        b = Arena();
        let m = clone n in b;
      }
      """,
      """
      proto Node { var v: int = 0; var other: Node?; }
      func f() {
        var a = Arena();
        let n = Node { v = 1 } in a;
        let m = clone n { self.other = n; } in a;
      }
      """,
    ]
    for code in valid:
      with self.subTest(code=code.strip().splitlines()[1]):
        self._check(code)


class _FakeChecker:
  """Minimal checker double for `validate_arena_mutability` unit tests."""

  def __init__(
    self,
    node_types: dict[Any, Any] | None = None,
    shared_ref: bool = False,
    frozen: Any = None,
    with_error: bool = False,
  ) -> None:
    self.node_types = node_types or {}
    self._shared_ref = shared_ref
    self._frozen = frozen
    self.errors: list[str] = []
    if with_error:
      self.error = self._record_error

  def has_shared_ref_base(self, _node: Any) -> bool:
    return self._shared_ref

  def get_frozen_lvalue(self, _root: str, _path: list[str]) -> Any:
    return self._frozen

  def _record_error(self, msg: str, **_kwargs: Any) -> None:
    self.errors.append(msg)

  def format_frozen_lvalue_hint(self, _frozen: Any) -> str:
    return "hint"

  def build_frozen_lvalue_related(self, _frozen: Any) -> list[Any]:
    return []


class _Frozen:
  """Frozen-lvalue record exposing only the `reason` the checker reads."""

  reason = "borrowed"


class TestArenaMutabilityDirect(unittest.TestCase):
  """Direct tests of `ArenaChecker.validate_arena_mutability` branches."""

  def _validate(self, table, expr, checker=None) -> list[str]:
    errors: list[str] = []
    ArenaChecker.validate_arena_mutability(table, expr, errors.append, checker)
    return errors

  def _table_with_holder(self, holder_type, mutable=True, moved=False):
    table = SymbolTable()
    sym = VariableSymbol("h", holder_type, is_mutable=mutable)
    sym.is_moved = moved
    table.define("h", sym)
    return table

  def test_shared_ref_base_rejected(self):
    """Allocating through a deeply immutable SharedRef is rejected."""
    table = SymbolTable()
    errors = self._validate(
      table, IdentifierNode("a"), _FakeChecker(shared_ref=True)
    )
    self.assertEqual(
      errors,
      ["Cannot allocate into Arena through deeply immutable 'SharedRef'."],
    )

  def test_identifier_arena_frozen_reports_through_checker(self):
    """A frozen Arena identifier reports E_FROZEN_LVALUE via checker.error."""
    table = SymbolTable()
    table.define("a", VariableSymbol("a", ArenaType(), is_mutable=True))
    checker = _FakeChecker(frozen=_Frozen(), with_error=True)
    self.assertEqual(self._validate(table, IdentifierNode("a"), checker), [])
    self.assertEqual(
      checker.errors,
      ["Cannot allocate into Arena 'a' while it is frozen (borrowed)."],
    )

  def test_identifier_arena_frozen_falls_back_to_callback(self):
    """Without checker.error, the frozen message goes to the callback."""
    table = SymbolTable()
    table.define("a", VariableSymbol("a", ArenaType(), is_mutable=True))
    checker = _FakeChecker(frozen=_Frozen())
    self.assertEqual(
      self._validate(table, IdentifierNode("a"), checker),
      ["Cannot allocate into Arena 'a' while it is frozen (borrowed)."],
    )

  def test_unfrozen_identifier_and_unresolvable_path_are_ok(self):
    """Unfrozen Arenas and expressions without an lvalue path add no error."""
    table = SymbolTable()
    table.define("a", VariableSymbol("a", ArenaType(), is_mutable=True))
    checker = _FakeChecker()
    self.assertEqual(self._validate(table, IdentifierNode("a"), checker), [])
    # A call receiver has no lvalue path (and no root identifier).
    call = CallNode(IdentifierNode("make"), [])
    expr = MemberAccessNode(call, "arena", False)
    errors = self._validate(table, expr, checker)
    self.assertIn("not a temporary expression", errors[0])

  def test_moved_owner_rejected(self):
    """Allocating into a field of a moved owner is rejected."""
    holder = StructType("Holder")
    table = self._table_with_holder(holder, moved=True)
    expr = MemberAccessNode(IdentifierNode("h"), "arena", False)
    self.assertEqual(
      self._validate(table, expr),
      ["Cannot allocate into moved Arena owner 'h'."],
    )

  def test_module_export_immutable_arena_rejected(self):
    """An immutable module-level Arena export cannot be allocated into."""
    table = SymbolTable()
    exports = {"pool": VariableSymbol("pool", ArenaType(), is_mutable=False)}
    table.define("mod", ModuleSymbol("mod", "mod", exports))
    expr = MemberAccessNode(IdentifierNode("mod"), "pool", False)
    errors = self._validate(table, expr, _FakeChecker())
    self.assertEqual(
      errors,
      [
        "Cannot allocate into immutable Arena 'pool' from module 'mod'; "
        "declare it with 'var'."
      ],
    )

  def test_mutable_module_export_passes_through(self):
    """A mutable module Arena export is allowed (no module error)."""
    table = SymbolTable()
    exports = {"pool": VariableSymbol("pool", ArenaType(), is_mutable=True)}
    table.define("mod", ModuleSymbol("mod", "mod", exports))
    expr = MemberAccessNode(IdentifierNode("mod"), "pool", False)
    self.assertEqual(self._validate(table, expr, _FakeChecker()), [])

  def test_optional_and_ref_wrapped_receivers_and_static_field(self):
    """Optional/Ref receivers unwrap to the struct; static lets are immutable."""
    holder = StructType("Holder")
    holder.fields["arena"] = StructField("arena", ArenaType(), True)
    holder.static_fields["shared"] = StructField(
      "shared", ArenaType(), False, is_static=True
    )
    table = self._table_with_holder(holder)
    for wrapped in (OptionalType(holder), RefType(holder)):
      recv = IdentifierNode("h")
      ok = MemberAccessNode(recv, "arena", False)
      checker = _FakeChecker({recv: wrapped})
      with self.subTest(wrapped=type(wrapped).__name__):
        self.assertEqual(self._validate(table, ok, checker), [])
        bad = MemberAccessNode(recv, "shared", False)
        self.assertEqual(
          self._validate(table, bad, checker),
          [
            "Cannot allocate into immutable Arena field 'shared'; "
            "declare it with 'var'."
          ],
        )

  def test_index_chain_walks_to_root(self):
    """Index expressions walk to the array root; frozen roots report."""
    arrays = VariableSymbol("pools", ArenaType(), is_mutable=True)
    table = SymbolTable()
    table.define("pools", arrays)
    expr = IndexExprNode(IdentifierNode("pools"), LiteralNode(0, "int"))
    self.assertEqual(self._validate(table, expr, _FakeChecker()), [])
    frozen = _FakeChecker(frozen=_Frozen())
    errors = self._validate(table, expr, frozen)
    self.assertIn("while it is frozen", errors[0])

  def test_non_lvalue_expression_rejected(self):
    """Literals are rejected as temporary expressions."""
    errors = self._validate(SymbolTable(), LiteralNode(1, "int"))
    self.assertIn("not a temporary expression", errors[0])
