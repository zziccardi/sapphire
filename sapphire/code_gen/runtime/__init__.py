"""Package-resource loader for externalized Python and Lua runtime templates."""

from __future__ import annotations

import sys
from functools import cache
from pathlib import Path

_RUNTIME_DIR = Path(__file__).resolve().parent


def _resolve_runtime_asset_path(filename: str) -> Path:
  """Locates a runtime template alongside this package or inside _MEIPASS."""
  direct = _RUNTIME_DIR / filename
  if direct.is_file():
    return direct
  meipass = getattr(sys, "_MEIPASS", None)
  if meipass:
    bundled = Path(meipass) / "sapphire" / "code_gen" / "runtime" / filename
    if bundled.is_file():
      return bundled
  return direct


@cache
def load_runtime_asset(filename: str) -> str:
  """Reads and caches a `.py` or `.lua` runtime asset from this package."""
  return _resolve_runtime_asset_path(filename).read_text(encoding="utf-8")
