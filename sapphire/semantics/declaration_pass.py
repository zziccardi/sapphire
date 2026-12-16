"""Declaration pass for Sapphire semantic analyzer.

Handles Pass 0 (imported module declarations) and Pass 1 (global declarations
for structs, enums, traits, externs, and functions).
"""

import os
import re
from dataclasses import fields as dataclass_fields
from typing import Any, ClassVar

from antlr4 import CommonTokenStream, InputStream

try:
  from pygls.uris import from_fs_path
except ImportError:
  from pathlib import Path

  def from_fs_path(path: str) -> str | None:
    return Path(path).resolve().as_uri()


from sapphire.code_gen.intrinsics import is_builtin_module
from sapphire.common.diagnostics import Diagnostic, format_diagnostic
from sapphire.common.errors import SapphireSyntaxError, SemanticError
from sapphire.parser.ast import (
  ASTNode,
  EnumDeclNode,
  FuncDeclNode,
  IdentifierNode,
  ImplBlockNode,
  MemberAccessNode,
  ParameterNode,
  ProgramNode,
  StructDeclNode,
  TraitDeclNode,
  VarDeclNode,
)
from sapphire.parser.ast_builder import ASTBuilder
from sapphire.parser.error_listener import CustomErrorListener
from sapphire.parser.gen.SapphireLexer import SapphireLexer
from sapphire.parser.gen.SapphireParser import SapphireParser
from sapphire.semantics.module_resolver import resolve_module_path
from sapphire.semantics.symbol_table import (
  EnumSymbol,
  EnumType,
  FunctionSymbol,
  FunctionType,
  GenericTypeParameter,
  ModuleSymbol,
  ModuleType,
  PrimitiveType,
  StructSymbol,
  StructType,
  Symbol,
  TraitSymbol,
  TraitType,
  Type,
  VariableSymbol,
)


class DeclarationPass:
  """Executes preliminary module imports and top-level global symbol
  registration.
  """

  # Cache of clean, cycle-free parsed and typechecked modules on disk:
  # abs_file_path -> (mtime, file_size, exports_dict, dep_stats)
  _module_cache: ClassVar[dict[str, Any]] = {}

  @classmethod
  def clear_cache(cls) -> None:
    """Clears the cached imported module declarations."""
    cls._module_cache.clear()

  VALID_ANNOTATION_PATH_RE = re.compile(
    r"^[a-zA-Z_][a-zA-Z0-9_]*(\.[a-zA-Z_][a-zA-Z0-9_]*)*$"
  )

  @staticmethod
  def validate_annotations(
    checker: Any, annotations: list[Any], node: Any | None = None
  ) -> None:
    """Validates that @extern and @export string arguments are well-formed
    identifier paths.
    """
    for ann in annotations or []:
      if (
        ann.name in ("extern", "export")
        and ann.arg is not None
        and not DeclarationPass.VALID_ANNOTATION_PATH_RE.match(ann.arg)
      ):
        checker.error(
          f"Invalid identifier path in '@{ann.name}' annotation: "
          f"'{ann.arg}'.",
          node=node,
        )

  @staticmethod
  def validate_parameter_defaults(
    checker: Any, parameters: list[ParameterNode]
  ) -> None:
    """Validates that parameters without default values do not follow parameters
    with default values.
    """
    seen_default = False
    for p in parameters:
      if p.default_expr is not None:
        seen_default = True
      elif seen_default:
        checker.error(
          f"Parameter without a default value '{p.name}' cannot follow a "
          "parameter with a default value.",
          node=p,
        )

  @staticmethod
  def validate_parameter_types(
    checker: Any, parameters: list[ParameterNode], func_name: str
  ) -> None:
    """Validates that all non-'self' parameters declare explicit types."""
    for p in parameters:
      if p.param_type is None and p.name != "self":
        checker.error(
          f"Parameter '{p.name}' of '{func_name}' requires an explicit "
          "type annotation.",
          node=p,
        )

  @staticmethod
  def _is_cache_entry_valid(
    cached_entry: Any, mtime: int | None, fsize: int | None
  ) -> bool:
    """Returns True if a cached module and all transitive deps match disk."""
    if (
      cached_entry is None
      or mtime is None
      or fsize is None
      or cached_entry[0] != mtime
      or cached_entry[1] != fsize
    ):
      return False
    dep_stats = cached_entry[3] if len(cached_entry) > 3 else {}
    for dep_path, (dep_mtime, dep_fsize) in dep_stats.items():
      try:
        dep_stat = os.stat(dep_path)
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
          os.path.abspath(d.file_path) if d.file_path else None,
          d.line,
          d.column,
          d.code,
          d.message,
        )
        for d in checker.diagnostics
      }
      for diag in mod_diagnostics:
        key = (
          os.path.abspath(diag.file_path) if diag.file_path else None,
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
            DeclarationPass._mark_file_uri(item, mod_file_uri)
      elif isinstance(val, ASTNode):
        DeclarationPass._mark_file_uri(val, mod_file_uri)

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
  ) -> tuple[dict[str, Any], list[str], dict[str, tuple[int, int]], bool]:
    """Parses and type-checks *target_file*, returning exports, errors, deps,
    and
    cycle flag.
    """
    err_listener = CustomErrorListener(
      file_path=target_file, source_content=sub_code, quiet=True
    )
    sub_lexer = SapphireLexer(InputStream(sub_code))
    sub_lexer.removeErrorListeners()
    sub_lexer.addErrorListener(err_listener)
    sub_parser = SapphireParser(CommonTokenStream(sub_lexer))
    sub_parser.removeErrorListeners()
    sub_parser.addErrorListener(err_listener)
    sub_tree = sub_parser.program()

    mod_errors: list[str] = list(err_listener.error_messages)
    mod_diagnostics: list[Diagnostic] = [
      d for d in err_listener.diagnostics if d.severity != "warning"
    ]
    computed_exports: dict[str, Any] = {}
    sub_deps: dict[str, tuple[int, int]] = {}
    sub_hit_cycle = False

    if err_listener.errors == 0:
      sub_ast = None
      try:
        sub_ast = ASTBuilder().visit(sub_tree)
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

      if sub_ast is not None:
        mod_uri = from_fs_path(mod_file_path)
        if mod_uri:
          DeclarationPass._mark_file_uri(sub_ast, mod_uri)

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
        computed_exports = DeclarationPass._extract_module_exports(
          sub_checker, sub_ast, mod_sym
        )
        if module_sessions is not None and not mod_errors:
          module_sessions[mod_file_path] = (sub_ast, sub_code, sub_checker)

    if checked_diagnostics is not None:
      checked_diagnostics[mod_file_path] = mod_diagnostics

    return computed_exports, mod_errors, sub_deps, sub_hit_cycle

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
        if isinstance(
          sym_t, (StructType, TraitType, FunctionType)
        ) and getattr(sym_t, "type_params", None):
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
      DeclarationPass._lookup_source_override(source_overrides, path)
      is not None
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
    mod_file_path = os.path.abspath(target_file)
    mod_sym.file_path = mod_file_path
    is_std_testing = imp.path in (
      "std.testing",
      "lib.std.testing",
    ) or imp.path.startswith(("std.testing.", "lib.std.testing."))

    # 1. Detect and break recursive/self import cycles before cache lookups.
    if mod_file_path in active_stack:
      checker._hit_import_cycle = True
      abs_src = (
        os.path.abspath(checker.source_file_path)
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
    override_code = DeclarationPass._lookup_source_override(
      source_overrides, mod_file_path
    )
    has_overrides = bool(source_overrides)

    try:
      stat_res = os.stat(mod_file_path)
      mtime: int | None = stat_res.st_mtime_ns
      fsize: int | None = stat_res.st_size
    except OSError:
      mtime = None
      fsize = None

    # 2. Reuse global cross-file module cache when mtime/size and deps match
    # and neither the module nor its transitive deps have open-buffer overrides.
    cached_entry = DeclarationPass._module_cache.get(mod_file_path)
    cache_blocked_by_override = False
    if (
      cached_entry is not None
      and has_overrides
      and source_overrides
      and (
        DeclarationPass._has_source_override(source_overrides, mod_file_path)
        or (
          len(cached_entry) > 3
          and any(
            DeclarationPass._has_source_override(source_overrides, dep_path)
            for dep_path in cached_entry[3]
          )
        )
      )
    ):
      cache_blocked_by_override = True
    if (
      cached_entry is not None
      and not cache_blocked_by_override
      and mtime is not None
      and fsize is not None
      and DeclarationPass._is_cache_entry_valid(cached_entry, mtime, fsize)
      and not DeclarationPass._exports_have_generic_struct(cached_entry[2])
    ):
      mod_sym.exports.update(cached_entry[2])
      resolved_dep_stats[mod_file_path] = (mtime, fsize)
      if len(cached_entry) > 3:
        resolved_dep_stats.update(cached_entry[3])
      if is_std_testing:
        mod_sym.exports["TestCase"] = checker.symbol_table.testcase_trait
      return
    if cached_entry is not None and not cache_blocked_by_override:
      DeclarationPass._module_cache.pop(mod_file_path, None)

    # 3. Reuse per-compilation result if already checked in this session.
    if mod_file_path in checked_results:
      cached_exports, mod_errors, sub_deps, sub_cycle = checked_results[
        mod_file_path
      ]
      mod_sym.exports.update(cached_exports)
      if not cached_exports and any(
        "Syntax Error" in e or "[E_SYNTAX]" in e for e in mod_errors
      ):
        mod_sym.has_parse_error = True
      if is_std_testing:
        mod_sym.exports["TestCase"] = checker.symbol_table.testcase_trait
      if mtime is not None and fsize is not None:
        resolved_dep_stats[mod_file_path] = (mtime, fsize)
        resolved_dep_stats.update(sub_deps)
      if sub_cycle:
        checker._hit_import_cycle = True
      DeclarationPass._propagate_import_errors(
        checker,
        imp,
        mod_errors,
        reported_errors,
        mod_diagnostics=(
          checked_diagnostics.get(mod_file_path)
          if checked_diagnostics is not None
          else None
        ),
      )
      return

    if override_code is not None:
      sub_code = override_code
    else:
      try:
        with open(target_file, encoding="utf-8") as f:
          sub_code = f.read()
      except OSError as os_err:
        checker.error(
          f"Failed to read imported module '{imp.path}': {os_err}",
          node=imp,
        )
        return

    computed_exports, mod_errors, sub_deps, sub_hit_cycle = (
      DeclarationPass._parse_and_check_imported_module(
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
    )

    checked_results[mod_file_path] = (
      dict(computed_exports),
      list(mod_errors),
      dict(sub_deps),
      sub_hit_cycle,
    )
    if sub_hit_cycle:
      checker._hit_import_cycle = True
    if mtime is not None and fsize is not None:
      resolved_dep_stats[mod_file_path] = (mtime, fsize)
      resolved_dep_stats.update(sub_deps)
      used_override = bool(
        source_overrides
        and (
          DeclarationPass._has_source_override(source_overrides, mod_file_path)
          or any(
            DeclarationPass._has_source_override(source_overrides, dep_path)
            for dep_path in sub_deps
          )
        )
      )
      # Only cache clean, cycle-free non-generic on-disk modules.
      if (
        not used_override
        and not mod_errors
        and not sub_hit_cycle
        and not DeclarationPass._exports_have_generic_struct(computed_exports)
      ):
        DeclarationPass._module_cache[mod_file_path] = (
          mtime,
          fsize,
          dict(computed_exports),
          dict(sub_deps),
        )

    mod_sym.exports.update(computed_exports)
    if not computed_exports and any(
      "Syntax Error" in e or "[E_SYNTAX]" in e for e in mod_errors
    ):
      mod_sym.has_parse_error = True
    if is_std_testing:
      mod_sym.exports["TestCase"] = checker.symbol_table.testcase_trait
    DeclarationPass._propagate_import_errors(
      checker,
      imp,
      mod_errors,
      reported_errors,
      mod_diagnostics=(
        checked_diagnostics.get(mod_file_path)
        if checked_diagnostics is not None
        else None
      ),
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
    abs_src_path = os.path.abspath(src_path) if src_path else None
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
          mod_sym = ModuleSymbol(module_name, imp.path)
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
          DeclarationPass._check_imported_file(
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

  @staticmethod
  def _validate_decl_annotations(checker: Any, decl: ASTNode) -> None:
    """Validates annotations on a top-level declaration and its members."""
    if isinstance(
      decl, (FuncDeclNode, StructDeclNode, TraitDeclNode, VarDeclNode)
    ) and decl.annotations:
      DeclarationPass.validate_annotations(
        checker, decl.annotations, node=decl
      )
    if isinstance(decl, TraitDeclNode):
      for member in decl.members:
        if member.annotations:
          DeclarationPass.validate_annotations(
            checker, member.annotations, node=member
          )
    elif isinstance(decl, ImplBlockNode):
      for member in decl.members:
        if member.func_decl.annotations:
          DeclarationPass.validate_annotations(
            checker, member.func_decl.annotations, node=member.func_decl
          )

  @staticmethod
  def _declare_enum_global(checker: Any, decl: EnumDeclNode) -> None:
    if checker.symbol_table.lookup_current_scope(
      decl.name
    ) or checker.symbol_table.lookup_type(decl.name):
      checker.error(f"Redefinition of identifier '{decl.name}'.", node=decl)
      return
    has_int_val = any(isinstance(m.value, int) for m in decl.members)
    has_str_val = any(isinstance(m.value, str) for m in decl.members)
    if has_int_val and has_str_val:
      checker.error(
        f"Enum '{decl.name}' cannot mix integer and string variant values.",
        node=decl,
      )
    current_val: int | str = "" if has_str_val else 0
    is_string_enum = has_str_val
    variants: dict[str, int | str] = {}
    seen_members: set[str] = set()
    for member in decl.members:
      if member.name in seen_members:
        checker.error(
          f"Duplicate member '{member.name}' in enum '{decl.name}'.",
          node=member,
        )
        continue
      seen_members.add(member.name)
      if member.value is not None:
        current_val = member.value
      elif is_string_enum:
        current_val = member.name
      variants[member.name] = current_val
      if isinstance(current_val, int):
        current_val += 1
    enum_type = EnumType(
      decl.name,
      variants,
      defining_module=checker.source_file_path or "__main__",
    )
    enum_type.ast_decl = decl
    checker.symbol_table.define_type(decl.name, enum_type)
    checker.symbol_table.define(decl.name, EnumSymbol(decl.name, enum_type))

  @staticmethod
  def _validate_unique_type_params(
    checker: Any, type_params: list[str], node: ASTNode
  ) -> None:
    """Rejects duplicate type parameter names in generic declarations."""
    seen: set[str] = set()
    for tp in type_params:
      if tp in seen:
        checker.error(
          f"Duplicate type parameter '{tp}'.",
          node=node,
          code="E_DUPLICATE_SYMBOL",
        )
      seen.add(tp)

  @staticmethod
  def _declare_trait_global(checker: Any, decl: TraitDeclNode) -> None:
    if checker.symbol_table.lookup_current_scope(
      decl.name
    ) or checker.symbol_table.lookup_type(decl.name):
      checker.error(f"Redefinition of identifier '{decl.name}'.", node=decl)
      return
    DeclarationPass._validate_unique_type_params(
      checker, decl.type_params, decl
    )
    is_arena_safe = any(a.name == "arena_safe" for a in decl.annotations)
    trait_type = TraitType(
      decl.name,
      type_params=decl.type_params,
      ast_decl=decl,
      defining_module=checker.source_file_path or "__main__",
      is_arena_safe=is_arena_safe,
    )
    # Forward-register trait before resolving member signatures so
    # self-referencing
    # traits (e.g. `trait Mergeable { func merge(other: Mergeable); }`) resolve.
    checker.symbol_table.define_type(decl.name, trait_type)
    checker.symbol_table.define(decl.name, TraitSymbol(decl.name, trait_type))
    if decl.type_params:
      checker.symbol_table.enter_scope()
      for tp in decl.type_params:
        checker.symbol_table.define_type(tp, GenericTypeParameter(tp))
    for member in decl.members:
      if member.type_params:
        checker.error(
          f"Generic trait method '{member.name}' in trait '{decl.name}' is "
          "not yet supported; parameterize the trait itself instead.",
          node=member,
          code="E_INVALID_TRAIT_IMPL",
        )
        continue
      if member.name in trait_type.methods:
        checker.error(
          f"Duplicate method '{member.name}' in trait '{decl.name}'.",
          node=member,
        )
        continue
      DeclarationPass.validate_parameter_defaults(checker, member.parameters)
      DeclarationPass.validate_parameter_types(
        checker, member.parameters, member.name
      )
      p_types = []
      for p in member.parameters:
        if p.name == "self" and p.param_type is None:
          p_types.append(trait_type)
        else:
          p_types.append(checker._resolve_type_node(p.param_type))
      ret_t = checker._resolve_return_types(member)
      p_mutabilities = [p.is_mutable for p in member.parameters]
      param_names = [p.name for p in member.parameters]
      has_self = bool(param_names) and param_names[0] == "self"
      extern_name = None
      for ann in member.annotations:
        if ann.name == "export" and ann.arg:
          extern_name = ann.arg
          break
      num_defaults = sum(
        1 for p in member.parameters if p.default_expr is not None
      )
      param_defaults = [p.default_expr for p in member.parameters]
      trait_type.methods[member.name] = FunctionType(
        p_types,
        ret_t,
        p_mutabilities,
        param_names=param_names,
        has_self=has_self,
        extern_name=extern_name,
        num_defaults=num_defaults,
        param_defaults=param_defaults,
        ast_decl=member,
      )
      if member.body is not None:
        trait_type.default_methods[member.name] = member
    if decl.type_params:
      checker.symbol_table.exit_scope()

  @staticmethod
  def _declare_var_global(checker: Any, decl: VarDeclNode) -> None:
    """Pre-registers @extern globals and type-alias module bindings."""
    for i, name in enumerate(decl.names):
      if checker.symbol_table.lookup_current_scope(
        name
      ) or checker.symbol_table.lookup_type(name):
        checker.error(
          f"Redefinition of identifier '{name}'.",
          node=decl,
          code="E_DUPLICATE_SYMBOL",
        )
        continue
      if any(a.name == "extern" for a in decl.annotations):
        if decl.exprs:
          checker.error(
            "An '@extern' variable declaration cannot have an initializer "
            "expression.",
            node=decl,
          )
        v_type = (
          checker._resolve_type_node(decl.val_types[i])
          if (decl.val_types and i < len(decl.val_types) and decl.val_types[i])
          else PrimitiveType("none")
        )
        if not decl.val_types or not decl.val_types[i]:
          checker.error(
            f"An '@extern' variable declaration for '{name}' requires an "
            "explicit type annotation.",
            node=decl,
          )
        sym = VariableSymbol(name, v_type, decl.is_mutable)
        # Mark so Pass 2 (`visit_VarDeclNode`) knows this global was
        # pre-declared.
        sym.from_declare_globals = True
        sym.is_extern = True
        checker.symbol_table.define(name, sym)
      elif decl.exprs and i < len(decl.exprs):
        expr_node = decl.exprs[i]
        val_t = None
        is_type_alias = False
        if isinstance(expr_node, MemberAccessNode) and isinstance(
          expr_node.receiver, IdentifierNode
        ):
          mod_sym = checker.symbol_table.lookup(expr_node.receiver.name)
          if isinstance(mod_sym, ModuleSymbol):
            exp = mod_sym.lookup_export(expr_node.member)
            if isinstance(exp, Type):
              val_t = exp
              is_type_alias = True
            elif isinstance(exp, (StructSymbol, EnumSymbol, TraitSymbol)) or (
              isinstance(exp, VariableSymbol) and exp.is_type_alias
            ):
              val_t = exp.symbol_type
              is_type_alias = True
            elif isinstance(exp, Symbol) and isinstance(exp.symbol_type, Type):
              val_t = exp.symbol_type
        elif isinstance(expr_node, IdentifierNode):
          exp_sym = checker.symbol_table.lookup(expr_node.name)
          if isinstance(exp_sym, (StructSymbol, EnumSymbol, TraitSymbol)) or (
            isinstance(exp_sym, VariableSymbol) and exp_sym.is_type_alias
          ):
            val_t = exp_sym.symbol_type
            is_type_alias = True
          else:
            exp = checker.symbol_table.lookup_type(expr_node.name)
            if isinstance(exp, Type):
              val_t = exp
              is_type_alias = True
        if val_t:
          if is_type_alias and decl.is_mutable:
            checker.error(
              f"Type alias '{name}' cannot be declared mutable with 'var'; "
              "use 'let' instead.",
              node=decl,
            )
            continue
          sym = VariableSymbol(name, val_t, decl.is_mutable)
          sym.from_declare_globals = True
          if is_type_alias:
            sym.is_type_alias = True
            checker.symbol_table.define_type(name, val_t)
          checker.symbol_table.define(name, sym)

  @staticmethod
  def _declare_func_global(checker: Any, decl: FuncDeclNode) -> None:
    if checker.symbol_table.lookup_current_scope(
      decl.name
    ) or checker.symbol_table.lookup_type(decl.name):
      checker.error(
        f"Redefinition of identifier '{decl.name}'.",
        node=decl,
        code="E_DUPLICATE_SYMBOL",
      )
      return
    DeclarationPass._validate_unique_type_params(
      checker, decl.type_params, decl
    )
    DeclarationPass.validate_parameter_defaults(checker, decl.parameters)
    DeclarationPass.validate_parameter_types(
      checker, decl.parameters, decl.name
    )
    if decl.type_params:
      checker.symbol_table.enter_scope()
      for tp in decl.type_params:
        checker.symbol_table.define_type(tp, GenericTypeParameter(tp))
    param_types = []
    param_mutabilities = []
    for p in decl.parameters:
      param_types.append(checker._resolve_type_node(p.param_type))
      param_mutabilities.append(p.is_mutable)
    ret_type = checker._resolve_return_types(decl)
    if decl.type_params:
      checker.symbol_table.exit_scope()
    num_defaults = sum(1 for p in decl.parameters if p.default_expr is not None)
    param_defaults = [p.default_expr for p in decl.parameters]
    signature = FunctionType(
      param_types,
      ret_type,
      param_mutabilities,
      param_names=[p.name for p in decl.parameters],
      num_defaults=num_defaults,
      param_defaults=param_defaults,
      ast_decl=decl,
    )
    checker.symbol_table.define(
      decl.name,
      FunctionSymbol(
        decl.name, signature, type_params=decl.type_params, ast_decl=decl
      ),
    )

  @staticmethod
  def declare_globals(checker: Any, program: ProgramNode) -> None:
    """Pass 1: Collect struct, enum, trait, var, and function declarations."""
    valid_decls: list[ASTNode] = []
    for decl in program.declarations:
      if not isinstance(
        decl,
        (
          StructDeclNode,
          EnumDeclNode,
          TraitDeclNode,
          VarDeclNode,
          FuncDeclNode,
          ImplBlockNode,
        ),
      ):
        checker.error(
          "Executable statements are not permitted at module scope. All "
          "executable logic must reside inside 'func main()' or a function.",
          node=decl,
        )
        continue
      DeclarationPass._validate_decl_annotations(checker, decl)
      valid_decls.append(decl)

    # Pass 1a: Register struct and enum type names first so traits and
    # functions declared earlier in the file can reference them.
    for decl in valid_decls:
      if isinstance(decl, StructDeclNode):
        if checker.symbol_table.lookup_current_scope(
          decl.name
        ) or checker.symbol_table.lookup_type(decl.name):
          checker.error(f"Redefinition of identifier '{decl.name}'.", node=decl)
          continue
        DeclarationPass._validate_unique_type_params(
          checker, decl.type_params, decl
        )
        struct_type = StructType(
          decl.name,
          parent_names=decl.parent_names,
          is_prototype=decl.is_prototype,
          type_params=decl.type_params,
          ast_decl=decl,
          defining_module=checker.source_file_path or "__main__",
          is_imported=False,
        )
        checker.symbol_table.define_type(decl.name, struct_type)
        checker.symbol_table.define(
          decl.name, StructSymbol(decl.name, struct_type)
        )
      elif isinstance(decl, EnumDeclNode):
        DeclarationPass._declare_enum_global(checker, decl)

    # Pass 1a.5: Pre-register module-level type aliases (`let Alias = Type;`)
    # in a fixed-point loop so traits, forward functions, and chained aliases
    # (`let B = A; let A = Foo;`) all resolve cleanly (PG-20).
    registered_var_slots: set[tuple[int, int]] = set()
    alias_progress = True
    while alias_progress:
      alias_progress = False
      for decl in valid_decls:
        if not isinstance(decl, VarDeclNode):
          continue
        if any(a.name == "extern" for a in decl.annotations):
          continue
        if not decl.exprs:
          continue
        for i, name in enumerate(decl.names):
          slot = (id(decl), i)
          if slot in registered_var_slots or i >= len(decl.exprs):
            continue
          expr_node = decl.exprs[i]
          val_t = None
          if isinstance(expr_node, MemberAccessNode) and isinstance(
            expr_node.receiver, IdentifierNode
          ):
            mod_sym = checker.symbol_table.lookup(expr_node.receiver.name)
            if isinstance(mod_sym, ModuleSymbol):
              exp = mod_sym.lookup_export(expr_node.member)
              if isinstance(exp, Type):
                val_t = exp
              elif isinstance(
                exp, (StructSymbol, EnumSymbol, TraitSymbol)
              ) or (isinstance(exp, VariableSymbol) and exp.is_type_alias):
                val_t = exp.symbol_type
          elif isinstance(expr_node, IdentifierNode):
            exp_sym = checker.symbol_table.lookup(expr_node.name)
            if isinstance(
              exp_sym, (StructSymbol, EnumSymbol, TraitSymbol)
            ) or (
              isinstance(exp_sym, VariableSymbol) and exp_sym.is_type_alias
            ):
              val_t = exp_sym.symbol_type
            else:
              exp_t = checker.symbol_table.lookup_type(expr_node.name)
              if isinstance(exp_t, Type):
                val_t = exp_t
          if val_t is not None:
            registered_var_slots.add(slot)
            if checker.symbol_table.lookup_current_scope(
              name
            ) or checker.symbol_table.lookup_type(name):
              checker.error(
                f"Redefinition of identifier '{name}'.",
                node=decl,
                code="E_DUPLICATE_SYMBOL",
              )
              continue
            if decl.is_mutable:
              checker.error(
                f"Type alias '{name}' cannot be declared mutable with 'var'; "
                "use 'let' instead.",
                node=decl,
              )
              continue
            sym = VariableSymbol(name, val_t, False)
            sym.from_declare_globals = True
            sym.is_type_alias = True
            sym.is_constant_expr = True
            checker.symbol_table.define_type(name, val_t)
            checker.symbol_table.define(name, sym)
            alias_progress = True

    # Pass 1b: Register traits (now able to reference structs/enums/aliases).
    for decl in valid_decls:
      if isinstance(decl, TraitDeclNode):
        DeclarationPass._declare_trait_global(checker, decl)

    # Pass 1b.5: Register remaining module variables (including @extern globals
    # and aliases to traits declared in Pass 1b) before function signatures.
    for decl in valid_decls:
      if isinstance(decl, VarDeclNode):
        if all(
          (id(decl), idx) in registered_var_slots
          for idx in range(len(decl.names))
        ):
          continue
        DeclarationPass._declare_var_global(checker, decl)

    # Pass 1c: Register function signatures and validate impl method parameters.
    for decl in valid_decls:
      if isinstance(decl, FuncDeclNode):
        DeclarationPass._declare_func_global(checker, decl)
      elif isinstance(decl, ImplBlockNode):
        DeclarationPass._validate_unique_type_params(
          checker, decl.type_params, decl
        )
        for member in decl.members:
          DeclarationPass._validate_unique_type_params(
            checker, member.func_decl.type_params, member.func_decl
          )
          DeclarationPass.validate_parameter_types(
            checker, member.func_decl.parameters, member.func_decl.name
          )
