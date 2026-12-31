"""Centralized catalog of stable Sapphire compiler diagnostic codes."""

from __future__ import annotations

import re
from enum import StrEnum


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


class WarningCode(StrEnum):
  """Stable warning codes emitted by semantic lints."""

  W_UNUSED_IMPORT = "W_UNUSED_IMPORT"
  W_UNUSED_VARIABLE = "W_UNUSED_VARIABLE"
  W_DOUBLE_MAP_LOOKUP = "W_DOUBLE_MAP_LOOKUP"
  W_DISCARDED_OPTIONAL = "W_DISCARDED_OPTIONAL"
  W_COPY_WRITEBACK = "W_COPY_WRITEBACK"
  W_MAP_KEYS_VALUES_ALLOC = "W_MAP_KEYS_VALUES_ALLOC"
  W_NONFATAL_TEST_PRECONDITION = "W_NONFATAL_TEST_PRECONDITION"
  W_UNIDIOMATIC_TEST_ASSERT = "W_UNIDIOMATIC_TEST_ASSERT"
  W_UNCONDITIONAL_RECURSION = "W_UNCONDITIONAL_RECURSION"
  W_DUPLICATE_EXPORT_ALIAS = "W_DUPLICATE_EXPORT_ALIAS"
  W_UNNECESSARY_VAR = "W_UNNECESSARY_VAR"
  W_PREFER_IN_PLACE = "W_PREFER_IN_PLACE"
  W_STRING_CONCAT_IN_LOOP = "W_STRING_CONCAT_IN_LOOP"
  W_REDUNDANT_COPY = "W_REDUNDANT_COPY"
  W_REDUNDANT_MOVE = "W_REDUNDANT_MOVE"
  W_PREFER_OPTIONAL_CHAIN = "W_PREFER_OPTIONAL_CHAIN"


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
    ("already defined", "duplicate", "redeclared", "redefinition", "shadows"),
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


# Re-export explanation catalog for backwards compatibility.
from sapphire.common.error_explanations import (  # noqa: E402
  ERROR_EXPLANATIONS,
  WARNING_EXPLANATIONS,
  ErrorExplanation,
  format_error_explanation,
  get_error_explanation,
)

__all__ = [
  "ERROR_EXPLANATIONS",
  "WARNING_EXPLANATIONS",
  "ErrorCode",
  "ErrorExplanation",
  "WarningCode",
  "classify_error_code",
  "format_error_explanation",
  "get_error_explanation",
]
