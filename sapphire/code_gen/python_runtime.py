"""Python runtime preamble loader and reserved word table for Sapphire.

Loads the externalized runtime body from
`sapphire/code_gen/runtime/python_runtime_body.py` once at import time and wraps
it in the process-wide `_sapphire_runtime_singleton_` guard.

Runtime Sentinel Registry (never duck-type user-visible field names):
- `_SP_UNSET = object()`: identity sentinel for omitted optional-default args.
- `_SapphireSome`: wrapper class boxing nested-optional (`T??`) values so
  `Some(None)` is distinct from outer `None`.
- `_sapphire_disposed_`: own-`__dict__` flag marking disposed RAII/proto objs.
- `_sapphire_destroyed_classes_`: per-instance set guarding diamond RAII bases.
"""

from __future__ import annotations

from sapphire.code_gen.runtime import load_runtime_asset

_PYTHON_RUNTIME_HEADER = """# Sapphire Runtime Header
import builtins as _sp_builtins
import copy as _sp_copy
import math as _sp_math
import os as _sp_os
import sys as _sp_sys
import types as _sp_types
from enum import Enum as _SpEnum, IntEnum as _SpIntEnum

_curr_dir = _sp_os.path.dirname(_sp_os.path.abspath(__file__)) if '__file__' in _sp_builtins.globals() else _sp_os.getcwd()
if _curr_dir not in _sp_sys.path:
  _sp_sys.path.insert(0, _curr_dir)

# Ensure std and lib packages can be resolved when executed directly
_parent_dir = _sp_os.path.dirname(_curr_dir)
for _cand in [_sp_os.path.join(_curr_dir, "lib"), _sp_os.path.join(_parent_dir, "lib"), _sp_os.path.join(_parent_dir, "sapphire", "lib"), _parent_dir]:
  if _sp_os.path.isdir(_cand) and _cand not in _sp_sys.path:
    _sp_sys.path.insert(0, _cand)

# Reuse a process-wide sys.modules singleton when already initialized so
# standalone-preamble modules share identical runtime classes (_SapphireSome,
# Arena, _LazyCoWProxy, _SapphireRef, etc.) and sentinels (_SP_UNSET) across
# `isinstance` and `is` checks (mirroring Lua's `_G._SP_RT` singleton).
_sp_rt_mod = _sp_sys.modules.get("_sapphire_runtime_singleton_")
if _sp_rt_mod is None:
  _sp_before = _sp_builtins.set(_sp_builtins.globals().keys())
"""  # noqa: E501

_PYTHON_RUNTIME_BODY = load_runtime_asset("python_runtime_body.py")

_PYTHON_RUNTIME_FOOTER = """  _sp_rt_mod = _sp_types.ModuleType("_sapphire_runtime_singleton_")
  _sp_rt_mod._sp_exports = {
    _k: _v for _k, _v in _sp_builtins.globals().items()
    if _k not in _sp_before and not _k.startswith("__") and _k not in ("_sp_before", "_sp_rt_mod")
  }
  _sp_sys.modules["_sapphire_runtime_singleton_"] = _sp_rt_mod
  del _sp_before
else:
  _sp_builtins.globals().update(_sp_rt_mod._sp_exports)
"""  # noqa: E501


def _build_python_runtime_preamble() -> str:
  indented = "\n".join(
    ("  " + line) if line else "" for line in _PYTHON_RUNTIME_BODY.splitlines()
  )
  return _PYTHON_RUNTIME_HEADER + indented + "\n" + _PYTHON_RUNTIME_FOOTER


PYTHON_RUNTIME_PREAMBLE = _build_python_runtime_preamble()

RUNTIME_PREAMBLE = PYTHON_RUNTIME_PREAMBLE

PYTHON_RUNTIME_MODULE_IMPORT = """# Sapphire Runtime Module Import
import builtins as _sp_builtins
import sys as _sp_sys

if '_sapphire_runtime' not in _sp_sys.modules:
  import os as _sp_os
  _curr_dir = _sp_os.path.dirname(_sp_os.path.abspath(__file__)) if '__file__' in _sp_builtins.globals() else _sp_os.getcwd()
  if _curr_dir not in _sp_sys.path:
    _sp_sys.path.insert(0, _curr_dir)
  _parent_dir = _sp_os.path.dirname(_curr_dir)
  for _cand in [_sp_os.path.join(_curr_dir, "lib"), _sp_os.path.join(_parent_dir, "lib"), _sp_os.path.join(_parent_dir, "sapphire", "lib"), _parent_dir]:
    if _sp_os.path.isdir(_cand) and _cand not in _sp_sys.path:
      _sp_sys.path.insert(0, _cand)

from _sapphire_runtime import *
"""  # noqa: E501


PYTHON_RESERVED_WORDS = {
  "False",
  "None",
  "True",
  "and",
  "as",
  "assert",
  "async",
  "await",
  "break",
  "class",
  "continue",
  "def",
  "del",
  "elif",
  "else",
  "except",
  "finally",
  "for",
  "from",
  "global",
  "if",
  "import",
  "in",
  "is",
  "lambda",
  "nonlocal",
  "not",
  "or",
  "pass",
  "raise",
  "return",
  "try",
  "while",
  "with",
  "yield",
}
