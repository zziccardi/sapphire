"""Module import resolution, caching, and transitive error propagation.

Extracted from `sapphire/semantics/declaration_pass.py`.
"""

from __future__ import annotations

import copy
import hashlib
import os
from dataclasses import dataclass
from dataclasses import fields as dataclass_fields
from pathlib import Path
from typing import Any, ClassVar, NamedTuple

try:
  from pygls.uris import from_fs_path
except ImportError:

  def from_fs_path(path: str) -> str | None:
    return Path(path).resolve().as_uri()


from sapphire.common.builtins import is_builtin_module
from sapphire.common.diagnostics import Diagnostic, format_diagnostic
from sapphire.common.errors import SapphireSyntaxError, SemanticError
from sapphire.parser.ast import (
  ASTNode,
  ProgramNode,
)
from sapphire.parser.ast_builder import ASTBuilder
from sapphire.parser.error_listener import CustomErrorListener
from sapphire.parser.parse_utils import parse_source
from sapphire.semantics.module_resolver import resolve_module_path
from sapphire.semantics.semantic_context import TypeCheckerProtocol
from sapphire.semantics.symbol_table import (
  EnumType,
  FunctionType,
  ModuleSymbol,
  ModuleType,
  StructType,
  Symbol,
  TraitType,
  VariableSymbol,
)


class _CheckedModuleSession(NamedTuple):
  """Checked session tuple preserving `(ast, source, sub_checker)` unpacking."""

  ast: ProgramNode
  source: str
  checker: Any


class _CheckedImportResult(NamedTuple):
  """Per-compilation checked import result shared across diamond imports."""

  exports: dict[str, Any]
  errors: list[str]
  dep_stats: dict[str, tuple[int, int]]
  hit_cycle: bool
  has_generic_dep: bool


@dataclass(slots=True)
class _ModuleCacheEntry:
  """On-disk mtime/size cache entry for a clean, cycle-free checked module."""

  mtime: int
  file_size: int
  exports: dict[str, Any]
  dep_stats: dict[str, tuple[int, int]]


@dataclass(slots=True)
class _OverrideCacheEntry:
  """Content-hashed cache entry for an open-buffer overridden module graph."""

  fingerprint: tuple[Any, ...]
  dep_fingerprints: dict[str, tuple[Any, ...]]
  exports: dict[str, Any]
  dep_stats: dict[str, tuple[int, int]]


@dataclass(slots=True)
class _ParsedAstEntry:
  """Cached unmutated parsed AST template keyed by blake2b content digest."""

  digest: bytes
  ast: ProgramNode


class ImportLoaderMixin:
  """Loads, caches, and validates imported Sapphire modules."""

  _MAX_PARSED_AST_CACHE: ClassVar[int] = 256
  _MAX_OVERRIDE_CACHE: ClassVar[int] = 128

  # Cache of clean, cycle-free parsed and typechecked modules on disk.
  _module_cache: ClassVar[dict[str, _ModuleCacheEntry]] = {}
  # Companion cache preserving the exact `(ast, source, sub_checker)` session
  # referenced by exported `StructType`/`TraitType` AST nodes so repeated MIR
  # lowerings never re-parse a mismatched AST copy with divergent node `id()`s.
  _session_cache: ClassVar[dict[str, _CheckedModuleSession]] = {}
  # Clean, unmutated parsed AST templates so generic-exporting modules skip
  # ANTLR lex/parse/ASTBuilder while still isolating per-caller monomorphization
  # via `copy.deepcopy`.
  _parsed_ast_cache: ClassVar[dict[str, _ParsedAstEntry]] = {}
  # Content-hash cache for imports involving open-buffer `source_overrides` so
  # unchanged open tabs in the LSP avoid full re-checks without polluting the
  # on-disk `_module_cache`.
  _override_module_cache: ClassVar[dict[str, _OverrideCacheEntry]] = {}
  _override_session_cache: ClassVar[dict[str, _CheckedModuleSession]] = {}

  @classmethod
  def clear_cache(cls) -> None:
    """Clears all cached imported module declarations, ASTs, and sessions."""
    cls._module_cache.clear()
    cls._session_cache.clear()
    cls._parsed_ast_cache.clear()
    cls._override_module_cache.clear()
    cls._override_session_cache.clear()

  @staticmethod
  def _content_digest(text: str) -> bytes:
    """Returns a fast 16-byte blake2b digest of *text*."""
    return hashlib.blake2b(text.encode("utf-8"), digest_size=16).digest()

  @classmethod
  def _effective_fingerprint(
    cls,
    path: str,
    source_overrides: dict[str, str] | None,
    mtime: int | None = None,
    fsize: int | None = None,
  ) -> tuple[Any, ...] | None:
    """Returns a cache fingerprint for *path* honoring open-buffer overrides."""
    override_code = cls._lookup_source_override(source_overrides, path)
    if override_code is not None:
      return ("override", cls._content_digest(override_code))
    if mtime is None or fsize is None:
      try:
        st = Path(path).stat()
        mtime, fsize = st.st_mtime_ns, st.st_size
      except OSError:
        return None
    return ("disk", mtime, fsize)

  @classmethod
  def _restore_cached_sessions(
    cls,
    checker: Any,
    mod_file_path: str,
    dep_stats: dict[str, Any],
    *,
    prefer_override: bool = False,
  ) -> None:
    """Populates `checker._imported_module_sessions` from session caches."""
    primary = (
      cls._override_session_cache if prefer_override else cls._session_cache
    )
    fallback = cls._session_cache if prefer_override else None
    cached = primary.get(mod_file_path) or (
      fallback.get(mod_file_path) if fallback is not None else None
    )
    if cached is not None:
      checker._imported_module_sessions.setdefault(mod_file_path, cached)
    for dep_path in dep_stats:
      dep_session = primary.get(dep_path) or (
        fallback.get(dep_path) if fallback is not None else None
      )
      if dep_session is not None:
        checker._imported_module_sessions.setdefault(dep_path, dep_session)

  @classmethod
  def _store_cached_sessions(
    cls,
    checker: Any,
    mod_file_path: str,
    dep_stats: dict[str, Any],
    *,
    target_cache: dict[str, _CheckedModuleSession] | None = None,
  ) -> None:
    """Records checked sessions alongside module cache entries."""
    dest = cls._session_cache if target_cache is None else target_cache
    sessions = checker._imported_module_sessions
    if mod_file_path in sessions:
      dest[mod_file_path] = _CheckedModuleSession(*sessions[mod_file_path])
    for dep_path in dep_stats:
      if dep_path in sessions:
        dest[dep_path] = _CheckedModuleSession(*sessions[dep_path])

  @classmethod
  def _try_disk_cache_hit(
    cls,
    checker: TypeCheckerProtocol,
    mod_file_path: str,
    mod_sym: ModuleSymbol,
    is_std_testing: bool,
    source_overrides: dict[str, str] | None,
    has_overrides: bool,
    mtime: int | None,
    fsize: int | None,
    resolved_dep_stats: dict[str, tuple[int, int]],
  ) -> bool:
    """Attempts an mtime/size cache hit against the on-disk `_module_cache`."""
    cached_entry = cls._module_cache.get(mod_file_path)
    if cached_entry is None:
      return False
    cache_blocked_by_override = bool(
      has_overrides
      and source_overrides
      and (
        cls._has_source_override(source_overrides, mod_file_path)
        or any(
          cls._has_source_override(source_overrides, dep_path)
          for dep_path in cached_entry.dep_stats
        )
      )
    )
    if (
      not cache_blocked_by_override
      and mtime is not None
      and fsize is not None
      and cls._is_cache_entry_valid(cached_entry, mtime, fsize)
      and not cls._exports_have_generic_struct(cached_entry.exports)
    ):
      mod_sym.exports.update(cached_entry.exports)
      resolved_dep_stats[mod_file_path] = (mtime, fsize)
      resolved_dep_stats.update(cached_entry.dep_stats)
      cls._restore_cached_sessions(
        checker, mod_file_path, cached_entry.dep_stats
      )
      if is_std_testing:
        mod_sym.exports["TestCase"] = checker.symbol_table.testcase_trait
      return True
    if not cache_blocked_by_override:
      cls._module_cache.pop(mod_file_path, None)
      cls._session_cache.pop(mod_file_path, None)
    return False

  @classmethod
  def _try_override_cache_hit(
    cls,
    checker: TypeCheckerProtocol,
    mod_file_path: str,
    mod_sym: ModuleSymbol,
    is_std_testing: bool,
    source_overrides: dict[str, str] | None,
    mtime: int | None,
    fsize: int | None,
    resolved_dep_stats: dict[str, tuple[int, int]],
  ) -> bool:
    """Attempts a content-hash cache hit for an open-buffer module graph."""
    cached = cls._override_module_cache.get(mod_file_path)
    if cached is None:
      return False
    cur_fp = cls._effective_fingerprint(
      mod_file_path, source_overrides, mtime, fsize
    )
    if (
      cur_fp is None
      or cur_fp != cached.fingerprint
      or cls._exports_have_generic_struct(cached.exports)
      or any(
        cls._effective_fingerprint(dep_path, source_overrides) != exp_fp
        for dep_path, exp_fp in cached.dep_fingerprints.items()
      )
    ):
      cls._override_module_cache.pop(mod_file_path, None)
      cls._override_session_cache.pop(mod_file_path, None)
      return False

    mod_sym.exports.update(cached.exports)
    if mtime is not None and fsize is not None:
      resolved_dep_stats[mod_file_path] = (mtime, fsize)
    resolved_dep_stats.update(cached.dep_stats)
    cls._restore_cached_sessions(
      checker, mod_file_path, cached.dep_stats, prefer_override=True
    )
    if is_std_testing:
      mod_sym.exports["TestCase"] = checker.symbol_table.testcase_trait
    return True

  @classmethod
  def _store_override_cache(
    cls,
    checker: TypeCheckerProtocol,
    mod_file_path: str,
    source_overrides: dict[str, str] | None,
    mtime: int | None,
    fsize: int | None,
    computed_exports: dict[str, Any],
    sub_deps: dict[str, tuple[int, int]],
  ) -> None:
    """Stores a clean open-buffer module result keyed by fingerprints."""
    self_fp = cls._effective_fingerprint(
      mod_file_path, source_overrides, mtime, fsize
    )
    if self_fp is None:
      return
    dep_fps: dict[str, tuple[Any, ...]] = {}
    for dep_path in sub_deps:
      dep_fp = cls._effective_fingerprint(dep_path, source_overrides)
      if dep_fp is None:
        return
      dep_fps[dep_path] = dep_fp
    if (
      mod_file_path not in cls._override_module_cache
      and len(cls._override_module_cache) >= cls._MAX_OVERRIDE_CACHE
    ):
      oldest = next(iter(cls._override_module_cache))
      cls._override_module_cache.pop(oldest, None)
      cls._override_session_cache.pop(oldest, None)
    cls._override_module_cache[mod_file_path] = _OverrideCacheEntry(
      fingerprint=self_fp,
      dep_fingerprints=dep_fps,
      exports=dict(computed_exports),
      dep_stats=dict(sub_deps),
    )
    cls._store_cached_sessions(
      checker,
      mod_file_path,
      sub_deps,
      target_cache=cls._override_session_cache,
    )

  @classmethod
  def _maybe_cache_imported_module(
    cls,
    checker: TypeCheckerProtocol,
    mod_file_path: str,
    mtime: int | None,
    fsize: int | None,
    computed_exports: dict[str, Any],
    mod_errors: list[str],
    sub_deps: dict[str, tuple[int, int]],
    sub_hit_cycle: bool,
    sub_has_generic_dep: bool,
    source_overrides: dict[str, str] | None,
  ) -> None:
    """Caches clean, cycle-free non-generic modules (on-disk or open-buffer)."""
    # Modules exporting generics—or transitively depending on one—must bypass
    # `_module_cache` and `_session_cache` because cross-module
    # monomorphization mutates the defining module's live AST/context. Caching
    # a dependent module would leak the mutated dependency into `_session_cache`
    # and skip replaying its monomorphizations onto fresh sessions in later
    # compilations. `_parsed_ast_cache` still skips ANTLR parsing for them.
    if (
      mod_errors
      or sub_hit_cycle
      or sub_has_generic_dep
      or cls._exports_have_generic_struct(computed_exports)
    ):
      return
    used_override = bool(
      source_overrides
      and (
        cls._has_source_override(source_overrides, mod_file_path)
        or any(
          cls._has_source_override(source_overrides, dep_path)
          for dep_path in sub_deps
        )
      )
    )
    if used_override:
      cls._store_override_cache(
        checker,
        mod_file_path,
        source_overrides,
        mtime,
        fsize,
        computed_exports,
        sub_deps,
      )
      return
    if mtime is not None and fsize is not None:
      cls._module_cache[mod_file_path] = _ModuleCacheEntry(
        mtime=mtime,
        file_size=fsize,
        exports=dict(computed_exports),
        dep_stats=dict(sub_deps),
      )
      cls._store_cached_sessions(checker, mod_file_path, sub_deps)

  @staticmethod
  def _is_cache_entry_valid(
    cached_entry: _ModuleCacheEntry | None,
    mtime: int | None,
    fsize: int | None,
  ) -> bool:
    """Returns True if a cached module and all transitive deps match disk."""
    if (
      cached_entry is None
      or mtime is None
      or fsize is None
      or cached_entry.mtime != mtime
      or cached_entry.file_size != fsize
    ):
      return False
    for dep_path, (dep_mtime, dep_fsize) in cached_entry.dep_stats.items():
      try:
        dep_stat = Path(dep_path).stat()
      except OSError:
        return False
      if dep_stat.st_mtime_ns != dep_mtime or dep_stat.st_size != dep_fsize:
        return False
    return True

  @staticmethod
  def _propagate_import_errors(
    checker: Any,
    imp: Any,
    mod_errors: list[str],
    reported_errors: set[str],
    mod_diagnostics: list[Diagnostic] | None = None,
  ) -> None:
    """Propagates imported module diagnostics to the importing checker."""
    if not mod_errors and not mod_diagnostics:
      return
    if checker.lsp_errors is not None:
      reported_sites = checker._reported_lsp_import_sites
      site_key = (
        imp.path,
        imp.start_line,
        imp.start_column,
      )
      if site_key not in reported_sites:
        reported_sites.add(site_key)
        checker.error(
          f"Imported module '{imp.path}' contains syntax or semantic errors.",
          node=imp,
        )
      return

    for err in mod_errors:
      if err not in reported_errors:
        reported_errors.add(err)
        checker.errors.append(err)

    if mod_diagnostics:
      existing_diag_keys = {
        (
          str(Path(d.file_path).resolve()) if d.file_path else None,
          d.line,
          d.column,
          d.code,
          d.message,
        )
        for d in checker.diagnostics
      }
      for diag in mod_diagnostics:
        key = (
          str(Path(diag.file_path).resolve()) if diag.file_path else None,
          diag.line,
          diag.column,
          diag.code,
          diag.message,
        )
        if key not in existing_diag_keys:
          existing_diag_keys.add(key)
          checker.diagnostics.append(diag)

  @staticmethod
  def _mark_file_uri(node: Any, mod_file_uri: str) -> None:
    """Tags AST nodes recursively with their defining file URI."""
    if not isinstance(node, ASTNode):
      return
    node.file_uri = mod_file_uri
    for f in dataclass_fields(node):
      val = getattr(node, f.name)
      if isinstance(val, list):
        for item in val:
          if isinstance(item, ASTNode):
            ImportLoaderMixin._mark_file_uri(item, mod_file_uri)
      elif isinstance(val, ASTNode):
        ImportLoaderMixin._mark_file_uri(val, mod_file_uri)

  @staticmethod
  def _extract_module_exports(
    sub_checker: Any, sub_ast: Any, mod_sym: ModuleSymbol
  ) -> dict[str, Any]:
    """Collects explicitly exported symbols and types from an imported module.

    Modules are strictly private-by-default: a module without an ``export``
    manifest exports nothing. Mutable module-level ``var`` globals (other than
    ``@extern`` bindings) are never exported or re-exported.
    """
    computed_exports: dict[str, Any] = {}
    if not sub_ast.export_block:
      return computed_exports
    defining_mod = mod_sym.file_path or mod_sym.module_path
    for spec in sub_ast.export_block.specifiers:
      export_name = spec.alias or spec.symbol
      if export_name in computed_exports:
        continue
      if spec.module_prefix:
        prefix_sym = sub_checker.symbol_table.lookup(spec.module_prefix)
        if isinstance(prefix_sym, ModuleSymbol):
          exp = prefix_sym.lookup_export(spec.symbol)
          if exp and not (
            isinstance(exp, VariableSymbol)
            and exp.is_mutable
            and not exp.is_extern
          ):
            computed_exports[export_name] = exp
      else:
        exp = sub_checker.symbol_table.lookup(
          spec.symbol
        ) or sub_checker.symbol_table.lookup_type(spec.symbol)
        if exp:
          if isinstance(exp, ModuleSymbol):
            continue
          if (
            isinstance(exp, VariableSymbol)
            and exp.is_mutable
            and not exp.is_extern
          ):
            continue
          if isinstance(exp, StructType):
            exp.is_imported = True
            if not exp.defining_module or exp.defining_module == "__main__":
              exp.defining_module = defining_mod
          elif isinstance(exp, (TraitType, EnumType)):
            if not exp.defining_module or exp.defining_module == "__main__":
              exp.defining_module = defining_mod
          elif isinstance(exp, Symbol):
            if isinstance(exp.symbol_type, StructType):
              exp.symbol_type.is_imported = True
              if (
                not exp.symbol_type.defining_module
                or exp.symbol_type.defining_module == "__main__"
              ):
                exp.symbol_type.defining_module = defining_mod
            elif isinstance(exp.symbol_type, (TraitType, EnumType)) and (
              not exp.symbol_type.defining_module
              or exp.symbol_type.defining_module == "__main__"
            ):
              exp.symbol_type.defining_module = defining_mod
          computed_exports[export_name] = exp
    return computed_exports

  @classmethod
  def _get_or_parse_ast(
    cls, target_file: str, mod_file_path: str, sub_code: str
  ) -> tuple[ProgramNode | None, list[str], list[Diagnostic]]:
    """Returns a fresh AST for *sub_code*, reusing cached parsed templates."""
    digest = cls._content_digest(sub_code)
    cached = cls._parsed_ast_cache.get(mod_file_path)
    if cached is not None and cached.digest == digest:
      # Deep-copy the cached template so per-caller monomorphization never
      # mutates shared AST declarations across compilations.
      return copy.deepcopy(cached.ast), [], []

    err_listener = CustomErrorListener(
      file_path=target_file, source_content=sub_code, quiet=True
    )
    sub_tree = parse_source(sub_code, error_listener=err_listener).tree
    mod_errors: list[str] = list(err_listener.error_messages)
    mod_diagnostics: list[Diagnostic] = [
      d for d in err_listener.diagnostics if d.severity != "warning"
    ]
    if err_listener.errors != 0:
      return None, mod_errors, mod_diagnostics

    sub_ast: ProgramNode | None = None
    try:
      built = ASTBuilder().visit(sub_tree)
      if isinstance(built, ProgramNode):
        sub_ast = built
    except (SapphireSyntaxError, SyntaxError) as syn_err:
      err_msg = (
        syn_err.message
        if isinstance(syn_err, SapphireSyntaxError)
        else str(syn_err)
      )
      err_line = (
        syn_err.line if isinstance(syn_err, SapphireSyntaxError) else None
      )
      err_col = (
        syn_err.column if isinstance(syn_err, SapphireSyntaxError) else None
      )
      mod_diagnostics.append(
        Diagnostic(
          severity="error",
          code="E_SYNTAX",
          message=err_msg,
          file_path=target_file,
          line=err_line,
          column=err_col,
        )
      )
      mod_errors.append(
        format_diagnostic(
          error_type="Syntax Error",
          message=err_msg,
          file_path=target_file,
          line=err_line,
          column=err_col,
          source_content=sub_code,
          code="E_SYNTAX",
        )
      )
      return None, mod_errors, mod_diagnostics

    if sub_ast is not None:
      mod_uri = from_fs_path(mod_file_path)
      if mod_uri:
        cls._mark_file_uri(sub_ast, mod_uri)
      if (
        mod_file_path not in cls._parsed_ast_cache
        and len(cls._parsed_ast_cache) >= cls._MAX_PARSED_AST_CACHE
      ):
        oldest = next(iter(cls._parsed_ast_cache))
        cls._parsed_ast_cache.pop(oldest, None)
      cls._parsed_ast_cache[mod_file_path] = _ParsedAstEntry(
        digest=digest, ast=copy.deepcopy(sub_ast)
      )
    return sub_ast, mod_errors, mod_diagnostics

  @staticmethod
  def _parse_and_check_imported_module(
    target_file: str,
    mod_file_path: str,
    sub_code: str,
    mod_sym: ModuleSymbol,
    checked_results: dict[str, Any],
    active_stack: set[str],
    module_sessions: dict[str, tuple[Any, str, Any]] | None = None,
    checked_diagnostics: dict[str, list[Diagnostic]] | None = None,
    source_overrides: dict[str, str] | None = None,
  ) -> _CheckedImportResult:
    """Parses and type-checks *target_file*, returning exports, errors, deps,
    cycle flag, and whether the module exports or depends on generics.
    """
    sub_ast, mod_errors, mod_diagnostics = ImportLoaderMixin._get_or_parse_ast(
      target_file, mod_file_path, sub_code
    )
    computed_exports: dict[str, Any] = {}
    sub_deps: dict[str, tuple[int, int]] = {}
    sub_hit_cycle = False
    sub_has_generic_dep = False

    if sub_ast is not None:
      from sapphire.semantics.type_checker import TypeChecker

      sub_checker: Any = TypeChecker(
        source_file_path=target_file,
        source_content=sub_code,
        source_overrides=source_overrides,
      )
      sub_checker._checked_import_results = checked_results
      sub_checker._active_import_stack = active_stack
      if checked_diagnostics is not None:
        sub_checker._checked_import_diagnostics = checked_diagnostics
      if module_sessions is not None:
        sub_checker._imported_module_sessions = module_sessions

      active_stack.add(mod_file_path)
      try:
        sub_checker.check(sub_ast)
      except SemanticError as sem_err:
        if not sub_checker.errors and str(sem_err):
          mod_errors.append(str(sem_err))
      finally:
        active_stack.discard(mod_file_path)

      for err in sub_checker.errors:
        if err not in mod_errors:
          mod_errors.append(err)
      mod_diagnostics.extend(
        diag for diag in sub_checker.diagnostics if diag.severity != "warning"
      )
      sub_deps = dict(sub_checker._resolved_dep_stats)
      sub_hit_cycle = bool(sub_checker._hit_import_cycle)
      computed_exports = ImportLoaderMixin._extract_module_exports(
        sub_checker, sub_ast, mod_sym
      )
      sub_has_generic_dep = bool(
        sub_checker._depends_on_generic_module
        or ImportLoaderMixin._exports_have_generic_struct(computed_exports)
      )
      if module_sessions is not None and not mod_errors:
        module_sessions[mod_file_path] = (sub_ast, sub_code, sub_checker)

    if checked_diagnostics is not None:
      checked_diagnostics[mod_file_path] = mod_diagnostics

    return _CheckedImportResult(
      exports=computed_exports,
      errors=mod_errors,
      dep_stats=sub_deps,
      hit_cycle=sub_hit_cycle,
      has_generic_dep=sub_has_generic_dep,
    )

  @staticmethod
  def _exports_have_generic_struct(exports: dict[str, Any]) -> bool:
    """Returns True if any exported symbol/type is a generic struct, trait, or
    function whose cross-module monomorphization requires a live imported
    module session (`_imported_module_sessions`).
    """
    for exp in exports.values():
      if isinstance(exp, (StructType, TraitType, FunctionType)) and getattr(
        exp, "type_params", None
      ):
        return True
      if isinstance(exp, Symbol):
        if getattr(exp, "type_params", None):
          return True
        sym_t = exp.symbol_type
        if isinstance(sym_t, (StructType, TraitType, FunctionType)) and getattr(
          sym_t, "type_params", None
        ):
          return True
    return False

  @staticmethod
  def _lookup_source_override(
    source_overrides: dict[str, str] | None, path: str
  ) -> str | None:
    """Looks up an open-buffer source override by abspath or realpath."""
    if not isinstance(source_overrides, dict) or not source_overrides:
      return None
    if path in source_overrides:
      return source_overrides[path]
    return source_overrides.get(os.path.realpath(path))

  @staticmethod
  def _has_source_override(
    source_overrides: dict[str, str] | None, path: str
  ) -> bool:
    """Returns True if *path* (or its realpath) has an open-buffer override."""
    return (
      ImportLoaderMixin._lookup_source_override(source_overrides, path)
      is not None
    )

  @staticmethod
  def _apply_checked_import_result(
    checker: Any,
    imp: Any,
    mod_file_path: str,
    mod_sym: ModuleSymbol,
    is_std_testing: bool,
    mtime: int | None,
    fsize: int | None,
    result: _CheckedImportResult,
    resolved_dep_stats: dict[str, tuple[int, int]],
    reported_errors: set[str],
    checked_diagnostics: dict[str, list[Diagnostic]] | None,
  ) -> None:
    """Applies a checked import result to *mod_sym* and *checker*."""
    mod_sym.exports.update(result.exports)
    if not result.exports and any(
      "Syntax Error" in e or "[E_SYNTAX]" in e for e in result.errors
    ):
      mod_sym.has_parse_error = True
    if is_std_testing:
      mod_sym.exports["TestCase"] = checker.symbol_table.testcase_trait
    if mtime is not None and fsize is not None:
      resolved_dep_stats[mod_file_path] = (mtime, fsize)
      resolved_dep_stats.update(result.dep_stats)
    if result.hit_cycle:
      checker._hit_import_cycle = True
    if result.has_generic_dep:
      checker._depends_on_generic_module = True
    ImportLoaderMixin._propagate_import_errors(
      checker,
      imp,
      result.errors,
      reported_errors,
      mod_diagnostics=(
        checked_diagnostics.get(mod_file_path)
        if checked_diagnostics is not None
        else None
      ),
    )

  @staticmethod
  def _check_imported_file(
    checker: Any,
    imp: Any,
    target_file: str,
    mod_sym: ModuleSymbol,
    is_builtin: bool,
    checked_results: dict[str, Any],
    active_stack: set[str],
    reported_errors: set[str],
    resolved_dep_stats: dict[str, tuple[int, int]],
    checked_diagnostics: dict[str, list[Diagnostic]] | None = None,
  ) -> None:
    """Parses, typechecks, caches, and extracts exports for *target_file*."""
    mod_file_path = str(Path(target_file).resolve())
    mod_sym.file_path = mod_file_path
    is_std_testing = imp.path in (
      "std.testing",
      "lib.std.testing",
    ) or imp.path.startswith(("std.testing.", "lib.std.testing."))

    # 1. Detect and break recursive/self import cycles before cache lookups.
    if mod_file_path in active_stack:
      checker._hit_import_cycle = True
      abs_src = (
        str(Path(checker.source_file_path).resolve())
        if checker.source_file_path
        else None
      )
      if abs_src and mod_file_path == abs_src:
        cycle_msg = (
          f"Circular import detected: module '{imp.path}' cannot import itself."
        )
      else:
        cycle_msg = f"Circular import detected involving module '{imp.path}'."
      checker.error(
        cycle_msg,
        node=imp,
        code="E_INVALID_MODULE",
      )
      if is_std_testing:
        mod_sym.exports["TestCase"] = checker.symbol_table.testcase_trait
      return

    source_overrides: dict[str, str] | None = getattr(
      checker, "source_overrides", None
    )
    override_code = ImportLoaderMixin._lookup_source_override(
      source_overrides, mod_file_path
    )
    has_overrides = bool(source_overrides)

    try:
      stat_res = Path(mod_file_path).stat()
      mtime: int | None = stat_res.st_mtime_ns
      fsize: int | None = stat_res.st_size
    except OSError:
      mtime = None
      fsize = None

    # 2. Reuse global on-disk module cache (or content-hash override cache).
    if ImportLoaderMixin._try_disk_cache_hit(
      checker,
      mod_file_path,
      mod_sym,
      is_std_testing,
      source_overrides,
      has_overrides,
      mtime,
      fsize,
      resolved_dep_stats,
    ):
      return
    if has_overrides and ImportLoaderMixin._try_override_cache_hit(
      checker,
      mod_file_path,
      mod_sym,
      is_std_testing,
      source_overrides,
      mtime,
      fsize,
      resolved_dep_stats,
    ):
      return

    # 3. Reuse per-compilation result if already checked in this session.
    if mod_file_path in checked_results:
      ImportLoaderMixin._apply_checked_import_result(
        checker,
        imp,
        mod_file_path,
        mod_sym,
        is_std_testing,
        mtime,
        fsize,
        checked_results[mod_file_path],
        resolved_dep_stats,
        reported_errors,
        checked_diagnostics,
      )
      return

    if override_code is not None:
      sub_code = override_code
    else:
      try:
        with Path(target_file).open(encoding="utf-8") as f:
          sub_code = f.read()
      except OSError as os_err:
        checker.error(
          f"Failed to read imported module '{imp.path}': {os_err}",
          node=imp,
        )
        return

    result = ImportLoaderMixin._parse_and_check_imported_module(
      target_file,
      mod_file_path,
      sub_code,
      mod_sym,
      checked_results,
      active_stack,
      module_sessions=checker._imported_module_sessions,
      checked_diagnostics=checked_diagnostics,
      source_overrides=source_overrides,
    )

    checked_results[mod_file_path] = _CheckedImportResult(
      exports=dict(result.exports),
      errors=list(result.errors),
      dep_stats=dict(result.dep_stats),
      hit_cycle=result.hit_cycle,
      has_generic_dep=result.has_generic_dep,
    )
    if (mtime is not None and fsize is not None) or has_overrides:
      ImportLoaderMixin._maybe_cache_imported_module(
        checker,
        mod_file_path,
        mtime,
        fsize,
        result.exports,
        result.errors,
        result.dep_stats,
        result.hit_cycle,
        result.has_generic_dep,
        source_overrides,
      )

    ImportLoaderMixin._apply_checked_import_result(
      checker,
      imp,
      mod_file_path,
      mod_sym,
      is_std_testing,
      mtime,
      fsize,
      result,
      resolved_dep_stats,
      reported_errors,
      checked_diagnostics,
    )

  @staticmethod
  def declare_imports(checker: Any, program: ProgramNode) -> None:
    """Pass 0: Register imported module symbols."""
    checked_results = checker._checked_import_results
    checked_diagnostics: dict[str, list[Diagnostic]] | None = getattr(
      checker, "_checked_import_diagnostics", None
    )
    if checked_diagnostics is None:
      checked_diagnostics = {}
      checker._checked_import_diagnostics = checked_diagnostics
    active_stack = checker._active_import_stack
    reported_errors = checker._reported_import_errors
    resolved_dep_stats = checker._resolved_dep_stats

    src_path = checker.source_file_path
    abs_src_path = str(Path(src_path).resolve()) if src_path else None
    added_self = False
    if abs_src_path and abs_src_path not in active_stack:
      active_stack.add(abs_src_path)
      added_self = True

    seen_import_names: dict[str, str] = {}
    try:
      for imp in program.imports:
        module_name = imp.alias or imp.path.split(".")[-1]

        # Resolve imported module file path on disk
        target_file = resolve_module_path(
          imp.path, source_file_path=checker.source_file_path
        )
        is_builtin = is_builtin_module(imp.path)

        if module_name in seen_import_names:
          if seen_import_names[module_name] != imp.path:
            checker.error(
              f"Duplicate imported module name '{module_name}' "
              f"(already imported from '{seen_import_names[module_name]}'); "
              f"use an 'as' alias for '{imp.path}'.",
              node=imp,
            )
            if not target_file and not is_builtin:
              checker.error(
                f"Cannot resolve imported module '{imp.path}'. "
                "Module file not found.",
                node=imp,
              )
          continue
        seen_import_names[module_name] = imp.path

        existing = checker.symbol_table.lookup_current_scope(module_name)
        existing_type = checker.symbol_table.lookup_type(module_name)
        is_predefined = existing is not None and isinstance(
          existing, ModuleSymbol
        )
        if not is_predefined:
          if existing is not None or existing_type is not None:
            checker.error(
              f"Redefinition of identifier '{module_name}': conflicts with "
              "existing symbol or built-in type.",
              node=imp,
              code="E_DUPLICATE_SYMBOL",
            )
            continue
          mod_sym = ModuleSymbol(module_name, imp.path, ast_decl=imp)
          checker.symbol_table.define(module_name, mod_sym)
          checker.symbol_table.define_type(module_name, ModuleType(imp.path))
        else:
          assert isinstance(existing, ModuleSymbol)
          mod_sym = existing

        if imp.path in (
          "std.testing",
          "lib.std.testing",
        ) or imp.path.startswith(("std.testing.", "lib.std.testing.")):
          mod_sym.exports["TestCase"] = checker.symbol_table.testcase_trait

        if not target_file and not is_builtin and not is_predefined:
          checker.error(
            f"Cannot resolve imported module '{imp.path}'. Module file not "
            "found.",
            node=imp,
          )

        if target_file:
          ImportLoaderMixin._check_imported_file(
            checker,
            imp,
            target_file,
            mod_sym,
            is_builtin,
            checked_results,
            active_stack,
            reported_errors,
            resolved_dep_stats,
            checked_diagnostics=checked_diagnostics,
          )
    finally:
      if added_self and abs_src_path:
        active_stack.discard(abs_src_path)
