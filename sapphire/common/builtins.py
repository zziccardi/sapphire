"""Canonical registry of Sapphire built-in standard library modules.

Lives in `sapphire.common` so semantic analysis, code generation, and LSP
modules can query built-in module membership without inverting compiler layer
dependencies (e.g., `semantics` importing `code_gen`).
"""

from __future__ import annotations

BUILTIN_MODULES: tuple[str, ...] = (
  "std.testing",
  "std.math",
  "std.os",
  "std.fs",
  "std.time",
  "std.utf8",
)


def is_builtin_module(import_path: str) -> bool:
  """Returns True if *import_path* belongs to Sapphire's built-in modules."""
  return any(
    import_path == mod or import_path.startswith(mod + ".")
    for mod in BUILTIN_MODULES
  )
