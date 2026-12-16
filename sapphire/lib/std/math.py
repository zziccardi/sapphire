"""Standard library math module for Sapphire (Python target)."""

import math as _math

_builtins_abs = abs


def abs(x):
  if x == 0:
    return 0.0 if isinstance(x, float) else 0
  return -x if x < 0 else x


def sqrt(x):
  if x < 0:
    return None
  return _math.sqrt(x)


def min(a, b):
  # Avoid calling Python's `min` inside `std.math.min` (shadows builtin).
  return a if a < b else b  # noqa: FURB136


def max(a, b):
  # Avoid calling Python's `max` inside `std.math.max` (shadows builtin).
  return a if a > b else b  # noqa: FURB136


def safe_div__int(a, b):
  if b == 0:
    return None
  q = _builtins_abs(a) // _builtins_abs(b)
  return -q if (a < 0) ^ (b < 0) else q


def safe_div__float(a, b):
  if b == 0 or b == 0.0:
    return None
  return float(a) / float(b)


def safe_div(a, b):
  # Unspecialized fallback matches Lua 5.1 (where all numbers are IEEE-754
  # doubles); compiled Sapphire calls always dispatch to safe_div__int or
  # safe_div__float.
  return safe_div__float(a, b)


def log(x, base=None):
  if x <= 0:
    return None
  if base is not None:
    if base <= 0 or base == 1:
      return None
    return _math.log(x, base)
  return _math.log(x)


def pow(base, exp):
  bf = float(base)
  ef = float(exp)
  if ef == 0.0 or bf == 1.0:
    return 1.0
  if _math.isnan(bf) or _math.isnan(ef):
    return float("nan")
  if bf == 0.0 and ef < 0.0:
    if (
      _math.copysign(1.0, bf) < 0.0
      and not _math.isinf(ef)
      and ef.is_integer()
      and int(ef) % 2 != 0
    ):
      return float("-inf")
    return float("inf")
  if bf < 0.0 and not _math.isinf(ef) and not ef.is_integer():
    return float("nan")
  try:
    return float(_math.pow(bf, ef))
  except OverflowError:
    if bf < 0.0 and ef.is_integer() and int(ef) % 2 != 0:
      return float("-inf")
    return float("inf")
  except ValueError:
    return float("nan")


_I64_MIN_INT = -(1 << 63)
_I64_MAX_INT = (1 << 63) - 1
_I64_MIN_FLOAT = -9223372036854775808.0
_I64_MAX_EXCL_FLOAT = 9223372036854775808.0


def _check_i64_float(x, fn_name):
  if isinstance(x, float):
    if not _math.isfinite(x):
      raise ValueError(
        f"math.{fn_name}: cannot convert non-finite float (NaN or Inf) to int"
      )
    if x < _I64_MIN_FLOAT or x >= _I64_MAX_EXCL_FLOAT:
      raise OverflowError(
        f"math.{fn_name}: float out of signed 64-bit int range"
      )
  elif (
    isinstance(x, int)
    and not isinstance(x, bool)
    and (x < _I64_MIN_INT or x > _I64_MAX_INT)
  ):
    raise OverflowError(
      f"math.{fn_name}: integer out of signed 64-bit int range"
    )


def ceil(x):
  _check_i64_float(x, "ceil")
  return _math.ceil(x)


def floor(x):
  _check_i64_float(x, "floor")
  return _math.floor(x)


# Generic monomorphization aliases
abs__int = abs
abs__float = abs
sqrt__int = sqrt
sqrt__float = sqrt
min__int = min
min__float = min
max__int = max
max__float = max
log__int = log
log__float = log
pow__int = pow
pow__float = pow
ceil__int = ceil
ceil__float = ceil
floor__int = floor
floor__float = floor
