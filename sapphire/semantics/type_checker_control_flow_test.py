"""Control flow, match, guard, and optional unwrapping semantic tests."""

import unittest

from sapphire.semantics.type_checker import SemanticError
from testing.test_utils import TypeCheckerTestBase


class TestTypeCheckerControlFlow(TypeCheckerTestBase, unittest.TestCase):
  """Control flow, match, guard, and optional unwrapping semantic tests."""

  def test_type_mismatch(self):
    """Enforces that assigning an incompatible type fails at compile time."""
    code = """
    func test() {
      let x: int = "hello";
    }
    """
    with self.assertRaises(SemanticError) as context:
      self._check(code)
    self.assertIn(
      "Cannot assign expression of type 'String' to variable 'x' of type 'int'",
      str(context.exception),
    )

  def test_optional_unwrapping_if_let(self):
    """Verifies that if let binds the unwrapped optional value in the scope."""
    code = """
    func test() {
      var opt_x: int? = none;
      if let active_x ?= opt_x {
        let y: int = active_x;
      }
    }
    """
    self._check(code)

  def test_if_let_non_optional(self):
    """Enforces that if let requires an optional expression target."""
    code = """
    func test() {
      let x: int = 10;
      if let active_x ?= x {
        let y = active_x;
      }
    }
    """
    with self.assertRaises(SemanticError) as context:
      self._check(code)
    self.assertIn(
      "Expression in optional unwrapping must resolve to an optional type",
      str(context.exception),
    )

  def test_init_statements_and_coalesce(self):
    """Verifies init-statements in if/while loops and coalesce operator type-checking."""
    # 1. if let with init-statement + condition
    code1 = """
    func test() {
      var opt_x: int? = none;
      if let x ?= opt_x; x > 10 {
        let y: int = x;
      }
    }
    """
    self._check(code1)

    # 2. while loop with condition
    code2 = """
    func test() {
      var count: int = 0;
      while count < 5 {
        count += 1;
      }
    }
    """
    self._check(code2)

  def test_direct_access_on_optional(self):
    """Enforces that optional receivers require optional chaining (?.) for property accesses."""
    code = """
    struct Person {
      var name: String;
    }
    func test() {
      var p: Person? = none;
      let name = p.name;
    }
    """
    with self.assertRaises(SemanticError) as context:
      self._check(code)
    self.assertIn("Must use optional chaining '?.'", str(context.exception))

  def test_optional_chaining_on_non_optional(self):
    """Enforces that optional chaining (?.) is only allowed on optional receivers."""
    code = """
    struct Person {
      var name: String;
    }
    impl Person {
      func __init__(n: String) {
        self.name = n;
      }
    }
    func test() {
      let p = Person(n = "Alice");
      let name = p?.name;
    }
    """
    with self.assertRaises(SemanticError) as context:
      self._check(code)
    self.assertIn(
      "Optional chaining '?.' requires an optional receiver",
      str(context.exception),
    )

  def test_while_condition_not_bool(self):
    """Enforces that while loop conditions must resolve to bool."""
    code = """
    func test() {
      while 10 {
        let x = 1;
      }
    }
    """
    with self.assertRaises(SemanticError) as context:
      self._check(code)
    self.assertIn(
      "While condition must resolve to 'bool'", str(context.exception)
    )

  def test_range_call_type_mismatch_error(self):
    """Enforces integer arguments for range()."""
    code = """
    func test() {
      let r = range("0", "10");
    }
    """
    with self.assertRaises(SemanticError) as context:
      self._check(code)
    self.assertIn(
      "Argument type mismatch at position 1. Expected 'int', got 'String'",
      str(context.exception),
    )

  def test_match_expression(self):
    """Tests semantic analysis and type checking of match expressions."""
    valid_code = """
    enum Status { Ok, NotFound, Error }

    func test_match(s: Status): String {
      let msg = match s {
        Status.Ok -> "Success",
        Status.NotFound -> {
          yield "Not Found";
        },
        ... -> "Generic Error"
      };
      return msg;
    }

    func test_side_effect(s: Status) {
      match s {
        Status.Ok -> {
          let x = 1;
        },
        ... -> {
          let y = 2;
        }
      };
    }
    """
    self._check(valid_code)

    non_exhaustive = """
    enum Status { Ok, NotFound, Error }
    func test_bad(s: Status) {
      let x = match s {
        Status.Ok -> 1
      };
    }
    """
    with self.assertRaises(SemanticError) as ctx:
      self._check(non_exhaustive)
    self.assertIn(
      "Match expression for enum 'Status' is not exhaustive", str(ctx.exception)
    )

    # Bool exhaustiveness
    self._check(
      "func b(v: bool): int { return match v { true -> 1, false -> 0 }; }"
    )
    with self.assertRaises(SemanticError) as ctx:
      self._check("func b(v: bool) { let x = match v { true -> 1 }; }")
    self.assertIn(
      "Match expression for bool is not exhaustive", str(ctx.exception)
    )

    # Optional exhaustiveness
    self._check(
      "func o(v: int?): int { return match v { none -> 0, ... -> 1 }; }"
    )
    with self.assertRaises(SemanticError) as ctx:
      self._check("func o(v: int?) { let x = match v { none -> 0 }; }")
    self.assertIn("Match expression for optional", str(ctx.exception))

    # Identifier pattern error (underscore or arbitrary identifier rejected)
    with self.assertRaises(SemanticError) as ctx:
      self._check('func i(v: int): String { return match v { _ -> "ok" }; }')
    self.assertIn("Undefined identifier '_'", str(ctx.exception))

    # Incompatible pattern type
    with self.assertRaises(SemanticError) as ctx:
      self._check(
        'func i(v: int) { let x = match v { "bad" -> 1, ... -> 0 }; }'
      )
    self.assertIn(
      "Pattern type 'String' is incompatible with subject type 'int'",
      str(ctx.exception),
    )

    # Incompatible yield types
    with self.assertRaises(SemanticError) as ctx:
      self._check(
        'func i(v: int) { let x = match v { 1 -> { yield 10; yield "str"; }, ... -> 0 }; }'
      )
    self.assertIn("Incompatible yield types in match case", str(ctx.exception))

    # Incompatible branch return types
    with self.assertRaises(SemanticError) as ctx:
      self._check(
        'func i(v: int) { let x = match v { 1 -> 10, ... -> "str" }; }'
      )
    self.assertIn(
      "Incompatible types in match branches", str(ctx.exception)
    )

    # Enum member access pattern
    self._check("""
    enum Status { Ok, NotFound }
    func test_enum_pat(s: Status): int {
      return match s {
        Status.Ok -> 1,
        Status.NotFound -> 2
      };
    }
    """)

    # Invalid enum member access pattern
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      enum Status { Ok, NotFound }
      enum Other { Bad }
      func test_enum_mismatch(s: Status) {
        let x = match s {
          Other.Bad -> 1,
          ... -> 0
        };
      }
      """)
    self.assertIn("not a valid variant of enum 'Status'", str(ctx.exception))

    # Undefined identifier in enum pattern
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      enum Status { Ok }
      func test_enum_undef(s: Status) {
        let x = match s {
          UnknownVariant -> 1,
          ... -> 0
        };
      }
      """)
    self.assertIn("Undefined identifier 'UnknownVariant'", str(ctx.exception))

    # Non-enum literal in enum pattern
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      enum Status { Ok }
      func test_enum_lit(s: Status) {
        let x = match s {
          123 -> 1,
          ... -> 0
        };
      }
      """)
    self.assertIn("not a valid variant of enum 'Status'", str(ctx.exception))

    # Non-bool literal in bool pattern
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      func test_bool_lit(b: bool) {
        let x = match b {
          123 -> 1,
          ... -> 0
        };
      }
      """)
    self.assertIn(
      "Bool match pattern must be 'true' or 'false'", str(ctx.exception)
    )

    # Optional pattern with value match and incompatible type
    self._check("""
    func test_opt_val(v: int?): int {
      return match v {
        10 -> 1,
        none -> 0,
        ... -> 2
      };
    }
    """)

    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      func test_opt_incompat(v: int?) {
        let x = match v {
          "string_pat" -> 1,
          ... -> 0
        };
      }
      """)
    self.assertIn(
      "is incompatible with optional inner type 'int'", str(ctx.exception)
    )

    # Struct member pattern type mismatch
    with self.assertRaises(SemanticError):
      self._check("""
      struct Item { var id: int; }
      func test_item(i: Item) {
        let x = match i {
          i.id -> 1,
          ... -> 0
        };
      }
      """)

    # Non-literal/non-member pattern type mismatch
    with self.assertRaises(SemanticError):
      self._check("""
      func test_bin_pat(n: int) {
        let a = 1;
        let b = 2;
        let x = match n {
          "invalid" -> 1,
          ... -> 0
        };
      }
      """)

    # Bare enum type name pattern is rejected (SEM-17); bare variant names work
    with self.assertRaises(SemanticError) as ctx_bare_enum:
      self._check("""
      enum Status { Active, Inactive }
      func test_enum_name(s: Status): int {
        return match s {
          Status -> 1,
          ... -> 0
        };
      }
      """)
    self.assertIn("is an enum type", str(ctx_bare_enum.exception))

    self._check("""
    enum Status { Active, Inactive }
    func test_enum_bare(s: Status): int {
      return match s {
        Active -> 1,
        Inactive -> 2
      };
    }
    """)

    # Optional type wrapping fallback in match return
    self._check("""
    func test_opt_fall(n: int): int? {
      return match n {
        1 -> 10,
        ... -> none
      };
    }
    """)

    # Arena return escaping error
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      proto Item {}
      func test_arena_escape(): Item {
        var a = Arena();
        return Item {} in a;
      }
      """)
    self.assertIn(
      "Cannot return a reference to an object allocated in local arena",
      str(ctx.exception),
    )

  def test_break_and_continue_type_checking(self):
    """Verifies valid usage of break/continue in loops and error when used outside loops."""
    # Valid usage inside while and for loops
    self._check("""
    func test() {
      var i = 0;
      while i < 10 {
        i += 1;
        if i % 2 == 0 {
          continue;
        }
        if i > 5 {
          break;
        }
      }

      let arr = [1, 2, 3];
      for x in arr {
        if x == 2 {
          continue;
        }
        break;
      }
    }
    """)

    # Error: break outside loop
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      func test() {
        break;
      }
      """)
    self.assertIn("'break' statement outside of loop.", str(ctx.exception))

    # Error: continue outside loop
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      func test() {
        continue;
      }
      """)
    self.assertIn("'continue' statement outside of loop.", str(ctx.exception))

  def test_guard_statement_type_checking(self):
    """Verifies type checking, scope promotion, and control-flow termination enforcement for guard statements."""
    # 1. Valid guard statement with scope promotion
    self._check("""
    func test(opt: int?, flag: bool): int {
      guard let x ?= opt; flag && x > 0 else {
        return 0;
      }
      return x * 2; // 'x' is promoted to outer scope as non-optional int
    }
    """)

    # 2. Guard else block fails to terminate control flow
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      func test(opt: int?): int {
        guard let x ?= opt else {
          let dummy = 1;
        }
        return x;
      }
      """)
    self.assertIn(
      "Guard else block must terminate control flow (via return, break, or continue).",
      str(ctx.exception),
    )

    # 3. Guard unwrapping non-optional type
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      func test(num: int) {
        guard let x ?= num else {
          return;
        }
      }
      """)
    self.assertIn(
      "Cannot unwrap non-optional type 'int' in guard clause.",
      str(ctx.exception),
    )

    # 4. Guard condition must be bool
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      func test() {
        guard 123 else {
          return;
        }
      }
      """)
    self.assertIn(
      "Guard condition must be of type 'bool', got 'int'.", str(ctx.exception)
    )

    # 5. Guard with non-unwrap binding, multi-variable destructuring, and nested if termination in else
    self._check("""
    func test(opt: int?, flag: bool, arr: [int]): int {
      guard
        let x = 5;
        let a, b = arr;
        opt != none
      else {
        if flag {
          return 0;
        } else {
          return -1;
        }
      }
      return x + a + b;
    }
    """)

  def test_struct_field_default_expr_type_mismatch(self):
    """Verifies error reporting when struct field default expression type does not match explicit annotation."""
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      struct Point {
        var x: int = "invalid_string";
      }
      """)
    self.assertIn(
      "Default expression of type 'String' is not compatible with field 'x' of type 'int'.",
      str(ctx.exception),
    )

  def test_optional_chaining_method_call_returns_optional(self):
    """Verifies that invoking a method via optional chaining '?.' returns an optional type."""
    code_valid = """
    struct Player {
      var name: String;
    }
    impl Player {
      func get_name(): String {
        return self.name;
      }
    }
    func test() {
      let p: Player? = none;
      let name: String? = p?.get_name();
    }
    """
    ast = self._check(code_valid)
    self.assertEqual(len(ast.errors), 0)

    code_invalid = """
    struct Player {
      var name: String;
    }
    impl Player {
      func get_name(): String {
        return self.name;
      }
    }
    func test() {
      let p: Player? = none;
      let name: String = p?.get_name();
    }
    """
    with self.assertRaises(SemanticError) as ctx:
      self._check(code_invalid)
    self.assertIn(
      "Cannot assign expression of type 'String?' to variable 'name' of type 'String'.",
      str(ctx.exception),
    )

  def test_guard_var_allows_disjoint_mutating_method(self):
    """Verifies field-disjoint var func calls succeed during guard var unwrap."""
    self._check("""
    struct Enemy {
      var x: int = 0;
    }
    impl Enemy {
      var func step(nx: int) { self.x = nx; }
    }
    struct Controller {
      var active_enemy: Enemy? = none;
      var index: int = 0;
      var in_progress: bool = false;
    }
    impl Controller {
      var func clear_turn() {
        self.index = 0;
        self.in_progress = false;
      }
      var func set_enemy(e: Enemy?) {
        self.active_enemy = copy e;
        self.clear_turn();
      }
      var func advance_path() {
        guard var e ?= self.active_enemy else { return; }
        e.step(5);
        self.clear_turn();
      }
    }
    """)

    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      struct Enemy { var x: int = 0; }
      struct Controller {
        var active_enemy: Enemy? = none;
        var index: int = 0;
      }
      impl Controller {
        var func clear_turn() { self.index = 0; }
        var func set_enemy(e: Enemy?) {
          self.active_enemy = e;
          self.clear_turn();
        }
        var func advance_path() {
          guard var e ?= self.active_enemy else { return; }
          self.set_enemy(none);
          e.step(5);
        }
      }
      """)
    self.assertIn(
      "Cannot invoke mutating method 'set_enemy' on 'self' while it is frozen",
      str(ctx.exception),
    )

    # After the last use of `e`, non-lexical lifetime unfreezes `self`.
    self._check("""
    struct Enemy { var x: int = 0; }
    impl Enemy {
      var func step(nx: int) { self.x = nx; }
    }
    struct Controller {
      var active_enemy: Enemy? = none;
    }
    impl Controller {
      var func set_enemy(e: Enemy?) {
        self.active_enemy = copy e;
      }
      var func advance_path() {
        guard var e ?= self.active_enemy else { return; }
        e.step(5);
        self.set_enemy(none);
      }
    }
    """)

  def test_mutable_unwrap_requires_mutable_lvalue(self):
    """Verifies if var / guard var lvalue rules and container .get() borrows."""
    with self.assertRaises(SemanticError) as ctx1:
      self._check("""
      func get_opt(): int? { return 1; }
      func main() {
        if var v ?= get_opt() {
          v = 2;
        }
      }
      """)
    self.assertIn("requires a mutable variable", str(ctx1.exception))

    # Mutable map.get(k) and arr.get(i) are allowed, freeze the container while
    # live, and unfreeze via NLL after the unwrapped binding's last use.
    self._check("""
    func main() {
      var m: [String: int] = {"a": 1};
      guard var v ?= m.get("a") else { return; }
      v += 1;
      m.remove("b");

      var arr: [int] = [10, 20];
      if var elem ?= arr.get(0) {
        elem += 5;
      }
      arr.push(30);
    }
    """)

    with self.assertRaises(SemanticError) as ctx2:
      self._check("""
      func main() {
        var m: [String: int] = {"a": 1};
        if var v ?= m.get("a") {
          m.remove("a");
          let y = v;
        }
      }
      """)
    self.assertIn(
      "while it is frozen (active 'if var' unwrap)", str(ctx2.exception)
    )

    with self.assertRaises(SemanticError) as ctx3:
      self._check("""
      func main() {
        let immut_m: [String: int] = {"a": 1};
        if var v ?= immut_m.get("a") {
          v = 2;
        }
      }
      """)
    self.assertIn("requires a mutable source variable", str(ctx3.exception))

    with self.assertRaises(SemanticError) as ctx4:
      self._check("""
      func main() {
        let opt: int? = 1;
        if var v ?= opt {
          v = 2;
        }
      }
      """)
    self.assertIn("requires a mutable source variable", str(ctx4.exception))

  def test_optional_chain_flattens_nested_optional(self):
    code = """
    struct Inner { var name: String? = none; }
    func get_name(x: Inner?): String {
      return x?.name ?? "default";
    }
    """
    self._check(code)

  def test_if_var_post_last_use_and_field_disjoint_unfreezing(self):
    code_ok = """
    struct Session { var step: int = 0; }
    impl Session {
      var func advance() { self.step = self.step + 1; }
    }
    struct Runner {
      var session: Session? = none;
      var done: bool = false;
    }
    impl Runner {
      var func finish() {
        self.session = none;
        self.done = true;
      }
      var func update() {
        if var s ?= self.session {
          s.advance();
          self.finish();
        }
      }
    }
    """
    self._check(code_ok)

  def test_if_var_terminating_early_return_branch_unfreezing(self):
    code_ok = """
    struct Session { var choices: [int] = [1, 2]; }
    struct Dialogue { var session: Session? = none; var active: bool = true; }
    impl Dialogue {
      var func choose(idx: int): int {
        if var s ?= self.session {
          if idx < 0 || idx >= s.choices.size() {
            self.session = none;
            self.active = false;
            return -1;
          }
          return s.choices[idx];
        }
        return -1;
      }
    }
    """
    self._check(code_ok)

    code_non_terminating = """
    struct Session { var choices: [int] = [1, 2]; }
    struct Dialogue { var session: Session? = none; }
    impl Dialogue {
      var func choose(idx: int): int {
        if var s ?= self.session {
          if idx < 0 {
            self.session = none;
          }
          return s.choices[0];
        }
        return -1;
      }
    }
    """
    with self.assertRaises(SemanticError):
      self._check(code_non_terminating)

  def test_multi_pattern_match_arm_semantics(self):
    code_ok = """
    enum Dir { Up, Down, Left, Right }
    func axis(d: Dir): String {
      return match d {
        Dir.Up, Dir.Down -> "vertical",
        Dir.Left, Dir.Right -> "horizontal",
      };
    }
    """
    self._check(code_ok)

    code_non_exhaustive = """
    enum Dir { Up, Down, Left, Right }
    func axis(d: Dir): String {
      return match d {
        Dir.Up, Dir.Down -> "vertical",
        Dir.Left -> "horizontal",
      };
    }
    """
    with self.assertRaises(SemanticError):
      self._check(code_non_exhaustive)

  def test_destructor_explicit_void_and_optional_return_type(self):
    """Verifies __del__(): void succeeds and __del__(): int? raises SemanticError without AttributeError."""
    self._check("""
    struct Clean { var x: int; }
    impl Clean {
      func __del__(): void {}
    }
    """)
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      struct BadDel { var x: int; }
      impl BadDel {
        func __del__(): int? { return none; }
      }
      """)
    self.assertIn("Destructor '__del__' must return void.", str(ctx.exception))

  def test_phase4_control_flow_scoping_and_match_exhaustiveness(self):
    """Verifies Phase 4 if/guard else scoping, multi-name if-let, and match rules."""
    # 1. `if let` binding must NOT be visible in `else`
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      func f(opt: int?): int {
        if let v ?= opt {
          return v;
        } else {
          return v;
        }
      }
      """)
    self.assertIn("Undefined identifier 'v'", str(ctx.exception))

    # 2. `guard let` binding must NOT be visible in `else`
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      func f(opt: int?): int {
        guard let v ?= opt else {
          return v;
        }
        return v;
      }
      """)
    self.assertIn("Undefined identifier 'v'", str(ctx.exception))

    # 3. Multi-name `if let a, b = pair(); ...` unpacks MultiReturnType
    self._check("""
    func pair(): int, String { return 1, "ok"; }
    func f(): int {
      if let a, b = pair(); a > 0 {
        let s: String = b;
        return a;
      }
      return 0;
    }
    """)
    with self.assertRaises(SemanticError):
      self._check("""
      func pair(): int, String { return 1, "ok"; }
      func f() {
        if let a, b, c = pair(); a > 0 {}
      }
      """)

    # 4. `match` on int? is NOT exhaustive without `...`
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      func f(opt: int?): int {
        return match opt {
          none -> 0,
          1 -> 1,
        };
      }
      """)
    self.assertIn("not exhaustive", str(ctx.exception))

    # 5. `match` on Enum? IS exhaustive with `none` + all variants
    self._check("""
    enum Dir { Up, Down }
    func f(opt: Dir?): int {
      return match opt {
        none -> 0,
        Dir.Up -> 1,
        Dir.Down -> 2,
      };
    }
    """)

    # 6. `match` on open type `int` requires `...`
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      func f(n: int): int {
        return match n {
          1 -> 10,
          2 -> 20,
        };
      }
      """)
    self.assertIn("not exhaustive", str(ctx.exception))

    # 7. Value-producing `match` block arm must yield on ALL paths
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      func f(n: int): int {
        return match n {
          1 -> {
            if false { yield 10; }
          },
          ... -> 20,
        };
      }
      """)
    self.assertIn("must explicitly yield a value", str(ctx.exception))

    # 8. `match` subject clears `expected_type` (e.g. matching array inside int return)
    self._check("""
    func f(): int {
      return match [1, 2].size() {
        2 -> 10,
        ... -> 0,
      };
    }
    """)

  def test_header_binding_type_annotations(self):
    """Verifies type annotations on single and multi-binding if/guard let."""
    # 1. Matching annotations on multi-binding `if let`
    self._check("""
    func get_pair(): int, String { return 1, "ok"; }
    func f(): int {
      if let a: int, b: String = get_pair(); a > 0 {
        let s: String = b;
        return a;
      }
      return 0;
    }
    """)

    # 2. Mismatched 2nd binding type on `if let` (PG-2 repro)
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      func get_pair(): int, int { return 1, 2; }
      func f() {
        if let a: int, b: String = get_pair(); a > 0 {
          print(b);
        }
      }
      """)
    self.assertIn(
      "Cannot assign expression of type 'int' to variable 'b' of type 'String'",
      str(ctx.exception),
    )

    # 3. Mixed annotated/unannotated multi-binding (valid)
    self._check("""
    func get_triple(): int, String, bool { return 1, "ok", true; }
    func f(): int {
      if let a, b: String, c = get_triple(); c {
        let s: String = b;
        return a;
      }
      return 0;
    }
    """)

    # 4. Mixed annotated/unannotated multi-binding with mismatched 3rd binding
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      func get_triple(): int, String, int { return 1, "ok", 3; }
      func f() {
        if let a, b: String, c: bool = get_triple(); a > 0 {
          let flag: bool = c;
        }
      }
      """)
    self.assertIn(
      "Cannot assign expression of type 'int' to variable 'c' of type 'bool'",
      str(ctx.exception),
    )

    # 5. Matching and mismatched multi-binding on `guard let`
    self._check("""
    func get_pair(): int, String { return 1, "ok"; }
    func f(): String {
      guard let a: int, b: String = get_pair(); a > 0 else {
        return "";
      }
      return b;
    }
    """)
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      func get_pair(): int, int { return 1, 2; }
      func f() {
        guard let a: int, b: String = get_pair(); a > 0 else {
          return;
        }
        print(b);
      }
      """)
    self.assertIn(
      "Cannot assign expression of type 'int' to variable 'b' of type 'String'",
      str(ctx.exception),
    )

    # 6. Optional unwrapping (`?=`) single and multi-binding annotations
    self._check("""
    func f(opt: int?, opt_arr: [int]?): int {
      if let x: int ?= opt {
        return x;
      }
      guard let a: int, b: int ?= opt_arr else {
        return 0;
      }
      return a + b;
    }
    """)
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      func f(opt: int?) {
        if let x: String ?= opt {
          print(x);
        }
      }
      """)
    self.assertIn(
      "Cannot assign expression of type 'int' to variable 'x' of type 'String'",
      str(ctx.exception),
    )
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      func f(opt_arr: [int]?) {
        guard let a: int, b: String ?= opt_arr else {
          return;
        }
        print(b);
      }
      """)
    self.assertIn(
      "Cannot assign expression of type 'int' to variable 'b' of type 'String'",
      str(ctx.exception),
    )

    # 7. Expected-type propagation on single annotated non-unwrap binding
    self._check("""
    func f(): int {
      if let opt: int? = none; opt == none {
        if let xs: [int] = []; xs.size() == 0 {
          return 1;
        }
      }
      return 0;
    }
    """)

  def test_sem17_match_enum_exhaustiveness_runtime_field_and_bare_enum(self):
    """SEM-17: runtime struct fields do not cover enum variants; bare enum type rejected."""
    # 1. Runtime `h.Red` field access must NOT count as covering `Color.Red`
    with self.assertRaises(SemanticError) as ctx_field:
      self._check("""
      enum Color { Red, Green }
      struct Holder { var Red: Color; }
      func f(c: Color, h: Holder): int {
        return match c {
          h.Red -> 1,
          Color.Green -> 2,
        };
      }
      """)
    self.assertIn("Missing case: 'Red'", str(ctx_field.exception))

    # 2. Same for Optional<Enum> (`Color?`)
    with self.assertRaises(SemanticError) as ctx_opt_field:
      self._check("""
      enum Color { Red, Green }
      struct Holder { var Red: Color; }
      func f(c: Color?, h: Holder): int {
        return match c {
          h.Red -> 1,
          Color.Green -> 2,
          none -> 3,
        };
      }
      """)
    self.assertIn("not exhaustive", str(ctx_opt_field.exception))

    # 3. Runtime `h.Red` WITH wildcard `...` is valid
    self._check("""
    enum Color { Red, Green }
    struct Holder { var Red: Color; }
    func f(c: Color, h: Holder): int {
      return match c {
        h.Red -> 1,
        ... -> 2,
      };
    }
    """)

    # 4. Bare enum type name in `Color?` match is rejected
    with self.assertRaises(SemanticError) as ctx_opt_bare:
      self._check("""
      enum Color { Red, Green }
      func f(c: Color?): int {
        return match c {
          Color -> 1,
          none -> 2,
          ... -> 3,
        };
      }
      """)
    self.assertIn("is an enum type", str(ctx_opt_bare.exception))

    # 5. Type alias `let C = Color; C.Red` IS static and exhaustive, while bare `C` is rejected
    self._check("""
    enum Color { Red, Green }
    func f(c: Color): int {
      let C = Color;
      return match c {
        C.Red -> 1,
        C.Green -> 2,
      };
    }
    """)
    with self.assertRaises(SemanticError) as ctx_alias_bare:
      self._check("""
      enum Color { Red, Green }
      func f(c: Color): int {
        let C = Color;
        return match c {
          C -> 1,
          ... -> 2,
        };
      }
      """)
    self.assertIn("is an enum type", str(ctx_alias_bare.exception))

  def test_sem6_for_var_mutability_and_lvalue_checks(self):
    """SEM-6: `for var` enforces mutability, lvalue, SharedRef, constant-field, and immutable map key."""
    # 1. Immutable `let` array rejected
    with self.assertRaises(SemanticError) as ctx_let_arr:
      self._check("""
      struct Box { var v: int; }
      func main() {
        let arr: [Box] = [Box { v = 1 }];
        for var item in arr { item.v = 999; }
      }
      """)
    self.assertIn("is immutable", str(ctx_let_arr.exception))

    # 2. Constant `let` field rejected
    with self.assertRaises(SemanticError) as ctx_let_field:
      self._check("""
      struct Box { var v: int; }
      struct Wrap { let arr: [Box]; }
      func main() {
        var w = Wrap { arr = [Box { v = 1 }] };
        for var item in w.arr { item.v = 999; }
      }
      """)
    self.assertIn("constant field 'arr'", str(ctx_let_field.exception))

    # 3. SharedRef rejected
    with self.assertRaises(SemanticError) as ctx_sr:
      self._check("""
      struct Box { var v: int; }
      struct Wrap { var arr: [Box]; }
      func main() {
        let sr = SharedRef(Wrap { arr = [Box { v = 1 }] });
        for var item in sr.arr { item.v = 999; }
      }
      """)
    self.assertIn("SharedRef", str(ctx_sr.exception))

    # 4. Rvalue array literal / call result rejected
    with self.assertRaises(SemanticError) as ctx_rval:
      self._check("""
      struct Box { var v: int; }
      func main() {
        for var item in [Box { v = 1 }] { item.v = 999; }
      }
      """)
    self.assertIn("requires a mutable collection variable", str(ctx_rval.exception))

    # 5. `static let` collection rejected
    with self.assertRaises(SemanticError) as ctx_static:
      self._check("""
      struct Box { var v: int; }
      struct Holder {
        static let ITEMS: [Box] = [Box { v = 1 }];
      }
      func main() {
        for var item in Holder.ITEMS { item.v = 999; }
      }
      """)
    self.assertIn("constant field 'ITEMS'", str(ctx_static.exception))

    # 6. Immutable `let` map rejected
    with self.assertRaises(SemanticError) as ctx_let_map:
      self._check("""
      func main() {
        let mp: [String: int] = {"a": 1};
        for var k, v in mp { v += 1; }
      }
      """)
    self.assertIn("is immutable", str(ctx_let_map.exception))

    # 7. Map key remains immutable in `for var k, v in mp` while value is mutable
    self._check("""
    func main() {
      var mp: [String: int] = {"a": 1};
      for var k, v in mp {
        v += 1;
      }
    }
    """)
    with self.assertRaises(SemanticError) as ctx_key_mut:
      self._check("""
      func main() {
        var mp: [String: int] = {"a": 1};
        for var k, v in mp {
          k = "b";
        }
      }
      """)
    self.assertIn("constant variable 'k'", str(ctx_key_mut.exception))

    # 8. Prototype `__proto__` field rejected in `for var`
    with self.assertRaises(SemanticError) as ctx_proto:
      self._check("""
      proto Mob { var items: [int] = [1, 2]; }
      func main() {
        var a = Arena();
        let base = Mob {} in a;
        var child = clone base in a;
        if let p ?= child.__proto__ {
          for var x in p.items { x += 1; }
        }
      }
      """)
    self.assertIn("is immutable", str(ctx_proto.exception))

    # 9. Imported module `let` collection rejected in `for var`
    import os
    import tempfile

    from antlr4 import CommonTokenStream, InputStream

    from sapphire.parser.ast_builder import ASTBuilder
    from sapphire.parser.gen.SapphireLexer import SapphireLexer
    from sapphire.parser.gen.SapphireParser import SapphireParser
    from sapphire.semantics.type_checker import TypeChecker

    with tempfile.TemporaryDirectory() as tmpdir:
      mod_path = os.path.join(tmpdir, "const_mod.sp")
      main_path = os.path.join(tmpdir, "main.sp")
      with open(mod_path, "w") as f:
        f.write("export { CONST_ARR }\nlet CONST_ARR: [int] = [1, 2, 3];\n")
      main_src = (
        "import const_mod;\n"
        "func main() {\n"
        "  for var x in const_mod.CONST_ARR { x += 1; }\n"
        "}\n"
      )
      with open(main_path, "w") as f:
        f.write(main_src)
      tree = SapphireParser(
        CommonTokenStream(SapphireLexer(InputStream(main_src)))
      ).program()
      ast = ASTBuilder().visit(tree)
      checker = TypeChecker(source_file_path=main_path, source_content=main_src)
      with self.assertRaises(SemanticError) as ctx_imp:
        checker.check(ast)
      self.assertIn("is immutable", str(ctx_imp.exception))

  def test_sem8_if_var_guard_var_proto_and_static_let_rejected(self):
    """SEM-8: `if var`/`guard var` reject read-only `__proto__` and `static let`."""
    with self.assertRaises(SemanticError) as ctx_if_proto:
      self._check("""
      proto Mob { var hp: int = 10; }
      func main() {
        var a = Arena();
        let base = Mob {} in a;
        var child = clone base in a;
        if var p ?= child.__proto__ {
          p.hp = 1;
        }
      }
      """)
    self.assertIn("__proto__", str(ctx_if_proto.exception))

    with self.assertRaises(SemanticError) as ctx_guard_proto:
      self._check("""
      proto Mob { var hp: int = 10; }
      func main() {
        var a = Arena();
        let base = Mob {} in a;
        var child = clone base in a;
        guard var p ?= child.__proto__ else { return; }
        p.hp = 1;
      }
      """)
    self.assertIn("__proto__", str(ctx_guard_proto.exception))

    with self.assertRaises(SemanticError) as ctx_static_opt:
      self._check("""
      struct Holder {
        static let OPT: int? = 5;
      }
      func main() {
        if var v ?= Holder.OPT {
          v = 10;
        }
      }
      """)
    self.assertIn("constant field 'OPT'", str(ctx_static_opt.exception))

  def test_sem2_void_param_rejected_on_funcs_methods_traits(self):
    """SEM-2: `void` parameters are rejected on functions, methods, and traits while void returns remain valid."""
    self._check("""
    trait Runner { func run(): void; }
    struct S {}
    impl Runner for S { func run(): void {} }
    func noop(): void {}
    func main() { noop(); }
    """)

    bad_programs = [
      "func take_void(x: void) {}",
      "func take_gen_void<T>(x: void, y: T) {}",
      "struct S {}\nimpl S { func m(x: void) {} }",
      "struct Box<T> { var v: T; }\nimpl Box<T> { func m(x: void) {} }",
      "trait Bad { func m(x: void); }",
      "trait BadGen<T> { func m(x: void, y: T); }",
    ]
    for src in bad_programs:
      with self.assertRaises(SemanticError) as ctx:
        self._check(src)
      self.assertIn(
        "Cannot use 'void' as the type of parameter", str(ctx.exception)
      )

  def test_sem15_generic_trait_default_body_type_checked(self):
    """SEM-15: generic trait default method bodies are type-checked with generic params in scope."""
    with self.assertRaises(SemanticError) as ctx:
      self._check("""
      trait Bad<T, U> {
        func transmute(x: T): U {
          return x;
        }
      }
      """)
    self.assertIn("Cannot return value of type 'T'", str(ctx.exception))

    self._check("""
    trait Good<T> {
      func id(x: T): T {
        return x;
      }
      func wrap(x: T): T {
        return self.id(x);
      }
    }
    """)

  def test_sem24_base_initializer_aliasing_mutability_escape_and_missing_init(
    self,
  ):
    """SEM-24: base initializers enforce aliasing/mutability/escape checks and reject missing parent __init__."""
    # 1. Passing immutable param to parent `var` param rejected
    with self.assertRaises(SemanticError) as ctx_immut:
      self._check("""
      struct Parent { var x: int; }
      impl Parent { func __init__(var v: int) { v += 1; self.x = v; } }
      struct Child: Parent { var y: int; }
      impl Child { func __init__(v: int): Parent(v) { self.y = 0; } }
      """)
    self.assertIn("constant variable 'v'", str(ctx_immut.exception))

    # 2. Aliasing conflict in base initializer rejected
    with self.assertRaises(SemanticError) as ctx_alias:
      self._check("""
      struct Box { var n: int; }
      struct Parent { var x: int; }
      impl Parent { func __init__(var a: Box, b: Box) { a.n += b.n; self.x = a.n; } }
      struct Child: Parent { var y: int; }
      impl Child { func __init__(var b: Box): Parent(b, b) { self.y = 0; } }
      """)
    self.assertIn("Aliasing conflict", str(ctx_alias.exception))

    # 3. `: Parent()` with 0 args when `Parent` defines NO `__init__` rejected
    with self.assertRaises(SemanticError) as ctx_no_init:
      self._check("""
      struct Parent { var x: int; }
      struct Child: Parent { var y: int; }
      impl Child { func __init__(): Parent() { self.y = 1; } }
      """)
    self.assertIn(
      "Parent struct 'Parent' does not define an '__init__' constructor",
      str(ctx_no_init.exception),
    )

    # 4. Stack-borrow escape into parent `var` sink in base initializer rejected
    with self.assertRaises(SemanticError) as ctx_escape:
      self._check("""
      struct Box { var v: int; }
      struct Parent { var x: int; }
      impl Parent {
        func __init__(var out: [() -> int], cb: () -> int) {
          out.push(cb);
          self.x = 0;
        }
      }
      struct Child: Parent { var y: int; }
      impl Child {
        func __init__(var out: [() -> int], b: Box): Parent(out, () -> b.v) {
          self.y = 0;
        }
      }
      """)
    self.assertIn("cannot escape", str(ctx_escape.exception))

    # 5. Valid mutable forwarding to parent `__init__` succeeds
    self._check("""
    struct Box { var n: int; }
    struct Parent { var x: int; }
    impl Parent { func __init__(var a: Box) { a.n += 1; self.x = a.n; } }
    struct Child: Parent { var y: int; }
    impl Child { func __init__(var b: Box): Parent(b) { self.y = 1; } }
    """)

  def test_lua12_export_var_params_rejected_and_var_self_allowed(self):
    """LUA-12: `@export` rejects explicit `var` params while allowing `var func` mutable self."""
    # 1. `@export` top-level function with `var` param rejected
    with self.assertRaises(SemanticError) as ctx_fn:
      self._check("""
      @export("love.update")
      func update(var dt: float) { dt += 1.0; }
      """)
    self.assertIn(
      "Cannot declare parameter 'dt' as 'var' in '@export' function 'update'",
      str(ctx_fn.exception),
    )

    # 2. Bare `@export` generic function with `var` param rejected
    with self.assertRaises(SemanticError) as ctx_gen:
      self._check("""
      @export
      func cb<T>(var x: T) {}
      """)
    self.assertIn(
      "Cannot declare parameter 'x' as 'var' in '@export' function 'cb'",
      str(ctx_gen.exception),
    )

    # 3. `@export` trait method with explicit `var` param rejected
    with self.assertRaises(SemanticError) as ctx_trait:
      self._check("""
      trait Host {
        @export("set")
        func set(var x: int);
      }
      """)
    self.assertIn(
      "Cannot declare parameter 'x' as 'var' in '@export' trait method 'set'",
      str(ctx_trait.exception),
    )

    # 4. `@export` impl method with explicit `var` param rejected
    with self.assertRaises(SemanticError) as ctx_impl:
      self._check("""
      struct S {}
      impl S {
        @export("set")
        func set(var x: int) { x += 1; }
      }
      """)
    self.assertIn(
      "Cannot declare parameter 'x' as 'var' in '@export' method 'set'",
      str(ctx_impl.exception),
    )

    # 5. Positive: `@export` with `var func` mutable `self` receiver and non-`var` params allowed
    self._check("""
    @export("love.update")
    func update(dt: float) {}

    trait Host {
      @export("mutate")
      var func mutate(x: int);
    }
    struct S { var v: int; }
    impl Host for S {
      @export("mutate")
      var func mutate(x: int) {
        self.v += x;
      }
    }
    """)

    # 6. Positive: `@export` with non-reassigned mutable struct/array/map `var` param allowed
    self._check("""
    struct WindowCfg { var title: String = ""; var width: int = 0; }
    struct LoveCfg { var window: WindowCfg = WindowCfg {}; var console: bool = false; }

    @export("love.conf")
    func conf(var t: LoveCfg) {
      t.window.title = "FS2";
      t.window.width = 480;
      t.console = true;
    }

    @export("fill_items")
    func fill_items(var items: [int], var meta: [String: int]) {
      items.push(1);
      meta["a"] = 2;
    }
    """)

    # 7. Negative: `@export` with `var` struct param that directly reassigns parameter is rejected
    with self.assertRaises(SemanticError) as ctx_rebind:
      self._check("""
      struct Cfg { var x: int = 0; }
      @export("reset_cfg")
      func reset_cfg(var t: Cfg) {
        t = Cfg { x = 1 };
      }
      """)
    self.assertIn(
      "Cannot reassign 'var' parameter 't' in '@export' function 'reset_cfg'",
      str(ctx_rebind.exception),
    )

    # 8. Negative: `@export` with optional `var` struct param is rejected
    with self.assertRaises(SemanticError) as ctx_opt:
      self._check("""
      struct Cfg { var x: int = 0; }
      @export("maybe_cfg")
      func maybe_cfg(var t: Cfg?) {}
      """)
    self.assertIn(
      "Cannot declare parameter 't' as 'var' in '@export' function 'maybe_cfg'",
      str(ctx_opt.exception),
    )


class TestControlFlowDiagnostics(TypeCheckerTestBase, unittest.TestCase):
  """Exercises rarely hit control-flow visitor diagnostics and branches."""

  def _fails(self, code: str, message: str) -> None:
    """Asserts that checking `code` raises an error containing `message`."""
    with self.assertRaises(SemanticError) as context:
      self._check(code)
    self.assertIn(message, str(context.exception))

  def test_unpack_single_value_into_many(self):
    """Unpacking a single optional value into two names is rejected."""
    self._fails(
      """
      func f(): int {
        let a: int? = 1;
        if let x, y ?= a { return 1; }
        return 0;
      }
      """,
      "Cannot unpack single value of type 'int' into 2 variable(s).",
    )

  def test_optional_enum_match_not_exhaustive(self):
    """An optional enum match missing the other variants is rejected."""
    self._fails(
      """
      enum Color { Red, Green }
      func f(c: Color?): int {
        return match c { Color.Red -> 1, none -> 2 };
      }
      """,
      "is not exhaustive",
    )

  def test_optional_bool_match(self):
    """Optional bool matches require true, false, and none arms."""
    self._check(
      """
      func f(c: bool?): int {
        return match c { true -> 1, false -> 3, none -> 2 };
      }
      """
    )
    for arms in ("true -> 1, none -> 2", "d -> 1, none -> 2"):
      self._fails(
        f"""
        func f(c: bool?, d: bool): int {{
          return match c {{ {arms} }};
        }}
        """,
        "Match expression for optional 'bool?' is not exhaustive.",
      )

  def test_optional_match_pattern_type_mismatch(self):
    """A literal of the wrong type against an optional is rejected."""
    self._fails(
      """
      func f(c: int?): int {
        return match c { "a" -> 1, none -> 2 };
      }
      """,
      "Pattern type 'String' is incompatible with optional inner type",
    )

  def test_enum_type_as_pattern(self):
    """Using the enum type itself as a pattern is rejected."""
    self._fails(
      """
      enum Color { Red, Green }
      func f(c: Color): int {
        return match c { Color -> 1, ... -> 2 };
      }
      """,
      "is an enum type, not a valid variant",
    )

  def test_mutable_unwrap_through_shared_ref(self):
    """`if var` cannot unwrap an optional behind a SharedRef."""
    self._fails(
      """
      struct A { var v: int; }
      func f(a: SharedRef<A?>) { if var x ?= a { } }
      """,
      "Mutable optional unwrap",
    )

  def test_phase4_assert_false_divergence_and_qualified_optional_enum_match(self):
    """Covers assert(false) divergence in guard/if and qualified/optional enum match."""
    # assert(false) diverges in guard else and if-else branches
    self._check("""
    func unwrap_or_abort(v: int?): int {
      guard let x ?= v else {
        assert(false, "unreachable");
      }
      return x;
    }
    func branch_abort(flag: bool): int {
      if flag {
        return 1;
      } else {
        assert(false);
      }
    }
    """)
    # Qualified enum & optional enum exhaustive matching
    self._check("""
    enum Color { Red, Green }
    func score(c: Color?): int {
      return match c {
        Color.Red -> 1,
        Color.Green -> 2,
        none -> 0
      };
    }
    """)


if __name__ == "__main__":
  unittest.main()
