"""Centralized catalog of stable Sapphire compiler diagnostic codes."""

import re
from dataclasses import dataclass
from enum import StrEnum


@dataclass(frozen=True, slots=True)
class ErrorExplanation:
  """Human-readable explanation for a stable Sapphire ErrorCode."""

  code: str
  title: str
  why: str
  how_to_fix: str
  example: str | None = None
  doc_ref: str | None = None


class ErrorCode(StrEnum):
  """Stable diagnostic codes emitted by the parser and semantic analyzer."""

  E_SYNTAX = "E_SYNTAX"
  E_IMMUTABLE_ASSIGN = "E_IMMUTABLE_ASSIGN"
  E_USE_AFTER_MOVE = "E_USE_AFTER_MOVE"
  E_OWNERSHIP_TRANSFER = "E_OWNERSHIP_TRANSFER"
  E_FROZEN_LVALUE = "E_FROZEN_LVALUE"
  E_BORROW_ALIAS = "E_BORROW_ALIAS"
  E_BORROW_ESCAPE = "E_BORROW_ESCAPE"
  E_ARENA_ESCAPE = "E_ARENA_ESCAPE"
  E_NO_STRUCT_UPCAST = "E_NO_STRUCT_UPCAST"
  E_ENCAPSULATED_FIELD_MUTATION = "E_ENCAPSULATED_FIELD_MUTATION"
  E_TYPE_MISMATCH = "E_TYPE_MISMATCH"
  E_UNDEFINED_SYMBOL = "E_UNDEFINED_SYMBOL"
  E_DUPLICATE_SYMBOL = "E_DUPLICATE_SYMBOL"
  E_ARITY_MISMATCH = "E_ARITY_MISMATCH"
  E_EXHAUSTIVENESS = "E_EXHAUSTIVENESS"
  E_INVALID_RETURN = "E_INVALID_RETURN"
  E_INVALID_CONTROL_FLOW = "E_INVALID_CONTROL_FLOW"
  E_INVALID_OPERATION = "E_INVALID_OPERATION"
  E_INVALID_CAST = "E_INVALID_CAST"
  E_INVALID_OPTIONAL = "E_INVALID_OPTIONAL"
  E_INVALID_MEMBER = "E_INVALID_MEMBER"
  E_INVALID_CALL = "E_INVALID_CALL"
  E_INVALID_GENERIC = "E_INVALID_GENERIC"
  E_INVALID_TRAIT_IMPL = "E_INVALID_TRAIT_IMPL"
  E_INVALID_STRUCT = "E_INVALID_STRUCT"
  E_INVALID_PROTO = "E_INVALID_PROTO"
  E_INVALID_MODULE = "E_INVALID_MODULE"
  E_INVALID_COROUTINE = "E_INVALID_COROUTINE"
  E_INVALID_CONST = "E_INVALID_CONST"
  E_INVALID_COLLECTION = "E_INVALID_COLLECTION"
  E_SEMANTIC = "E_SEMANTIC"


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
      "Under scope-bound exclusivity, a value cannot be modified while a "
      "local alias ('let b = a;'), a 'for-in' loop, an active 'if'/'guard' "
      "unwrap, or a live coroutine is still using it. This prevents iterator "
      "invalidation and surprise aliasing bugs without lifetime annotations."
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
    doc_ref="docs/ownership.md#scope-bound-exclusivity-at-call-sites",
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
    title="Symbol declared more than once in the same scope",
    why=(
      "Redeclaring a variable, parameter, field, method, or type with the "
      "same name in one scope makes references ambiguous."
    ),
    how_to_fix="Rename one of the conflicting declarations or remove the copy.",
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


def get_error_explanation(code: str) -> ErrorExplanation | None:
  """Looks up an ErrorExplanation by code (case-insensitive, E_ optional)."""
  normalized = code.strip().upper()
  if not normalized:
    return None
  if not normalized.startswith("E_"):
    normalized = f"E_{normalized}"
  try:
    enum_code = ErrorCode(normalized)
  except ValueError:
    return None
  return ERROR_EXPLANATIONS.get(enum_code)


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


# Strip quoted user identifiers before keyword classification so names like
# `'battle_arena'` or `'escape_key'` cannot trigger unrelated rules, while
# preserving Sapphire control-flow keywords that appear in diagnostics.
_QUOTED_NON_KEYWORD_RE = re.compile(
  r"'(?!break'|continue'|yield'|return'|clone')[^']*'"
)


def _compile_rule_pattern(needles: tuple[str, ...]) -> re.Pattern[str]:
  """Compiles needle strings into a single regex with word boundaries."""
  parts: list[str] = []
  for needle in needles:
    escaped = re.escape(needle)
    prefix = r"\b" if needle and needle[0].isalnum() else ""
    suffix = r"\b" if needle and needle[-1].isalnum() else ""
    parts.append(f"{prefix}{escaped}{suffix}")
  return re.compile("|".join(parts))


_CLASSIFICATION_RULES: tuple[tuple[tuple[str, ...], ErrorCode], ...] = (
  (
    ("while it is frozen", "frozen by", "frozen variable"),
    ErrorCode.E_FROZEN_LVALUE,
  ),
  (
    (
      "use of moved",
      "after move",
      "moved value",
      "moved variable",
      "cannot move variable",
    ),
    ErrorCode.E_USE_AFTER_MOVE,
  ),
  (
    (
      "cannot implicitly copy",
      "cannot copy move-only",
      "cannot copy or take ownership",
      "inside destructor",
      "from destructor",
      "cannot copy or partially move",
      "cannot move borrowed",
      "cannot move receiver",
      "cannot move module-level",
      "cannot move captured",
      "cannot move outer-loop",
      "cannot move out of",
      "cannot return borrowed",
      "cannot return receiver",
      "cannot return captured",
      "cannot return module-level",
    ),
    ErrorCode.E_OWNERSHIP_TRANSFER,
  ),
  (
    ("encapsulated struct",),
    ErrorCode.E_ENCAPSULATED_FIELD_MUTATION,
  ),
  (
    (
      "cannot assign to immutable",
      "cannot assign to constant",
      "cannot assign to read-only",
      "cannot assign to index of constant",
      "cannot assign to key of constant",
      "cannot assign to field",
      "cannot mutate immutable",
      "cannot mutate constant",
      "cannot mutate field",
      "cannot mutate collection",
      "cannot mutate through deeply immutable",
      "cannot mutably borrow through deeply immutable",
      "cannot mutably borrow immutable",
      "cannot pass constant",
      "cannot pass field of deeply immutable",
      "cannot invoke mutating",
      "cannot invoke in-place",
      "cannot call mutating",
      "cannot borrow through deeply immutable",
      "cannot borrow through read-only",
      "cannot borrow through constant",
      "cannot reassign",
      "is not a mutable variable",
      "is immutable",
      "immutable variable",
      "immutable field",
      "immutable receiver",
      "immutable method",
      "cannot modify immutable",
      "mutating method",
      "requires mutable",
      "requires a mutable",
      "invalid assignment target",
    ),
    ErrorCode.E_IMMUTABLE_ASSIGN,
  ),
  (
    ("aliasing", "aliased", "mutable borrow", "mutably borrowed"),
    ErrorCode.E_BORROW_ALIAS,
  ),
  (
    (
      "borrowed local",
      "captures local",
      "capturing local",
      "borrowing local",
      "stack borrow",
      "stack-borrow",
      "borrow escape",
    ),
    ErrorCode.E_BORROW_ESCAPE,
  ),
  (("exhaustive", "missing match arm"), ErrorCode.E_EXHAUSTIVENESS),
  (("recursive struct", "infinite size"), ErrorCode.E_INVALID_STRUCT),
  (
    ("undefined", "not defined", "unknown identifier", "unknown type"),
    ErrorCode.E_UNDEFINED_SYMBOL,
  ),
  (
    ("already defined", "duplicate", "redeclared", "redefinition"),
    ErrorCode.E_DUPLICATE_SYMBOL,
  ),
  (
    ("no field", "no member", "no method", "has no attribute"),
    ErrorCode.E_INVALID_MEMBER,
  ),
  (("cannot cast struct", "up-cast", "upcast"), ErrorCode.E_NO_STRUCT_UPCAST),
  (("cannot cast",), ErrorCode.E_INVALID_CAST),
  (
    (
      "type mismatch",
      "cannot assign",
      "incompatible type",
      "incompatible types",
      "not compatible with expected",
      "not compatible with parameter",
      "not compatible with field",
      "must be of type",
      "must resolve to",
      "cannot compare",
    ),
    ErrorCode.E_TYPE_MISMATCH,
  ),
  (("arena", "escape"), ErrorCode.E_ARENA_ESCAPE),
  (
    (
      "'break'",
      "'continue'",
      "outside of loop",
      "guard ",
      "match case",
      "match expression",
      "match pattern",
      "nested ternary",
    ),
    ErrorCode.E_INVALID_CONTROL_FLOW,
  ),
  (("coroutine", "yield", "'yield'", "resume"), ErrorCode.E_INVALID_COROUTINE),
  (
    ("return ", "'return'", "must return", "cannot return", "missing return"),
    ErrorCode.E_INVALID_RETURN,
  ),
  (("compile-time constant",), ErrorCode.E_INVALID_CONST),
  (("trait", "impl "), ErrorCode.E_INVALID_TRAIT_IMPL),
  (("proto", "clone", "'clone'"), ErrorCode.E_INVALID_PROTO),
  (("import", "export", "module"), ErrorCode.E_INVALID_MODULE),
  (("generic", "type argument", "type parameter"), ErrorCode.E_INVALID_GENERIC),
  (
    (
      "expects ",
      "argument count",
      "parameter count",
      "arity",
      "too many arguments",
      "too few arguments",
      "not enough arguments",
      "expected at least",
      "expected at most",
      "takes no arguments",
      "takes at most",
      "requires exactly",
      "requires at least",
      "requires mandatory",
      "missing required argument",
      "missing required parameter",
      "unexpected keyword argument",
      "unexpected named argument",
      "unknown named argument",
      "unexpected positional argument",
      "positional argument cannot follow",
      "multiple values provided",
      "got 0 arguments",
    ),
    ErrorCode.E_ARITY_MISMATCH,
  ),
  (("optional", "coalesce", "unwrap", "nil"), ErrorCode.E_INVALID_OPTIONAL),
  (("not callable", "cannot call"), ErrorCode.E_INVALID_CALL),
  (("constant", "const "), ErrorCode.E_INVALID_CONST),
  (("array", "map", "index"), ErrorCode.E_INVALID_COLLECTION),
  (
    ("struct", "destructor", "constructor", "copy hook", "base initializer"),
    ErrorCode.E_INVALID_STRUCT,
  ),
  (
    ("operator", "operand", "cannot apply", "invalid binary", "invalid unary"),
    ErrorCode.E_INVALID_OPERATION,
  ),
)

_COMPILED_CLASSIFICATION_RULES: tuple[
  tuple[re.Pattern[str], ErrorCode], ...
] = tuple(
  (_compile_rule_pattern(needles), code)
  for needles, code in _CLASSIFICATION_RULES
)


def classify_error_code(message: str) -> ErrorCode:
  """Infers a stable ErrorCode from a semantic error message."""
  sanitized = _QUOTED_NON_KEYWORD_RE.sub("''", message.lower())
  for pattern, code in _COMPILED_CLASSIFICATION_RULES:
    if pattern.search(sanitized):
      return code
  return ErrorCode.E_SEMANTIC
