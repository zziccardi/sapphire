"""Human-readable explanations for stable Sapphire ErrorCode and WarningCode
values.
"""

from __future__ import annotations

from dataclasses import dataclass

from sapphire.common.error_codes import ErrorCode, WarningCode


@dataclass(frozen=True, slots=True)
class ErrorExplanation:
  """Human-readable explanation for a stable Sapphire ErrorCode."""

  code: str
  title: str
  why: str
  how_to_fix: str
  example: str | None = None
  doc_ref: str | None = None


ERROR_EXPLANATIONS: dict[ErrorCode, ErrorExplanation] = {
  ErrorCode.E_SYNTAX: ErrorExplanation(
    code="E_SYNTAX",
    title="Syntax error while parsing Sapphire source",
    why=(
      "The parser encountered tokens that do not match Sapphire's grammar "
      "(for example, a missing ';', using 'fn'/'def'/'class' instead of "
      "'func'/'struct', or writing '=>' instead of '->')."
    ),
    how_to_fix=(
      "Check the highlighted line and the line directly above it for a "
      "missing semicolon ';', mismatched brace, or keyword typo."
    ),
  ),
  ErrorCode.E_IMMUTABLE_ASSIGN: ErrorExplanation(
    code="E_IMMUTABLE_ASSIGN",
    title="Attempted mutation of an immutable binding, field, or receiver",
    why=(
      "Sapphire defaults variables ('let'), parameters, fields, and methods "
      "('func') to read-only so accidental mutations cannot happen silently "
      "and readers can see at a glance what may change."
    ),
    how_to_fix=(
      "Declare mutable bindings and fields with 'var', mutable parameters "
      "with 'var x: T', and mutating methods with 'var func name(...)'."
    ),
    example=(
      "var count = 0;\n"
      "count += 1;\n"
      "impl Counter {\n"
      "  var func inc() { self.n += 1; }\n"
      "}"
    ),
    doc_ref="docs/ownership.md#mutability-and-var-everywhere",
  ),
  ErrorCode.E_USE_AFTER_MOVE: ErrorExplanation(
    code="E_USE_AFTER_MOVE",
    title="Variable used after ownership was moved out",
    why=(
      "Once a value's ownership moves into another variable, collection, or "
      "function, the old binding no longer owns it. Allowing reads or writes "
      "after a move would create dangling pointers or run destructors twice."
    ),
    how_to_fix=(
      "Use the new owner instead, pass a read-only reference instead of "
      "moving, or explicitly duplicate the value with 'copy x' (when "
      "copyable) before moving."
    ),
    example=(
      "let b = move a; // ownership transferred to 'b'\n"
      "// use 'b' here instead of 'a'"
    ),
    doc_ref="docs/ownership.md#deterministic-cleanup-and-explicit-move",
  ),
  ErrorCode.E_OWNERSHIP_TRANSFER: ErrorExplanation(
    code="E_OWNERSHIP_TRANSFER",
    title=(
      "Explicit ownership transfer ('move', 'copy', or '.share()') required"
    ),
    why=(
      "Sapphire keeps expensive copies and ownership hand-offs visible at "
      "the call site. Move-only types (RAII structs, Ref<T>, Arena, and "
      "Coroutine<T>), SharedRef handles, and borrowed parameters cannot be "
      "copied silently."
    ),
    how_to_fix=(
      "Write 'move x' to hand off ownership of a local variable (owned "
      "non-RAII locals move implicitly into sinks), 'copy x' to make an "
      "independent duplicate of a borrowed parameter or field, 'if var v ?= "
      "map.get(k)' to mutate a container entry in place, or 's.share()' to "
      "increment a SharedRef's reference count."
    ),
    example=(
      "let h2 = move handle;     // move-only resource\n"
      "let s2 = shared.share();  // SharedRef<T>\n"
      "items.push(copy param);   // borrowed parameter into owning sink"
    ),
    doc_ref="docs/ownership.md#the-four-ownership-tiers",
  ),
  ErrorCode.E_FROZEN_LVALUE: ErrorExplanation(
    code="E_FROZEN_LVALUE",
    title=(
      "Attempted mutation of a value while a scoped borrow or loop is active"
    ),
    why=(
      "Under Sapphire's local borrow checker, a value cannot be modified "
      "while a local borrow ('let b = a;'), a 'for-in' loop, an active "
      "'if'/'guard' unwrap, or a live coroutine is still using it. This "
      "prevents iterator invalidation and surprise aliasing bugs without "
      "lifetime annotations."
    ),
    how_to_fix=(
      "Finish using the borrow before mutating the source, bind 'copy a' for "
      "an independent duplicate, or for loops use 'arr.filter(fn, in_place = "
      "true)' on dynamic arrays or stage changes in a separate collection."
    ),
    example=(
      "var a = Pos { x = 1 };\n"
      "let b = copy a; // independent snapshot; 'a' stays unfrozen\n"
      "a.x = 2;"
    ),
    doc_ref="docs/ownership.md#scoped-borrows-and-frozen-values",
  ),
  ErrorCode.E_BORROW_ALIAS: ErrorExplanation(
    code="E_BORROW_ALIAS",
    title="Simultaneous overlapping mutable borrow in a single call",
    why=(
      "Passing the same variable (or overlapping paths such as two dynamic "
      "indices of the same array) to a call where at least one parameter is "
      "mutable ('var') would let two names mutate the same memory at once."
    ),
    how_to_fix=(
      "Pass distinct variables, disjoint fields of the parent struct, or "
      "distinct constant indices ('arr[0], arr[1]'); use 'arr.swap(i, j)' "
      "or accept the index and mutable container as separate parameters "
      "('func f(idx: int, var items: [T])') instead of borrowing both a "
      "container and one of its elements simultaneously. Use 'copy x' only "
      "when a read-only snapshot suffices."
    ),
    example="players.swap(i, j); // safe built-in swap for dynamic indices",
    doc_ref="docs/ownership.md#call-site-exclusivity",
  ),
  ErrorCode.E_BORROW_ESCAPE: ErrorExplanation(
    code="E_BORROW_ESCAPE",
    title="Scoped borrow or local variable would outlive its declaring scope",
    why=(
      "Returned closures and stored coroutines can outlive the stack frame "
      "that created them. Capturing a mutable 'var' local or borrowing a "
      "non-primitive stack value (such as a struct, array, or map) would "
      "leave a dangling reference."
    ),
    how_to_fix=(
      "Capture immutable value types ('int', 'float', 'bool', 'String', "
      "enums, 'Range', 'WeakRef<T>'), wrap shared immutable state in "
      "'SharedRef<T>', or pass data via function parameters or a struct "
      "implementing a 'trait'."
    ),
    doc_ref="docs/ownership.md#closures-and-coroutines",
  ),
  ErrorCode.E_ARENA_ESCAPE: ErrorExplanation(
    code="E_ARENA_ESCAPE",
    title="Arena-backed value cannot escape or outlive its Arena",
    why=(
      "Prototype ('proto') values allocated in an 'Arena' are freed in bulk "
      "when that Arena's scope ends. Returning them, storing them in an "
      "outer scope or 'Ref<T>', or declaring an Arena after an RAII variable "
      "that holds references into it would dangle when the Arena tears down."
    ),
    how_to_fix=(
      "Pass 'var arena: Arena' from an outer scope that outlives the target, "
      "declare the Arena before variables referencing it, mark traits "
      "implemented by 'proto' types with '@arena_safe', or use plain structs "
      "when values must escape."
    ),
    doc_ref="docs/ownership.md#lexical-arenas-and-prototypes",
  ),
  ErrorCode.E_NO_STRUCT_UPCAST: ErrorExplanation(
    code="E_NO_STRUCT_UPCAST",
    title="Struct up-casting ('Child as Parent') is disallowed",
    why=(
      "Struct inheritance in Sapphire is syntactic composition + forwarding "
      "with zero vtables. Up-casting a child struct by value would slice off "
      "its extra fields and break value semantics."
    ),
    how_to_fix=(
      "Define a 'trait' for shared polymorphic behavior and accept the trait "
      "in function parameters instead of up-casting structs."
    ),
  ),
  ErrorCode.E_ENCAPSULATED_FIELD_MUTATION: ErrorExplanation(
    code="E_ENCAPSULATED_FIELD_MUTATION",
    title="Direct mutation of an encapsulated struct field is disallowed",
    why=(
      "When a struct defines an '__init__' constructor, Sapphire enforces "
      "invariant encapsulation: code outside its defining module cannot "
      "mutate its fields directly because doing so could violate invariants "
      "established by '__init__'."
    ),
    how_to_fix=(
      "Expose a 'var func' method inside 'impl StructName { ... }' that "
      "validates and updates the field."
    ),
  ),
  ErrorCode.E_TYPE_MISMATCH: ErrorExplanation(
    code="E_TYPE_MISMATCH",
    title="Expression type does not match the expected type",
    why=(
      "Sapphire is statically typed and does not perform implicit lossy "
      "conversions between unrelated types (such as 'int' and 'String', or "
      "'int?' and 'int')."
    ),
    how_to_fix=(
      "Convert explicitly (e.g. 'String.from(n)', 'x as float'), unwrap "
      "optionals with 'guard let', 'if let', or '??', or update the type "
      "annotation."
    ),
  ),
  ErrorCode.E_UNDEFINED_SYMBOL: ErrorExplanation(
    code="E_UNDEFINED_SYMBOL",
    title="Identifier or type name is not defined in scope",
    why=(
      "The referenced variable, function, module, or type was not declared "
      "in an enclosing scope or imported."
    ),
    how_to_fix=(
      "Check spelling, add the missing 'import', or note that Sapphire uses "
      "'none' (not 'null', 'nil', or 'None') for empty optionals."
    ),
  ),
  ErrorCode.E_DUPLICATE_SYMBOL: ErrorExplanation(
    code="E_DUPLICATE_SYMBOL",
    title="Symbol redeclared or shadowed in an active scope",
    why=(
      "Redeclaring a variable, parameter, field, method, or type in the same "
      "scope—or shadowing an existing declaration in an enclosing scope—makes "
      "references ambiguous and masks accidental bugs."
    ),
    how_to_fix=(
      "Rename one of the conflicting declarations or remove the duplicate."
    ),
  ),
  ErrorCode.E_ARITY_MISMATCH: ErrorExplanation(
    code="E_ARITY_MISMATCH",
    title="Wrong number or kind of arguments passed to a call",
    why=(
      "The call supplied too few, too many, or unknown keyword arguments "
      "relative to the callee's parameter list."
    ),
    how_to_fix=(
      "Match the function's declared parameter count, order, and keyword "
      "names (supplying all parameters without defaults)."
    ),
  ),
  ErrorCode.E_EXHAUSTIVENESS: ErrorExplanation(
    code="E_EXHAUSTIVENESS",
    title="Match expression does not cover all possible cases",
    why=(
      "Every 'match' expression must produce a value on all inputs so runtime "
      "unmatched-case crashes cannot occur."
    ),
    how_to_fix=(
      "Add arms for the missing enum variants or add a wildcard fallback arm "
      "'... -> ...'."
    ),
  ),
  ErrorCode.E_INVALID_RETURN: ErrorExplanation(
    code="E_INVALID_RETURN",
    title="Return statement does not match the enclosing function signature",
    why=(
      "A non-void function must return a value of its declared return type "
      "along every control-flow path, and a void function cannot return a "
      "value."
    ),
    how_to_fix=(
      "Return the expected type on all branches or update the function's "
      "return type annotation."
    ),
  ),
  ErrorCode.E_INVALID_CONTROL_FLOW: ErrorExplanation(
    code="E_INVALID_CONTROL_FLOW",
    title="Control-flow statement used in an invalid context",
    why=(
      "'break' and 'continue' require an enclosing loop, and a 'guard' else "
      "block must always exit the enclosing scope ('return', 'break', or "
      "'continue')."
    ),
    how_to_fix=(
      "Ensure 'break'/'continue' sit inside a loop and every 'guard ... else' "
      "block terminates with 'return', 'break', or 'continue'."
    ),
  ),
  ErrorCode.E_INVALID_OPERATION: ErrorExplanation(
    code="E_INVALID_OPERATION",
    title="Operator cannot be applied to the given operand types",
    why=(
      "Operators such as '+', '-', '*', '/', '&&', and comparisons are only "
      "defined for compatible operand types."
    ),
    how_to_fix=(
      "Check operand types (or check the instantiation Note if inside a "
      "generic function/struct) and convert or implement the needed logic."
    ),
  ),
  ErrorCode.E_INVALID_CAST: ErrorExplanation(
    code="E_INVALID_CAST",
    title="Unsupported 'as' type cast",
    why=(
      "Sapphire only permits safe, well-defined casts (such as numeric "
      "conversions or enum-to-underlying-type casts)."
    ),
    how_to_fix=(
      "Use an explicit conversion method (such as 'String.from(x)', "
      "'s.to_int()', 's.to_float()', or 's.to_bool()') instead of 'as'."
    ),
  ),
  ErrorCode.E_INVALID_OPTIONAL: ErrorExplanation(
    code="E_INVALID_OPTIONAL",
    title="Invalid optional operation or unwrapping",
    why=(
      "Optional operators ('??', '?.', 'if let x ?= ...', 'guard let x ?= "
      "...') require an optional 'T?' operand."
    ),
    how_to_fix=(
      "Remove redundant optional unwrapping on non-optional values, or wrap "
      "the value in an optional type 'T?'."
    ),
  ),
  ErrorCode.E_INVALID_MEMBER: ErrorExplanation(
    code="E_INVALID_MEMBER",
    title="Field or method does not exist on the receiver type",
    why=(
      "The accessed member name was not found on the struct, proto, trait, "
      "enum, module, or built-in type."
    ),
    how_to_fix=(
      "Verify the member name, receiver type, and whether the method is "
      "defined in an 'impl' block or exported by the module."
    ),
  ),
  ErrorCode.E_INVALID_CALL: ErrorExplanation(
    code="E_INVALID_CALL",
    title="Expression is not callable",
    why=(
      "Call syntax 'f(...)' was applied to a value whose type is not a "
      "function, closure, method, or struct constructor."
    ),
    how_to_fix=(
      "Verify you are calling a function or method rather than a plain field "
      "or variable."
    ),
  ),
  ErrorCode.E_INVALID_GENERIC: ErrorExplanation(
    code="E_INVALID_GENERIC",
    title="Invalid generic type parameter or instantiation",
    why=(
      "Generic structs, traits, and functions require matching type-argument "
      "counts, inferrable parameters, and finite instantiation depth."
    ),
    how_to_fix=(
      "Supply explicit type arguments (e.g. 'Box<int>', 'make_none<int>()') "
      "and ensure generic recursion terminates."
    ),
  ),
  ErrorCode.E_INVALID_TRAIT_IMPL: ErrorExplanation(
    code="E_INVALID_TRAIT_IMPL",
    title="Trait declaration or 'impl Trait for Type' block is invalid",
    why=(
      "Every type implementing a trait must provide all required methods with "
      "exact parameter, mutability ('var func'), static, and return-type "
      "signatures."
    ),
    how_to_fix=(
      "Implement all missing trait methods and align their signatures with "
      "the trait definition."
    ),
  ),
  ErrorCode.E_INVALID_STRUCT: ErrorExplanation(
    code="E_INVALID_STRUCT",
    title="Invalid struct declaration, initializer, or inheritance",
    why=(
      "Struct declarations must have acyclic inheritance, valid field types, "
      "valid special methods ('__init__', '__del__', '__copy__'), and "
      "complete initializers for fields without defaults."
    ),
    how_to_fix=(
      "Check required fields in struct literals, remove inheritance cycles, "
      "and verify special method signatures."
    ),
  ),
  ErrorCode.E_INVALID_PROTO: ErrorExplanation(
    code="E_INVALID_PROTO",
    title="Invalid 'proto' declaration, allocation, or 'clone' expression",
    why=(
      "'in <arena>' allocation and 'clone' expressions only apply to 'proto' "
      "types, 'proto' types cannot define '__init__' constructors, and "
      "'struct' / 'proto' inheritance hierarchies cannot be mixed."
    ),
    how_to_fix=(
      "Instantiate 'proto' types with 'Proto { ... } in <arena>', 'clone', "
      "or a 'static func' factory accepting 'var arena: Arena'. Allocate plain "
      "'struct' values on the stack (or wrap in 'Ref<T>' / 'SharedRef<T>'), "
      "and keep inheritance within the same kind ('struct' -> 'struct', "
      "'proto' -> 'proto')."
    ),
    doc_ref="docs/ownership.md#lexical-arenas-and-prototypes",
  ),
  ErrorCode.E_INVALID_MODULE: ErrorExplanation(
    code="E_INVALID_MODULE",
    title="Invalid module import, export, or module-scope statement",
    why=(
      "Sapphire forbids executable procedural statements at module scope and "
      "requires imports to resolve to existing modules with exported symbols."
    ),
    how_to_fix=(
      "Move executable code into 'func main()', check import paths, and list "
      "public symbols in an 'export { ... }' block."
    ),
  ),
  ErrorCode.E_INVALID_COROUTINE: ErrorExplanation(
    code="E_INVALID_COROUTINE",
    title="Invalid coroutine declaration, 'yield', or '.step()' usage",
    why=(
      "'yield' can only appear inside a function returning 'Coroutine<T>', "
      "coroutines cannot take 'var' parameters, and RAII resources with "
      "'__del__' cannot remain live across a 'yield' point because a "
      "suspended coroutine might never be resumed."
    ),
    how_to_fix=(
      "Declare the function as ': Coroutine<T>', use a 'var func' method on "
      "a struct or yield values instead of 'var' parameters, and scope RAII "
      "values inside an inner '{ ... }' block so they clean up before yielding."
    ),
    doc_ref="docs/ownership.md#closures-and-coroutines",
  ),
  ErrorCode.E_INVALID_CONST: ErrorExplanation(
    code="E_INVALID_CONST",
    title=(
      "Non-constant expression used where a compile-time constant is required"
    ),
    why=(
      "Module-level variable initializers, fixed-size array lengths, enum "
      "values, and static 'let' fields require compile-time constant "
      "expressions."
    ),
    how_to_fix=(
      "Replace runtime expressions with literals or compile-time constant "
      "expressions."
    ),
  ),
  ErrorCode.E_INVALID_COLLECTION: ErrorExplanation(
    code="E_INVALID_COLLECTION",
    title="Invalid array, map, or indexing operation",
    why=(
      "Array indices must be 'int', map keys must match the map's key type "
      "('String', 'int', or 'enum'), and fixed-size arrays cannot use "
      "resizing methods like '.push()'."
    ),
    how_to_fix=(
      "Check index/key types and use a dynamic '[T]' array when resizing is "
      "needed."
    ),
  ),
  ErrorCode.E_SEMANTIC: ErrorExplanation(
    code="E_SEMANTIC",
    title="General semantic validation error",
    why=(
      "The compiler detected a semantic rule violation that does not belong "
      "to a more specific diagnostic category."
    ),
    how_to_fix=(
      "Read the diagnostic message, any attached 'Note:' locations, and any "
      "'Hint:' line for the exact requirement."
    ),
  ),
}


WARNING_EXPLANATIONS: dict[WarningCode, ErrorExplanation] = {
  WarningCode.W_UNUSED_IMPORT: ErrorExplanation(
    code="W_UNUSED_IMPORT",
    title="Imported module is never referenced",
    why=(
      "Unused imports add unnecessary compile-time module loading and clutter "
      "the module's dependency surface."
    ),
    how_to_fix="Remove the unused import statement.",
    example="import std.math;  // remove if 'math' is never referenced",
  ),
  WarningCode.W_UNUSED_VARIABLE: ErrorExplanation(
    code="W_UNUSED_VARIABLE",
    title="Declared variable or binding is never read",
    why=(
      "Unused local variables often indicate dead code, a typo in a variable "
      "name, or an overlooked return value."
    ),
    how_to_fix=(
      "Use the variable, remove it, or prefix its name with '_' (or bind to "
      "'_') to mark it intentionally unused."
    ),
    example="let _ = compute_side_effect();",
  ),
  WarningCode.W_DOUBLE_MAP_LOOKUP: ErrorExplanation(
    code="W_DOUBLE_MAP_LOOKUP",
    title="Map checked with '.contains(k)' and then looked up again",
    why=(
      "Calling 'map.contains(k)' followed by 'map[k]' or 'map.get(k)' hashes "
      "the key twice and separates the presence check from the value binding."
    ),
    how_to_fix=(
      "Bind the lookup once with 'if let v ?= map.get(k)' (read-only), "
      "'if var v ?= map.get(k)' (in-place mutation), or 'guard let/var'."
    ),
    example=(
      "if let score ?= scores.get(name) {\n"
      "  print(score);\n"
      "}"
    ),
  ),
  WarningCode.W_DISCARDED_OPTIONAL: ErrorExplanation(
    code="W_DISCARDED_OPTIONAL",
    title="Optional ('T?') result of expression statement is ignored",
    why=(
      "Ignoring a non-void optional return value can silently drop a failure "
      "or missing-value case."
    ),
    how_to_fix=(
      "Handle the optional with 'if let ?=' / 'guard let ?=' / '??', or "
      "explicitly discard it with 'let _ = expr;'."
    ),
    example="let _ = target?.take_damage(5);",
  ),
  WarningCode.W_COPY_WRITEBACK: ErrorExplanation(
    code="W_COPY_WRITEBACK",
    title="Container entry copied out, mutated, and written back",
    why=(
      "Coalescing 'map.get(k) ?? {}' or copying 'copy arr[i]' only to assign "
      "it back deep-copies the entry unnecessarily—turning repeated updates "
      "inside a loop into quadratic copying."
    ),
    how_to_fix=(
      "Mutate existing entries in place using 'if var row ?= map.get(k) { ... "
      "} else { map[k] = ...; }', a scoped mutable borrow ('var item = "
      "arr[i];'), or direct member mutation ('arr[i].update()')."
    ),
    example=(
      "if var row ?= grid.get(y) {\n"
      "  row[x] = true;\n"
      "} else {\n"
      "  grid[y] = { x: true };\n"
      "}"
    ),
    doc_ref="docs/ownership.md#scoped-borrows-and-frozen-values",
  ),
  WarningCode.W_MAP_KEYS_VALUES_ALLOC: ErrorExplanation(
    code="W_MAP_KEYS_VALUES_ALLOC",
    title="Temporary array allocated via '.keys()' or '.values()' in loop",
    why=(
      "Calling 'map.keys()' or 'map.values()' allocates a snapshot array "
      "before iterating. When the loop body does not structurally mutate the "
      "map, direct map iteration avoids the allocation."
    ),
    how_to_fix=(
      "Iterate directly with 'for k, _ in map' or 'for _, v in map'. Reserve "
      "'.keys()' / '.values()' for loops that insert or remove map keys."
    ),
    example="for key, _ in scores {\n  print(key);\n}",
  ),
  WarningCode.W_NONFATAL_TEST_PRECONDITION: ErrorExplanation(
    code="W_NONFATAL_TEST_PRECONDITION",
    title="Non-fatal 'expect_*' checks array length before indexing",
    why=(
      "Non-fatal 'expect_*' assertions record a failure and keep executing; "
      "a subsequent 'arr[i]' index will then panic out of bounds instead of "
      "reporting a clean test failure."
    ),
    how_to_fix=(
      "Use the fatal 'assert_*' counterpart (e.g. 'self.assert_eq(arr.size(), "
      "2)') for preconditions required before indexing."
    ),
    example="self.assert_eq(items.size(), 2);\nself.expect_eq(items[1], 42);",
    doc_ref="docs/testing.md",
  ),
  WarningCode.W_UNIDIOMATIC_TEST_ASSERT: ErrorExplanation(
    code="W_UNIDIOMATIC_TEST_ASSERT",
    title="Boolean assertion wraps a top-level '==' or '!=' comparison",
    why=(
      "Passing 'a == b' to 'expect_true' only reports that a boolean was "
      "false, hiding the actual and expected values."
    ),
    how_to_fix=(
      "Use 'expect_eq' / 'expect_ne' / 'expect_none' / 'expect_not_none' (or "
      "their 'assert_*' variants) for rich failure diffs."
    ),
    example="self.expect_eq(actual, expected);",
    doc_ref="docs/testing.md",
  ),
  WarningCode.W_UNCONDITIONAL_RECURSION: ErrorExplanation(
    code="W_UNCONDITIONAL_RECURSION",
    title="Function or method unconditionally calls itself",
    why=(
      "A function or method that calls itself on every control-flow path "
      "without a base case will recurse infinitely and overflow the stack at "
      "runtime. In child struct trait 'impl' blocks, calling 'self.method()' "
      "calls the child override recursively instead of the parent method."
    ),
    how_to_fix=(
      "Add a terminating base case before recursing, or qualify ancestor "
      "method dispatch with 'Parent.method(self, ...)'."
    ),
    example=(
      "impl CameraTarget for Player {\n"
      "  func get_height_offset(): float {\n"
      "    return Character.get_height_offset(self);\n"
      "  }\n"
      "}"
    ),
  ),
  WarningCode.W_DUPLICATE_EXPORT_ALIAS: ErrorExplanation(
    code="W_DUPLICATE_EXPORT_ALIAS",
    title="Multiple declarations share the same '@export' alias",
    why=(
      "When two functions or methods in the same scope share an "
      "'@export(\"name\")' alias, the later definition overwrites the earlier "
      "one on exported host tables (such as Lua modules or mock structs)."
    ),
    how_to_fix=(
      "Use distinct '@export' names or consolidate the behavior into a single "
      "exported function/method."
    ),
    example='@export("draw_sprite")\nstatic func draw_sprite(...) { ... }',
    doc_ref="docs/host_interop.md",
  ),
  WarningCode.W_UNNECESSARY_VAR: ErrorExplanation(
    code="W_UNNECESSARY_VAR",
    title="Mutable 'var' binding or parameter is never mutated",
    why=(
      "Declaring an unmutated binding with 'var' obscures intent, prevents "
      "callers from passing 'let' values to parameters, and can cause extra "
      "reference-cell boxing for scalar 'var' parameters in Python/Lua."
    ),
    how_to_fix=(
      "Change 'var' to 'let' for local bindings, or remove 'var' from the "
      "parameter declaration."
    ),
    example="let limit = 10;\nfunc format_score(score: int): String { ... }",
  ),
  WarningCode.W_PREFER_IN_PLACE: ErrorExplanation(
    code="W_PREFER_IN_PLACE",
    title="Allocating array transform assigned back to the same variable",
    why=(
      "Writing 'arr = arr.sort()' or 'arr = arr.filter(fn)' allocates a new "
      "array and discards the original when the array can be mutated directly."
    ),
    how_to_fix=(
      "Pass 'in_place = true' (e.g. 'arr.sort(in_place = true);') to mutate "
      "the dynamic array without allocating a copy."
    ),
    example="scores.sort(in_place = true);",
  ),
  WarningCode.W_STRING_CONCAT_IN_LOOP: ErrorExplanation(
    code="W_STRING_CONCAT_IN_LOOP",
    title="Repeated String concatenation inside a loop",
    why=(
      "Strings are immutable in Sapphire; concatenating with '+' or '+=' "
      "inside a loop copies the accumulated prefix on every iteration, "
      "resulting in O(N^2) allocation work across Python, Lua, and Native."
    ),
    how_to_fix=(
      "Push chunks into a 'var parts: [String] = [];' array inside the loop "
      "and combine them once afterward with 'parts.join(\"\")'."
    ),
    example=(
      "var parts: [String] = [];\n"
      "for item in items {\n"
      "  parts.push(item);\n"
      "}\n"
      'let result = parts.join(", ");'
    ),
  ),
  WarningCode.W_REDUNDANT_COPY: ErrorExplanation(
    code="W_REDUNDANT_COPY",
    title="Explicit 'copy' applied to an implicitly-copyable or fresh value",
    why=(
      "Primitives ('int', 'float', 'bool', 'none'), enums, immutable "
      "'String', 'Range', 'WeakRef<T>', 'proto' handles, and fixed arrays of "
      "copy types already copy implicitly by value, and wrapping 'opt ?? "
      "fallback' in 'copy (...)' unnecessarily copies a fresh fallback value "
      "when the optional is 'none'."
    ),
    how_to_fix=(
      "Remove the redundant 'copy' keyword, or apply 'copy' only to the left "
      "operand: '(copy opt) ?? fallback'."
    ),
    example="let count = other_count;  // no 'copy' needed for int",
    doc_ref="docs/ownership.md#the-four-ownership-tiers",
  ),
  WarningCode.W_REDUNDANT_MOVE: ErrorExplanation(
    code="W_REDUNDANT_MOVE",
    title="Explicit 'move' where value already copies or moves implicitly",
    why=(
      "Tier 1 implicitly-copyable values always copy bitwise, and owned "
      "Tier 2 locals move implicitly into assignments, returns, struct "
      "fields, and collection sinks. Reserving explicit 'move' for Tier 3 "
      "move-only resources, consuming 'move' parameters, 'SharedRef<T>', and "
      "borrow-vs-move bindings keeps ownership transfers clear."
    ),
    how_to_fix="Remove the redundant 'move' keyword.",
    example="items.push(point);  // owned Tier 2 local moves implicitly",
    doc_ref="docs/ownership.md#the-four-ownership-tiers",
  ),
  WarningCode.W_PREFER_OPTIONAL_CHAIN: ErrorExplanation(
    code="W_PREFER_OPTIONAL_CHAIN",
    title="Single-statement 'if let' unwrap can use optional chaining '?.'",
    why=(
      "A single-statement 'if let x ?= opt { x.method(...); }' with no 'else' "
      "branch adds boilerplate where optional chaining expresses the same "
      "intent directly."
    ),
    how_to_fix=(
      "Replace with 'opt?.method(...);' (or 'let _ = opt?.method(...);' if "
      "the method returns a non-void value)."
    ),
    example="engine?.update(dt);",
  ),
}


def get_error_explanation(code: str) -> ErrorExplanation | None:
  """Looks up an ErrorExplanation by ErrorCode or WarningCode.

  Lookup is case-insensitive and allows omitting the leading ``E_`` or ``W_``.
  """
  normalized = code.strip().upper()
  if not normalized:
    return None
  if normalized.startswith("W_"):
    try:
      return WARNING_EXPLANATIONS.get(WarningCode(normalized))
    except ValueError:
      return None
  if normalized.startswith("E_"):
    try:
      return ERROR_EXPLANATIONS.get(ErrorCode(normalized))
    except ValueError:
      return None
  try:
    return ERROR_EXPLANATIONS.get(ErrorCode(f"E_{normalized}"))
  except ValueError:
    pass
  try:
    return WARNING_EXPLANATIONS.get(WarningCode(f"W_{normalized}"))
  except ValueError:
    return None


def format_error_explanation(code: str) -> str | None:
  """Formats a terminal-friendly explanation for *code*, or None if unknown."""
  exp = get_error_explanation(code)
  if exp is None:
    return None
  lines = [
    f"{exp.code} — {exp.title}",
    "",
    "Why:",
    f"  {exp.why}",
    "",
    "How to fix:",
    f"  {exp.how_to_fix}",
  ]
  if exp.example:
    lines.extend(["", "Example:"])
    lines.extend(f"  {ex_line}" for ex_line in exp.example.splitlines())
  if exp.doc_ref:
    lines.extend(["", f"See also: {exp.doc_ref}"])
  return "\n".join(lines)

