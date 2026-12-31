"""Package-resource loader for externalized Python and Lua runtime templates."""

from __future__ import annotations

from functools import cache
from pathlib import Path

_RUNTIME_DIR = Path(__file__).resolve().parent


@cache
def load_runtime_asset(filename: str) -> str:
  """Reads and caches a `.py` or `.lua` runtime asset from this package."""
  return (_RUNTIME_DIR / filename).read_text(encoding="utf-8")
