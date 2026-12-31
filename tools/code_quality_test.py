"""Automated architectural & code-quality guardrails for the Sapphire codebase.

Enforces five invariants across non-generated production Python files under
`sapphire/`, `tools/`, and `testing/` using a strictly-shrinking baseline
(`tools/code_quality_baseline.json`):

1. Module size ceiling (<= 1,100 LOC; soft target 1,000 LOC), with permanent
   exemptions only for declarative schema/runtime templates.
2. Function size ceiling (<= 80 LOC helpers, <= 120 LOC `visit_*` visitors).
3. Inline "why" comment coverage on nontrivial functions (LOC >= 60 & CC >= 12
   must contain >= 1 non-directive inline `#` comment).
4. Slotted dataclass invariant (all `@dataclass` in `sapphire/` use
   `slots=True`).
5. Mega ad-hoc AST-walker guard (functions inspecting >= 12 distinct concrete
   `*Node` classes via `isinstance` instead of a shared walker or `match`).

Run `python tools/code_quality_test.py --update-baseline` after refactoring
legacy hotspots to shrink `tools/code_quality_baseline.json`.
"""

from __future__ import annotations

import ast
import io
import json
import re
import sys
import tempfile
import tokenize
import unittest
from dataclasses import dataclass
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
_BASELINE_PATH = Path(__file__).resolve().parent / "code_quality_baseline.json"
_SCAN_ROOTS = ("sapphire", "tools", "testing")

# Pure declarative schema that intentionally lives in a single canonical file.
EXEMPT_MODULE_LOC_FILES: frozenset[str] = frozenset(
  {
    "sapphire/parser/ast.py",
  }
)

MODULE_LOC_HARD_LIMIT = 1100
MODULE_LOC_SOFT_LIMIT = 1000
# Hard ceiling for non-test Rust source files under `compiler/<crate>/`,
# matching Python's soft target (with `compiler/AGENTS.md` recommending <= 600).
RUST_MODULE_LOC_HARD_LIMIT = 1000
HELPER_FUNC_LOC_LIMIT = 80
VISITOR_FUNC_LOC_LIMIT = 120
COMMENT_MIN_LOC = 60
COMMENT_MIN_CC = 12
MEGA_WALKER_NODE_LIMIT = 12

_ABSTRACT_NODE_BASES = frozenset(
  {"ASTNode", "DeclNode", "ExprNode", "StmtNode", "TypeNode"}
)
_DIRECTIVE_PREFIXES = ("noqa", "type:", "pyright:", "pragma:")


@dataclass(frozen=True, slots=True)
class FunctionMetrics:
  """AST and comment metrics for a single Python function or method."""

  qualname: str
  lines: int
  complexity: int
  inline_comments: int
  isinstance_node_types: int
  is_visitor: bool


def iter_production_files(repo_root: Path = _REPO_ROOT) -> list[Path]:
  """Returns sorted non-generated, non-test Python files under scan roots."""
  files: list[Path] = []
  for root_name in _SCAN_ROOTS:
    base = repo_root / root_name
    if not base.exists():
      continue
    for path in sorted(base.rglob("*.py")):
      rel = path.relative_to(repo_root).as_posix()
      if rel.startswith("sapphire/parser/gen/") or rel == (
        "sapphire/code_gen/runtime/python_runtime_body.py"
      ):
        continue
      if path.name.endswith("_test.py"):
        continue
      files.append(path)
  return files


def iter_rust_production_files(repo_root: Path = _REPO_ROOT) -> list[Path]:
  """Returns sorted non-test `.rs` files under `compiler/<crate>/`."""
  compiler_dir = repo_root / "compiler"
  if not compiler_dir.is_dir():
    return []
  files: list[Path] = []
  for crate_dir in sorted(compiler_dir.iterdir()):
    # Only scan Cargo crate directories (skips `target/` and non-crate files).
    if not (crate_dir / "Cargo.toml").is_file():
      continue
    for path in sorted(crate_dir.rglob("*.rs")):
      if path.name.endswith("_test.rs"):
        continue
      files.append(path)
  return files


def collect_rust_loc_violations(
  repo_root: Path = _REPO_ROOT,
  limit: int = RUST_MODULE_LOC_HARD_LIMIT,
) -> dict[str, int]:
  """Returns Rust production files whose line count exceeds *limit*."""
  violations: dict[str, int] = {}
  for path in iter_rust_production_files(repo_root):
    loc = len(path.read_text(encoding="utf-8").splitlines())
    if loc > limit:
      violations[path.relative_to(repo_root).as_posix()] = loc
  return violations


_RUST_RUNTIME_PANIC_RE = re.compile(
  r"\b(?:panic|assert|assert_eq|assert_ne)!\s*\("
)
_RUST_UNSAFE_BLOCK_RE = re.compile(r"\bunsafe\s*\{")
_RUST_VEC_BIND_RE = re.compile(
  r"\blet\s+(?:mut\s+)?([a-zA-Z_][a-zA-Z0-9_]*)\s*(?::[^=]+)?=\s*"
  r"(?:vec!\[0_u8|Vec::new\(\))"
)


def collect_rust_runtime_safety_violations(
  repo_root: Path = _REPO_ROOT,
) -> list[str]:
  """Checks `compiler/sapphire-runtime/` production files for safety invariants.

  Enforces:
  1. Every `unsafe {` block is preceded within 8 lines by a `// SAFETY:` note.
  2. Outside `panic.rs`, no `panic!`/`assert!` macros (use `panic_with_str`).
  3. No `Vec<u8>` local is passed to `release_elem`/`retain_elem`/`eq_elem`.
  """
  runtime_dir = repo_root / "compiler" / "sapphire-runtime"
  if not runtime_dir.is_dir():
    return []
  violations: list[str] = []
  for path in sorted(runtime_dir.rglob("*.rs")):
    if path.name.endswith("_test.rs"):
      continue
    rel = path.relative_to(repo_root).as_posix()
    lines = path.read_text(encoding="utf-8").splitlines()
    vec_locals: set[str] = set()
    for idx, line in enumerate(lines):
      stripped = line.strip()
      if stripped.startswith("//"):
        continue
      if path.name != "panic.rs" and _RUST_RUNTIME_PANIC_RE.search(stripped):
        violations.append(
          f"{rel}:{idx + 1}: use panic_with_str instead of panic!/assert!"
        )
      if _RUST_UNSAFE_BLOCK_RE.search(stripped):
        window = "\n".join(lines[max(0, idx - 8) : idx + 1])
        if "// SAFETY:" not in window:
          violations.append(
            f"{rel}:{idx + 1}: unsafe block missing // SAFETY: comment"
          )
      if m := _RUST_VEC_BIND_RE.search(stripped):
        vec_locals.add(m.group(1))
      if vec_locals and (
        ".release_elem(" in stripped
        or ".retain_elem(" in stripped
        or ".eq_elem(" in stripped
      ):
        for var_name in sorted(vec_locals):
          if re.search(rf"\b{re.escape(var_name)}\.as_(?:mut_)?ptr\(\)", stripped):
            violations.append(
              f"{rel}:{idx + 1}: Vec<u8> `{var_name}` passed to typed FFI "
              "callback (use AlignedStagingBuf)"
            )
  return violations


_RUST_LLVM_UNCHECKED_ARGS_RE = re.compile(r"\bargs\[")
_RUST_BANNED_CLIPPY_ALLOW_RE = re.compile(
  r"#!?\s*\[\s*allow\s*\([^)]*clippy::"
  r"(?:too_many_arguments|type_complexity)\b"
)


def collect_rust_compiler_hygiene_violations(
  repo_root: Path = _REPO_ROOT,
) -> list[str]:
  """Checks Rust compiler crates for unchecked `args[]` and banned clippy allows.

  Enforces:
  1. Zero unchecked `args[` indexing in `compiler/sapphire-llvm/codegen/*.rs`
     (use `FunctionCodegen::require_arg` so malformed MIR returns `Err`).
  2. Zero `#[allow(clippy::too_many_arguments | type_complexity)]` in non-test
     Rust files under `compiler/` (use context/callback structs instead).
  """
  compiler_dir = repo_root / "compiler"
  if not compiler_dir.is_dir():
    return []
  violations: list[str] = []
  for path in sorted(compiler_dir.rglob("*.rs")):
    rel_parts = path.relative_to(compiler_dir).parts
    if "target" in rel_parts or path.name.endswith("_test.rs"):
      continue
    rel = path.relative_to(repo_root).as_posix()
    in_llvm_codegen = rel.startswith("compiler/sapphire-llvm/codegen/")
    for idx, line in enumerate(
      path.read_text(encoding="utf-8").splitlines(), start=1
    ):
      stripped = line.strip()
      if stripped.startswith("//"):
        continue
      if in_llvm_codegen and _RUST_LLVM_UNCHECKED_ARGS_RE.search(stripped):
        violations.append(
          f"{rel}:{idx}: unchecked `args[...]` indexing "
          "(use FunctionCodegen::require_arg)"
        )
      if _RUST_BANNED_CLIPPY_ALLOW_RE.search(stripped):
        violations.append(
          f"{rel}:{idx}: banned clippy suppression "
          "(introduce a context/callback struct instead)"
        )
  return violations


def collect_production_test_import_violations(
  repo_root: Path = _REPO_ROOT,
) -> list[str]:
  """Flags non-test `sapphire/` or `tools/` modules importing `*_test`."""
  violations: list[str] = []
  for root_name in ("sapphire", "tools"):
    base = repo_root / root_name
    if not base.is_dir():
      continue
    for path in sorted(base.rglob("*.py")):
      rel = path.relative_to(repo_root).as_posix()
      if rel.startswith("sapphire/parser/gen/") or path.name.endswith(
        "_test.py"
      ):
        continue
      tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
      for node in ast.walk(tree):
        if isinstance(node, ast.Import):
          for alias in node.names:
            if any(part.endswith("_test") for part in alias.name.split(".")):
              violations.append(
                f"{rel}:{node.lineno}: production module imports `{alias.name}`"
              )
        elif isinstance(node, ast.ImportFrom):
          mod = node.module or ""
          if any(part.endswith("_test") for part in mod.split(".")):
            violations.append(
              f"{rel}:{node.lineno}: production module imports from `{mod}`"
            )
          for alias in node.names:
            if alias.name.endswith("_test"):
              violations.append(
                f"{rel}:{node.lineno}: production module imports `{alias.name}`"
              )
  return violations


_EMITTED_BUFFER_RE_SUB_RE = re.compile(
  r"\b(?:re|pat\w*)\.sub\([^)]*\b(?:chunk|chunks|body_text|output)\b"
)


def collect_codegen_hygiene_violations(
  repo_root: Path = _REPO_ROOT,
) -> list[str]:
  """Flags regex rewrites over emitted output buffers in `sapphire/code_gen/`
  and inline `(function(` IIFE templates in `sapphire/code_gen/intrinsics.py`.
  """
  violations: list[str] = []
  cg_dir = repo_root / "sapphire" / "code_gen"
  if not cg_dir.is_dir():
    return violations
  for path in sorted(cg_dir.glob("*.py")):
    if path.name.endswith("_test.py"):
      continue
    rel = path.relative_to(repo_root).as_posix()
    source = path.read_text(encoding="utf-8")
    for idx, line in enumerate(source.splitlines(), start=1):
      stripped = line.strip()
      if stripped.startswith("#"):
        continue
      if _EMITTED_BUFFER_RE_SUB_RE.search(stripped):
        violations.append(
          f"{rel}:{idx}: regex `.sub(...)` over emitted buffer "
          "(use a target-language lexical scanner instead)"
        )
    if path.name == "intrinsics.py":
      tree = ast.parse(source, filename=rel)
      for node in ast.walk(tree):
        if (
          isinstance(node, ast.Constant)
          and isinstance(node.value, str)
          and "(function(" in node.value
        ):
          violations.append(
            f"{rel}:{node.lineno}: `(function(` IIFE template in intrinsics.py "
            "(hoist straight-line Lua locals via lua_match_lifting.py instead)"
          )
  return violations


_FORBIDDEN_LAYER_IMPORTS: tuple[tuple[str, tuple[str, ...]], ...] = (
  (
    "sapphire/common/",
    (
      "sapphire.parser",
      "sapphire.semantics",
      "sapphire.code_gen",
      "sapphire.mir",
      "sapphire.lsp",
      "sapphire.cli",
    ),
  ),
  (
    "sapphire/semantics/",
    (
      "sapphire.code_gen",
      "sapphire.cli",
    ),
  ),
)


def _matches_prefix(module_name: str, prefix: str) -> bool:
  return module_name == prefix or module_name.startswith(prefix + ".")


def collect_layer_import_violations(
  repo_root: Path = _REPO_ROOT,
) -> list[str]:
  """Enforces compiler layer boundaries across `sapphire/common/` and
  `sapphire/semantics/`.
  """
  violations: list[str] = []
  for dir_prefix, forbidden in _FORBIDDEN_LAYER_IMPORTS:
    base = repo_root / dir_prefix.rstrip("/")
    if not base.is_dir():
      continue
    for path in sorted(base.rglob("*.py")):
      if path.name.endswith("_test.py"):
        continue
      rel = path.relative_to(repo_root).as_posix()
      tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
      for node in ast.walk(tree):
        imported: list[str] = []
        if isinstance(node, ast.Import):
          imported = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
          imported = [node.module]
        for mod in imported:
          for banned in forbidden:
            if _matches_prefix(mod, banned):
              violations.append(
                f"{rel}:{node.lineno}: `{dir_prefix}` must not import `{mod}`"
              )
  return violations


def collect_trapped_future_import_violations(
  repo_root: Path = _REPO_ROOT,
) -> list[str]:
  """Flags `from __future__ import` accidentally trapped inside a docstring."""
  violations: list[str] = []
  for root_name in ("sapphire", "tools"):
    base = repo_root / root_name
    if not base.is_dir():
      continue
    for path in sorted(base.rglob("*.py")):
      rel = path.relative_to(repo_root).as_posix()
      if rel.startswith("sapphire/parser/gen/") or path.name.endswith(
        "_test.py"
      ):
        continue
      tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
      for node in ast.walk(tree):
        if isinstance(
          node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        ):
          doc = ast.get_docstring(node, clean=False)
          if doc and "from __future__ import" in doc:
            lineno = getattr(node, "lineno", 1)
            violations.append(
              f"{rel}:{lineno}: `from __future__ import` trapped in docstring"
            )
  return violations


_MAX_CLASS_TYPE_CHECKING_LOC = 40
_STALE_PHASE_ERROR_RE = re.compile(r"\bPhase\s+[0-9]")


def collect_mixin_type_checking_violations(
  repo_root: Path = _REPO_ROOT,
) -> list[str]:
  """Flags oversized class-body `if TYPE_CHECKING:` stub blocks in `sapphire/`.

  Mixins should inherit a shared host typing base (such as `_MirLowererHost` or
  `_TypeCheckerBase`) instead of duplicating large stub blocks.
  """
  violations: list[str] = []
  base = repo_root / "sapphire"
  if not base.is_dir():
    return violations
  for path in sorted(base.rglob("*.py")):
    rel = path.relative_to(repo_root).as_posix()
    if rel.startswith("sapphire/parser/gen/") or path.name.endswith("_test.py"):
      continue
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
    for node in ast.walk(tree):
      if not isinstance(node, ast.ClassDef):
        continue
      for stmt in node.body:
        if (
          isinstance(stmt, ast.If)
          and isinstance(stmt.test, ast.Name)
          and stmt.test.id == "TYPE_CHECKING"
        ):
          block_loc = (stmt.end_lineno or stmt.lineno) - stmt.lineno + 1
          if block_loc > _MAX_CLASS_TYPE_CHECKING_LOC:
            violations.append(
              f"{rel}:{stmt.lineno}: {node.name} `if TYPE_CHECKING:` block "
              f"is {block_loc} LOC (> {_MAX_CLASS_TYPE_CHECKING_LOC}); use a "
              "shared host typing base"
            )
  return violations


def collect_mir_error_phase_violations(
  repo_root: Path = _REPO_ROOT,
) -> list[str]:
  """Flags stale roadmap `'Phase <N>'` labels in `MirLoweringError` strings."""
  violations: list[str] = []
  mir_dir = repo_root / "sapphire" / "mir"
  if not mir_dir.is_dir():
    return violations
  for path in sorted(mir_dir.glob("*.py")):
    if path.name.endswith("_test.py"):
      continue
    rel = path.relative_to(repo_root).as_posix()
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
    for node in ast.walk(tree):
      if not isinstance(node, ast.Call):
        continue
      func = node.func
      is_mir_err = (
        isinstance(func, ast.Name) and func.id == "MirLoweringError"
      ) or (isinstance(func, ast.Attribute) and func.attr == "_error")
      if not is_mir_err:
        continue
      for arg in node.args:
        for sub in ast.walk(arg):
          if (
            isinstance(sub, ast.Constant)
            and isinstance(sub.value, str)
            and _STALE_PHASE_ERROR_RE.search(sub.value)
          ):
            violations.append(
              f"{rel}:{sub.lineno}: stale roadmap phase label in "
              f"MirLoweringError message: {sub.value!r}"
            )
  return violations


_OPAQUE_TICKET_ID_RE = re.compile(r"\b(?:SEM|FP|PG|LUA|PYG)-\d+\b")
_MAX_CLASS_MIXIN_BASES = 6
_GRANDFATHERED_MIXIN_CAPS: dict[str, int] = {
  "sapphire/mir/lowerer.py:_MirLowerer": 19,
}


def collect_opaque_ticket_id_violations(
  repo_root: Path = _REPO_ROOT,
) -> list[str]:
  """Flags opaque internal ticket IDs in production Python comments/docstrings.
  """
  violations: list[str] = []
  for root_name in ("sapphire", "tools"):
    base = repo_root / root_name
    if not base.is_dir():
      continue
    for path in sorted(base.rglob("*.py")):
      rel = path.relative_to(repo_root).as_posix()
      if rel.startswith("sapphire/parser/gen/") or path.name.endswith(
        "_test.py"
      ):
        continue
      source = path.read_text(encoding="utf-8")
      reader = io.BytesIO(source.encode("utf-8")).readline
      for tok in tokenize.tokenize(reader):
        if tok.type == tokenize.COMMENT and _OPAQUE_TICKET_ID_RE.search(
          tok.string
        ):
          violations.append(
            f"{rel}:{tok.start[0]}: opaque ticket ID in comment: "
            f"{tok.string.strip()}"
          )
      tree = ast.parse(source, filename=rel)
      for node in ast.walk(tree):
        if isinstance(
          node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)
        ):
          doc = ast.get_docstring(node, clean=False)
          if doc and _OPAQUE_TICKET_ID_RE.search(doc):
            lineno = getattr(node, "lineno", 1)
            violations.append(
              f"{rel}:{lineno}: opaque ticket ID in docstring"
            )
  return violations


def collect_class_mixin_count_violations(
  repo_root: Path = _REPO_ROOT,
) -> list[str]:
  """Enforces a ceiling on direct mixin bases per class in `sapphire/`."""
  violations: list[str] = []
  base = repo_root / "sapphire"
  if not base.is_dir():
    return violations
  for path in sorted(base.rglob("*.py")):
    rel = path.relative_to(repo_root).as_posix()
    if rel.startswith("sapphire/parser/gen/") or path.name.endswith("_test.py"):
      continue
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)
    for node in ast.walk(tree):
      if not isinstance(node, ast.ClassDef):
        continue
      key = f"{rel}:{node.name}"
      cap = _GRANDFATHERED_MIXIN_CAPS.get(key, _MAX_CLASS_MIXIN_BASES)
      if len(node.bases) > cap:
        violations.append(
          f"{key} has {len(node.bases)} direct base classes (> cap {cap}); "
          "prefer composed collaborators over expanding mixin chains"
        )
  return violations


def _is_non_directive_comment(comment_text: str) -> bool:
  """Returns True when a `#` comment explains logic rather than tool flags."""
  body = comment_text.lstrip("#").strip().lower()
  if not body:
    return False
  return not body.startswith(_DIRECTIVE_PREFIXES)


def _extract_comment_lines(source: str) -> set[int]:
  """Returns 1-based line numbers containing non-directive inline comments."""
  lines: set[int] = set()
  reader = io.BytesIO(source.encode("utf-8")).readline
  for tok in tokenize.tokenize(reader):
    if tok.type == tokenize.COMMENT and _is_non_directive_comment(tok.string):
      lines.add(tok.start[0])
  return lines


def _cyclomatic_complexity(node: ast.AST) -> int:
  """Computes McCabe-style cyclomatic complexity for a function AST node."""
  cc = 1
  for child in ast.walk(node):
    if isinstance(
      child,
      ast.If
      | ast.While
      | ast.For
      | ast.AsyncFor
      | ast.ExceptHandler
      | ast.With
      | ast.AsyncWith
      | ast.IfExp,
    ):
      cc += 1
    elif isinstance(child, ast.BoolOp):
      cc += len(child.values) - 1
    elif isinstance(child, ast.comprehension):
      cc += 1 + len(child.ifs)
    elif isinstance(child, ast.Match):
      cc += len(child.cases)
  return cc


def _count_isinstance_node_types(node: ast.AST) -> int:
  """Counts distinct concrete `*Node` names checked via `isinstance`."""
  names: set[str] = set()
  for child in ast.walk(node):
    if (
      isinstance(child, ast.Call)
      and isinstance(child.func, ast.Name)
      and child.func.id == "isinstance"
      and len(child.args) >= 2
    ):
      for sub in ast.walk(child.args[1]):
        if (
          isinstance(sub, ast.Name)
          and sub.id.endswith("Node")
          and sub.id not in _ABSTRACT_NODE_BASES
        ):
          names.add(sub.id)
  return len(names)


def analyze_source(
  source: str, rel_path: str
) -> tuple[int, list[FunctionMetrics], list[str]]:
  """Analyzes a Python source string and returns module/function metrics.

  Returns `(total_loc, function_metrics, unslotted_dataclass_names)`.
  """
  total_loc = len(source.splitlines())
  tree = ast.parse(source, filename=rel_path)
  comment_lines = _extract_comment_lines(source)
  functions: list[FunctionMetrics] = []
  unslotted_dataclasses: list[str] = []

  def _walk(body: list[ast.stmt], prefix: str) -> None:
    seen_counts: dict[str, int] = {}
    for stmt in body:
      if isinstance(stmt, ast.ClassDef):
        qual = f"{prefix}.{stmt.name}" if prefix else stmt.name
        if rel_path.startswith("sapphire/"):
          for dec in stmt.decorator_list:
            dec_src = ast.unparse(dec)
            if "dataclass" in dec_src and "slots=True" not in dec_src:
              unslotted_dataclasses.append(qual)
        _walk(stmt.body, qual)
      elif isinstance(stmt, ast.FunctionDef | ast.AsyncFunctionDef):
        base_qual = f"{prefix}.{stmt.name}" if prefix else stmt.name
        idx = seen_counts.get(base_qual, 0)
        seen_counts[base_qual] = idx + 1
        qual = base_qual if idx == 0 else f"{base_qual}#{idx}"
        start = stmt.lineno
        end = stmt.end_lineno or start
        lines = end - start + 1
        c_in = sum(1 for ln in comment_lines if start <= ln <= end)
        functions.append(
          FunctionMetrics(
            qualname=qual,
            lines=lines,
            complexity=_cyclomatic_complexity(stmt),
            inline_comments=c_in,
            isinstance_node_types=_count_isinstance_node_types(stmt),
            is_visitor=stmt.name.startswith("visit_"),
          )
        )
        _walk(stmt.body, qual)

  _walk(tree.body, "")
  return total_loc, functions, unslotted_dataclasses


def collect_repo_violations(repo_root: Path = _REPO_ROOT) -> dict[str, object]:
  """Scans production files and returns current metrics exceeding limits."""
  module_loc: dict[str, int] = {}
  function_loc: dict[str, int] = {}
  undocumented_complex: list[str] = []
  mega_ast_walkers: dict[str, int] = {}
  unslotted_dataclasses: list[str] = []

  for path in iter_production_files(repo_root):
    rel = path.relative_to(repo_root).as_posix()
    source = path.read_text(encoding="utf-8")
    loc, funcs, unslotted = analyze_source(source, rel)

    if rel not in EXEMPT_MODULE_LOC_FILES and loc > MODULE_LOC_HARD_LIMIT:
      module_loc[rel] = loc

    for cls_name in unslotted:
      unslotted_dataclasses.append(f"{rel}:{cls_name}")

    for fn in funcs:
      key = f"{rel}:{fn.qualname}"
      limit = VISITOR_FUNC_LOC_LIMIT if fn.is_visitor else HELPER_FUNC_LOC_LIMIT
      if fn.lines > limit:
        function_loc[key] = fn.lines
      if (
        fn.lines >= COMMENT_MIN_LOC
        and fn.complexity >= COMMENT_MIN_CC
        and fn.inline_comments == 0
      ):
        undocumented_complex.append(key)
      if fn.isinstance_node_types >= MEGA_WALKER_NODE_LIMIT:
        mega_ast_walkers[key] = fn.isinstance_node_types

  return {
    "module_loc": dict(sorted(module_loc.items())),
    "function_loc": dict(sorted(function_loc.items())),
    "undocumented_complex": sorted(undocumented_complex),
    "mega_ast_walkers": dict(sorted(mega_ast_walkers.items())),
    "unslotted_dataclasses": sorted(unslotted_dataclasses),
  }


def compare_against_baseline(
  current: dict[str, object], baseline: dict[str, object]
) -> list[str]:
  """Compares live scan results against a shrinking baseline.

  Returns a list of human-readable failure messages (empty when clean).
  """
  failures: list[str] = []

  unslotted = current.get("unslotted_dataclasses", [])
  assert isinstance(unslotted, list)
  for entry in unslotted:
    failures.append(f"Dataclass missing slots=True: {entry}")

  # Check numeric-budget maps (module_loc, function_loc, mega_ast_walkers).
  for section, label in (
    ("module_loc", "Module LOC"),
    ("function_loc", "Function LOC"),
    ("mega_ast_walkers", "Ad-hoc AST walker node count"),
  ):
    cur_map = current.get(section, {})
    base_map = baseline.get(section, {})
    assert isinstance(cur_map, dict) and isinstance(base_map, dict)
    for key, val in cur_map.items():
      if key not in base_map:
        failures.append(f"New {label} violation: {key} ({val})")
      elif val > base_map[key]:
        failures.append(
          f"{label} regressed for {key}: {val} > baseline {base_map[key]}"
        )
    for key in base_map:
      if key not in cur_map:
        failures.append(
          f"Stale {label} baseline entry (remove from "
          f"tools/code_quality_baseline.json): {key}"
        )

  # Check undocumented complex functions set.
  cur_undoc = set(current.get("undocumented_complex", []))  # type: ignore[arg-type]
  base_undoc = set(baseline.get("undocumented_complex", []))  # type: ignore[arg-type]
  for key in sorted(cur_undoc - base_undoc):
    failures.append(
      f"New undocumented complex function (>= {COMMENT_MIN_LOC} LOC & "
      f"CC >= {COMMENT_MIN_CC} with 0 inline comments): {key}"
    )
  for key in sorted(base_undoc - cur_undoc):
    failures.append(
      "Stale undocumented_complex baseline entry (remove from "
      f"tools/code_quality_baseline.json): {key}"
    )

  return failures


class CodeQualityGuardrailTest(unittest.TestCase):
  """Enforces codebase size, complexity, comment, and dataclass guardrails."""

  def test_repo_matches_shrinking_quality_baseline(self) -> None:
    self.assertTrue(
      _BASELINE_PATH.is_file(),
      f"Missing quality baseline: {_BASELINE_PATH}",
    )
    baseline = json.loads(_BASELINE_PATH.read_text(encoding="utf-8"))
    current = collect_repo_violations(_REPO_ROOT)
    failures = compare_against_baseline(current, baseline)
    self.assertEqual(
      failures,
      [],
      "Code quality guardrails failed:\n" + "\n".join(failures),
    )

  def test_rust_modules_match_size_limit(self) -> None:
    violations = collect_rust_loc_violations(_REPO_ROOT)
    self.assertEqual(
      violations,
      {},
      "Rust non-test modules exceeding "
      f"{RUST_MODULE_LOC_HARD_LIMIT} LOC: {violations}",
    )

  def test_rust_runtime_safety_invariants(self) -> None:
    violations = collect_rust_runtime_safety_violations(_REPO_ROOT)
    self.assertEqual(
      violations,
      [],
      "sapphire-runtime safety guardrail violations:\n"
      + "\n".join(violations),
    )

  def test_rust_compiler_hygiene_invariants(self) -> None:
    violations = collect_rust_compiler_hygiene_violations(_REPO_ROOT)
    self.assertEqual(
      violations,
      [],
      "Rust compiler hygiene guardrail violations:\n" + "\n".join(violations),
    )

  def test_native_e2e_fixtures_cover_all_expectations(self) -> None:
    from testing.e2e._expectations import EXPECTATIONS
    from testing.e2e.native_e2e_test import NATIVE_E2E_FIXTURES

    covered = {name for name, _ in NATIVE_E2E_FIXTURES}
    self.assertEqual(
      covered,
      set(EXPECTATIONS.keys()),
      "native_e2e_test must cover every fixture registered in EXPECTATIONS",
    )

  def test_production_modules_never_import_test_modules(self) -> None:
    violations = collect_production_test_import_violations(_REPO_ROOT)
    self.assertEqual(
      violations,
      [],
      "Production modules must not import *_test modules:\n"
      + "\n".join(violations),
    )

  def test_codegen_hygiene_zero_violations(self) -> None:
    violations = collect_codegen_hygiene_violations(_REPO_ROOT)
    self.assertEqual(
      violations,
      [],
      "Codegen hygiene guardrail violations:\n" + "\n".join(violations),
    )

  def test_layer_import_boundaries(self) -> None:
    violations = collect_layer_import_violations(_REPO_ROOT)
    self.assertEqual(
      violations,
      [],
      "Compiler layer import boundary violations:\n" + "\n".join(violations),
    )

  def test_no_trapped_future_imports(self) -> None:
    violations = collect_trapped_future_import_violations(_REPO_ROOT)
    self.assertEqual(
      violations,
      [],
      "Trapped `from __future__ import` in docstrings:\n"
      + "\n".join(violations),
    )

  def test_mixin_type_checking_blocks_stay_compact(self) -> None:
    violations = collect_mixin_type_checking_violations(_REPO_ROOT)
    self.assertEqual(
      violations,
      [],
      "Oversized class-body `if TYPE_CHECKING:` blocks:\n"
      + "\n".join(violations),
    )

  def test_mir_errors_have_no_roadmap_phase_labels(self) -> None:
    violations = collect_mir_error_phase_violations(_REPO_ROOT)
    self.assertEqual(
      violations,
      [],
      "Stale roadmap phase labels in MIR lowering errors:\n"
      + "\n".join(violations),
    )

  def test_no_opaque_ticket_ids_in_production_comments(self) -> None:
    violations = collect_opaque_ticket_id_violations(_REPO_ROOT)
    self.assertEqual(
      violations,
      [],
      "Opaque internal ticket IDs in production comments/docstrings:\n"
      + "\n".join(violations),
    )

  def test_class_mixin_base_count_ceiling(self) -> None:
    violations = collect_class_mixin_count_violations(_REPO_ROOT)
    self.assertEqual(
      violations,
      [],
      "Class direct base-count ceiling exceeded:\n" + "\n".join(violations),
    )


class CodeQualityHelpersTest(unittest.TestCase):
  """Unit tests for the AST/comment guardrail helpers themselves."""

  def test_detects_unslotted_dataclass_in_sapphire(self) -> None:
    src = (
      "from dataclasses import dataclass\n"
      "@dataclass\n"
      "class Bad:\n"
      "  x: int\n"
      "@dataclass(slots=True)\n"
      "class Good:\n"
      "  x: int\n"
    )
    _, _, unslotted = analyze_source(src, "sapphire/foo.py")
    self.assertEqual(unslotted, ["Bad"])

  def test_ignores_directive_only_comments(self) -> None:
    body_lines = "\n".join(f"  if x == {i}: return {i}" for i in range(60))
    src = f"def big(x):\n  # noqa: C901\n  # pragma: no cover\n{body_lines}\n"
    _, funcs, _ = analyze_source(src, "sapphire/foo.py")
    self.assertEqual(len(funcs), 1)
    self.assertEqual(funcs[0].inline_comments, 0)
    self.assertGreaterEqual(funcs[0].lines, COMMENT_MIN_LOC)
    self.assertGreaterEqual(funcs[0].complexity, COMMENT_MIN_CC)

  def test_counts_real_why_comments_and_isinstance_nodes(self) -> None:
    branches = "\n".join(
      f"  if isinstance(n, N{i}Node): return {i}" for i in range(12)
    )
    src = f"def walk(n):\n  # Why: handle each AST form.\n{branches}\n"
    _, funcs, _ = analyze_source(src, "sapphire/foo.py")
    self.assertEqual(funcs[0].inline_comments, 1)
    self.assertEqual(funcs[0].isinstance_node_types, 12)

  def test_compare_catches_new_regressed_and_stale_entries(self) -> None:
    baseline = {
      "module_loc": {"sapphire/a.py": 1200, "sapphire/fixed.py": 1150},
      "function_loc": {},
      "undocumented_complex": ["sapphire/old.py:fn"],
      "mega_ast_walkers": {},
    }
    current = {
      "module_loc": {"sapphire/a.py": 1250, "sapphire/new.py": 1110},
      "function_loc": {},
      "undocumented_complex": ["sapphire/new.py:big"],
      "mega_ast_walkers": {},
      "unslotted_dataclasses": ["sapphire/a.py:Bad"],
    }
    failures = compare_against_baseline(current, baseline)
    joined = "\n".join(failures)
    self.assertIn("Dataclass missing slots=True: sapphire/a.py:Bad", joined)
    self.assertIn("Module LOC regressed for sapphire/a.py", joined)
    self.assertIn("New Module LOC violation: sapphire/new.py", joined)
    self.assertIn("Stale Module LOC baseline entry", joined)
    self.assertIn("New undocumented complex function", joined)
    self.assertIn("Stale undocumented_complex baseline entry", joined)

  def test_rust_loc_scanner_flags_oversized_and_skips_tests(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      self.assertEqual(collect_rust_loc_violations(root, limit=5), {})
      crate_dir = root / "compiler" / "demo"
      crate_dir.mkdir(parents=True)
      (crate_dir / "Cargo.toml").write_text(
        '[package]\nname = "demo"\n', encoding="utf-8"
      )
      (crate_dir / "small.rs").write_text("fn ok() {}\n", encoding="utf-8")
      (crate_dir / "big.rs").write_text("fn a() {}\n" * 6, encoding="utf-8")
      (crate_dir / "big_test.rs").write_text(
        "fn t() {}\n" * 10, encoding="utf-8"
      )
      target_dir = root / "compiler" / "target"
      target_dir.mkdir(parents=True)
      (target_dir / "generated.rs").write_text(
        "fn g() {}\n" * 10, encoding="utf-8"
      )
      violations = collect_rust_loc_violations(root, limit=5)
      self.assertEqual(violations, {"compiler/demo/big.rs": 6})

  def test_rust_runtime_safety_scanner_flags_violations(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      self.assertEqual(collect_rust_runtime_safety_violations(root), [])
      rt_dir = root / "compiler" / "sapphire-runtime"
      rt_dir.mkdir(parents=True)
      (rt_dir / "bad.rs").write_text(
        "fn f() {\n"
        "    let mut old_buf = vec![0_u8; 8];\n"
        "    assert!(true);\n"
        "    unsafe { desc.release_elem(old_buf.as_mut_ptr()); }\n"
        "}\n",
        encoding="utf-8",
      )
      (rt_dir / "panic.rs").write_text(
        "pub fn panic_with_str(m: &str) -> ! { panic!(\"{m}\"); }\n",
        encoding="utf-8",
      )
      (rt_dir / "bad_test.rs").write_text(
        "fn t() { assert!(true); unsafe { } }\n",
        encoding="utf-8",
      )
      violations = "\n".join(collect_rust_runtime_safety_violations(root))
      self.assertIn("bad.rs:3: use panic_with_str", violations)
      self.assertIn("bad.rs:4: unsafe block missing // SAFETY:", violations)
      self.assertIn("bad.rs:4: Vec<u8> `old_buf`", violations)
      self.assertNotIn("panic.rs", violations)
      self.assertNotIn("bad_test.rs", violations)

  def test_rust_compiler_hygiene_scanner_flags_violations(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      self.assertEqual(collect_rust_compiler_hygiene_violations(root), [])
      cg_dir = root / "compiler" / "sapphire-llvm" / "codegen"
      cg_dir.mkdir(parents=True)
      (cg_dir / "bad.rs").write_text(
        "#[allow(clippy::too_many_arguments)]\n"
        "fn emit(args: &[i32]) -> i32 {\n"
        "    // args[0] in a comment is fine\n"
        "    args[0]\n"
        "}\n",
        encoding="utf-8",
      )
      (cg_dir / "bad_test.rs").write_text(
        "#[allow(clippy::type_complexity)]\nfn t(args: &[i32]) { _ = args[0]; }\n",
        encoding="utf-8",
      )
      violations = "\n".join(collect_rust_compiler_hygiene_violations(root))
      self.assertIn("bad.rs:1: banned clippy suppression", violations)
      self.assertIn("bad.rs:4: unchecked `args[...]` indexing", violations)
      self.assertNotIn("bad.rs:3", violations)
      self.assertNotIn("bad_test.rs", violations)

  def test_production_test_import_scanner_flags_violations(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      self.assertEqual(collect_production_test_import_violations(root), [])
      tools_dir = root / "tools"
      tools_dir.mkdir(parents=True)
      (tools_dir / "bad.py").write_text(
        "import sapphire.mir.serializer_test\n"
        "from testing.e2e.native_e2e_test import helper\n"
        "from tools import foo_test\n",
        encoding="utf-8",
      )
      (tools_dir / "ok_test.py").write_text(
        "import sapphire.mir.serializer_test\n", encoding="utf-8"
      )
      violations = "\n".join(collect_production_test_import_violations(root))
      self.assertIn("bad.py:1", violations)
      self.assertIn("bad.py:2", violations)
      self.assertIn("bad.py:3", violations)
      self.assertNotIn("ok_test.py", violations)

  def test_codegen_hygiene_scanner_flags_violations(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      self.assertEqual(collect_codegen_hygiene_violations(root), [])
      cg_dir = root / "sapphire" / "code_gen"
      cg_dir.mkdir(parents=True)
      (cg_dir / "bad.py").write_text(
        "def f(pat, chunk):\n"
        "  # pat.sub('x', chunk) in comment is fine\n"
        "  return pat.sub('x', chunk)\n",
        encoding="utf-8",
      )
      (cg_dir / "intrinsics.py").write_text(
        'TPL = "(function(a) return a end)(1)"\n', encoding="utf-8"
      )
      (cg_dir / "bad_test.py").write_text(
        "def t(pat, chunk): return pat.sub('x', chunk)\n", encoding="utf-8"
      )
      violations = "\n".join(collect_codegen_hygiene_violations(root))
      self.assertIn("bad.py:3: regex `.sub(...)`", violations)
      self.assertIn("intrinsics.py:1: `(function(` IIFE template", violations)
      self.assertNotIn("bad.py:2", violations)
      self.assertNotIn("bad_test.py", violations)

  def test_layer_import_scanner_flags_upward_imports(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      self.assertEqual(collect_layer_import_violations(root), [])
      common_dir = root / "sapphire" / "common"
      sem_dir = root / "sapphire" / "semantics"
      common_dir.mkdir(parents=True)
      sem_dir.mkdir(parents=True)
      (common_dir / "bad.py").write_text(
        "from sapphire.semantics.symbol_table import Type\n", encoding="utf-8"
      )
      (sem_dir / "bad.py").write_text(
        "import sapphire.code_gen.intrinsics\n", encoding="utf-8"
      )
      (sem_dir / "ok.py").write_text(
        "from sapphire.common.builtins import BUILTIN_MODULES\n",
        encoding="utf-8",
      )
      (sem_dir / "ok_test.py").write_text(
        "import sapphire.code_gen.intrinsics\n", encoding="utf-8"
      )
      violations = "\n".join(collect_layer_import_violations(root))
      self.assertIn("sapphire/common/bad.py:1", violations)
      self.assertIn("sapphire/semantics/bad.py:1", violations)
      self.assertNotIn("ok.py", violations)
      self.assertNotIn("ok_test.py", violations)

  def test_trapped_future_import_scanner_flags_docstring_import(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      self.assertEqual(collect_trapped_future_import_violations(root), [])
      sem_dir = root / "sapphire" / "semantics"
      sem_dir.mkdir(parents=True)
      (sem_dir / "trapped.py").write_text(
        '"""Module doc.\nfrom __future__ import annotations\n"""\n',
        encoding="utf-8",
      )
      (sem_dir / "clean.py").write_text(
        '"""Module doc."""\nfrom __future__ import annotations\n',
        encoding="utf-8",
      )
      violations = "\n".join(collect_trapped_future_import_violations(root))
      self.assertIn("trapped.py:1", violations)
      self.assertNotIn("clean.py", violations)

  def test_mixin_type_checking_scanner_flags_oversized_stub_block(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      self.assertEqual(collect_mixin_type_checking_violations(root), [])
      mir_dir = root / "sapphire" / "mir"
      mir_dir.mkdir(parents=True)
      stubs = "\n".join(f"    def m{i}(self) -> None: ..." for i in range(42))
      (mir_dir / "big.py").write_text(
        f"class BigMixin:\n  if TYPE_CHECKING:\n{stubs}\n",
        encoding="utf-8",
      )
      (mir_dir / "small.py").write_text(
        "class SmallMixin:\n  if TYPE_CHECKING:\n    x: int\n",
        encoding="utf-8",
      )
      violations = "\n".join(collect_mixin_type_checking_violations(root))
      self.assertIn("sapphire/mir/big.py:2", violations)
      self.assertNotIn("small.py", violations)

  def test_mir_error_phase_scanner_flags_stale_phase_literals(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      self.assertEqual(collect_mir_error_phase_violations(root), [])
      mir_dir = root / "sapphire" / "mir"
      mir_dir.mkdir(parents=True)
      (mir_dir / "bad.py").write_text(
        "def f(self):\n"
        '  raise self._error("Not supported in Phase 4A", None)\n'
        '  raise MirLoweringError("Unsupported in Phase 6B")\n',
        encoding="utf-8",
      )
      (mir_dir / "ok.py").write_text(
        'def f(self):\n  raise self._error("Not supported in MIR lowering", None)\n',
        encoding="utf-8",
      )
      violations = "\n".join(collect_mir_error_phase_violations(root))
      self.assertIn("bad.py:2", violations)
      self.assertIn("bad.py:3", violations)
      self.assertNotIn("ok.py", violations)

  def test_opaque_ticket_id_scanner_flags_comments_and_docstrings(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      self.assertEqual(collect_opaque_ticket_id_violations(root), [])
      sem_dir = root / "sapphire" / "semantics"
      sem_dir.mkdir(parents=True)
      (sem_dir / "bad.py").write_text(
        '"""Handles edge case (SEM-4)."""\n'
        "# Workaround for FP-12.\n"
        "x = 1\n",
        encoding="utf-8",
      )
      (sem_dir / "ok.py").write_text(
        '"""Self-contained explanation."""\n'
        "# Explains the invariant directly.\n"
        "x = 1\n",
        encoding="utf-8",
      )
      violations = "\n".join(collect_opaque_ticket_id_violations(root))
      self.assertIn("bad.py:1: opaque ticket ID in docstring", violations)
      self.assertIn("bad.py:2: opaque ticket ID in comment", violations)
      self.assertNotIn("ok.py", violations)

  def test_class_mixin_count_scanner_flags_excess_bases(self) -> None:
    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      self.assertEqual(collect_class_mixin_count_violations(root), [])
      sem_dir = root / "sapphire" / "semantics"
      sem_dir.mkdir(parents=True)
      (sem_dir / "god.py").write_text(
        "class TooMany(A, B, C, D, E, F, G):\n  pass\n"
        "class Fine(A, B, C):\n  pass\n",
        encoding="utf-8",
      )
      violations = "\n".join(collect_class_mixin_count_violations(root))
      self.assertIn("sapphire/semantics/god.py:TooMany", violations)
      self.assertNotIn("Fine", violations)


if __name__ == "__main__":
  if "--update-baseline" in sys.argv:
    snapshot = collect_repo_violations(_REPO_ROOT)
    snapshot.pop("unslotted_dataclasses", None)
    _BASELINE_PATH.write_text(
      json.dumps(snapshot, indent=2) + "\n", encoding="utf-8"
    )
    print(f"Wrote {_BASELINE_PATH}")
    sys.exit(0)
  unittest.main()
