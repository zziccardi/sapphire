"""Target registry adapters for the Sapphire Native LLVM AOT & LLVM IR backends.

Registers `"native"` and `"llvm"`/`"llvmir"`/`"llvm-ir"` aliases on
`TranspilerRegistry` so CLI commands and tools discover them alongside Python
and Lua 5.1.
"""

from __future__ import annotations

import sys
from typing import Any

from sapphire.code_gen.transpiler_registry import TranspilerRegistry

NATIVE_TARGET_ALIASES = frozenset({"native"})
LLVM_TARGET_ALIASES = frozenset({"llvm", "llvmir", "llvm-ir"})


def is_native_target(target_name: str) -> bool:
  """Returns True when *target_name* routes through the Rust/LLVM pipeline."""
  lowered = target_name.lower()
  return lowered in NATIVE_TARGET_ALIASES or lowered in LLVM_TARGET_ALIASES


def is_llvm_ir_target(target_name: str) -> bool:
  """Returns True when *target_name* requests `.ll` LLVM IR output on build."""
  return target_name.lower() in LLVM_TARGET_ALIASES


@TranspilerRegistry.register(
  aliases=["native"],
  display_name="Native (LLVM AOT)",
  default_extension=".exe" if sys.platform == "win32" else "",
)
class NativeBackend:
  """In-memory adapter lowering a typed AST to MIR and verifying it."""

  def __init__(self, **kwargs: Any) -> None:
    self.semantic_context = kwargs.get("semantic_context")
    self.source_file = kwargs.get("source_file", "<memory>")

  def transpile(self, ast: Any) -> str:
    """Lowers *ast* to canonical Sapphire MIR text and verifies invariants."""
    from sapphire.mir.lowerer import lower_program
    from sapphire.mir.printer import print_mir
    from sapphire.mir.verifier import assert_valid_mir

    ctx = self.semantic_context or getattr(ast, "semantic_context", None)
    if ctx is None:
      raise ValueError(
        "NativeBackend.transpile() requires a type-checked AST with "
        "SemanticContext."
      )
    program = lower_program(ast, ctx, source_file=self.source_file)
    assert_valid_mir(program)
    return print_mir(program)


@TranspilerRegistry.register(
  aliases=["llvm", "llvmir", "llvm-ir"],
  display_name="LLVM IR",
  default_extension=".ll",
)
class LlvmIrBackend(NativeBackend):
  """Registry entry for `-t llvm` textual LLVM IR builds."""
