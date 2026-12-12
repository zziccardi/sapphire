"""Python runtime preamble and reserved word table for Sapphire.

Provides the embedded runtime header emitted into transpiled Python modules:
- `_SapphireCoroutine`, `Arena`, `Ref` / `SharedRef` / `WeakRef`, and `_sapphire_del`.
- `SapphireObject` prototype delegation (`__proto__`) using `__dict__` /
  `object.__setattr__` for per-instance lifecycle flags (`_sapphire_disposed_`)
  and Copy-on-Write isolation on nested mutations.
- Bounds-safe collection and string intrinsic helpers.

Runtime Sentinel Registry (never duck-type user-visible field names):
- `_SP_UNSET = object()`: identity sentinel for omitted optional-default args.
- `_SapphireSome`: wrapper class boxing nested-optional (`T??`) values so
  `Some(None)` is distinct from outer `None`.
- `_sapphire_disposed_`: own-`__dict__` flag marking disposed RAII/proto objs.
- `_sapphire_destroyed_classes_`: per-instance set guarding diamond RAII bases.
"""

# ==========================================
# Sapphire Python Runtime Preamble
# ==========================================

PYTHON_RUNTIME_PREAMBLE = """# Sapphire Runtime Header
import os
import sys

_curr_dir = os.path.dirname(os.path.abspath(__file__)) if '__file__' in globals() else os.getcwd()
if _curr_dir not in sys.path:
  sys.path.insert(0, _curr_dir)

# Ensure std and lib packages can be resolved when executed directly
_parent_dir = os.path.dirname(_curr_dir)
for _cand in [os.path.join(_curr_dir, "lib"), os.path.join(_parent_dir, "lib"), os.path.join(_parent_dir, "sapphire", "lib"), _parent_dir]:
  if os.path.isdir(_cand) and _cand not in sys.path:
    sys.path.insert(0, _cand)

import builtins as _sp_builtins
import copy
import math as _sp_math
import types
from enum import Enum, IntEnum

_SP_UNSET = object()
_cmp_to_key = None

def _sapphire_div(a, b):
  if type(a) is int and type(b) is int:
    if (a < 0) != (b < 0):
      return -(-a // b) if a < 0 else -(a // -b)
    return a // b
  return int(a / b)

def _sapphire_mod(a, b):
  if b == 0:
    raise ZeroDivisionError("integer modulo by zero")
  return a - _sapphire_div(a, b) * b

def _sapphire_fdiv(a, b):
  if b == 0.0:
    if a == 0.0 or a != a:
      return float("nan")
    sign = _sp_math.copysign(1.0, a) * _sp_math.copysign(1.0, b)
    return _sp_math.copysign(float("inf"), sign)
  return a / b

def _sapphire_fmod(a, b):
  if b == 0.0 or a != a or b != b or _sp_math.isinf(a):
    return float("nan")
  return _sp_math.fmod(a, b)

def _sapphire_cast_int(v):
  if isinstance(v, float):
    if not _sp_math.isfinite(v):
      raise ValueError("Cannot convert non-finite float (NaN or Inf) to int")
    if v < -9223372036854775808.0 or v >= 9223372036854775808.0:
      raise OverflowError("Cannot convert out-of-range float to 64-bit int")
  return int(v)

def _sapphire_assert(cond, msg="assertion failed"):
  if not cond:
    raise AssertionError(msg)

def _sapphire_string_contains(s, sub):
  return sub in s

class _SapphireSome:
  __slots__ = ("v",)

  def __init__(self, v):
    self.v = v

  def __eq__(self, other):
    return isinstance(other, _SapphireSome) and self.v == other.v

class _SapphireCoroutine:
  __slots__ = ('_fn', '_args', '_kwargs', '_gen', '_done')

  def __init__(self, fn, *args, **kwargs):
    self._fn = fn
    self._args = args
    self._kwargs = kwargs
    self._gen = None
    self._done = False
    self.reset()

  def step(self):
    if self._done:
      return None
    try:
      return next(self._gen)
    except StopIteration:
      self._done = True
      return None

  def step_opt(self):
    if self._done:
      return None
    try:
      return _SapphireSome(next(self._gen))
    except StopIteration:
      self._done = True
      return None

  def is_done(self):
    return self._done

  def reset(self):
    self._gen = self._fn(*self._args, **self._kwargs)
    self._done = False

class Arena:
  __slots__ = ('_objects', '_sapphire_disposed_')

  def __init__(self):
    self._objects = {}
    self._sapphire_disposed_ = False

  @property
  def objects(self):
    return list(self._objects.values())

  def register(self, obj):
    oid = id(obj)
    obj_dict = getattr(obj, '__dict__', None)
    prev = obj_dict.get('__arena__') if obj_dict is not None else getattr(obj, '__arena__', None)
    if prev is not None and prev is not self:
      prev._objects.pop(oid, None)
    if oid not in self._objects:
      self._objects[oid] = obj
    if obj_dict is not None:
      obj_dict['__arena__'] = self
    else:
      try:
        object.__setattr__(obj, '__arena__', self)
      except AttributeError:
        pass
    return obj

  def destroy(self):
    if self._sapphire_disposed_:
      return
    self._sapphire_disposed_ = True
    objs = list(self._objects.values())
    self._objects.clear()
    for obj in reversed(objs):
      _sapphire_del(obj)
      obj_dict = getattr(obj, '__dict__', None)
      if obj_dict is not None and obj_dict.get('__proto__') is not None:
        for k in list(obj_dict.keys()):
          if k not in ('__proto__', '_sapphire_disposed_'):
            del obj_dict[k]

  def __del__(self):
    self.destroy()

  def __enter__(self):
    return self

  def __exit__(self, exc_type, exc_val, exc_tb):
    self.destroy()

def _sapphire_del(obj):
  while isinstance(obj, _SapphireSome):
    obj = obj.v
  if obj is None:
    return
  cls = type(obj)
  if cls is Arena:
    obj.destroy()
    return
  destroy_fn = getattr(cls, '_sapphire_destroy', None)
  if destroy_fn is not None:
    d = getattr(obj, '__dict__', None)
    if d is not None:
      if d.get('_sapphire_disposed_', False):
        return
    elif obj._sapphire_disposed_:
      return
    destroy_fn(obj)
    return
  d = getattr(obj, '__dict__', None)
  if d is not None:
    if d.get('_sapphire_disposed_', False):
      return
  elif getattr(obj, '_sapphire_disposed_', False):
    return
  del_fn = getattr(cls, '__del__', None)
  if del_fn is not None:
    del_fn(obj)

def _iter_slots(cls):
  for base in cls.__mro__:
    slots = base.__dict__.get('__slots__')
    if slots:
      if isinstance(slots, str):
        yield slots
      else:
        yield from slots

def _inherit_multi_py(cls, *bases):
  for base in bases:
    for b in base.__mro__:
      if b is object:
        continue
      for k, v in b.__dict__.items():
        if k.startswith('__') and k.endswith('__') and k != '__del__':
          continue
        if k in ('_init_fields', '_init_sapphire'):
          continue
        if k not in cls.__dict__:
          setattr(cls, k, v)

def _sapphire_cow_copy(target, _seen=None):
  if isinstance(target, _LazyCoWProxy):
    target = target._get_active()
  if isinstance(target, (int, float, bool, str, type(None), Enum)):
    return target
  if hasattr(target, 'clone') and callable(target.clone):
    return target.clone()
  if _seen is None:
    _seen = {}
  obj_id = id(target)
  if obj_id in _seen:
    return _seen[obj_id]
  if isinstance(target, list):
    res = []
    _seen[obj_id] = res
    for item in target:
      res.append(_sapphire_cow_copy(item, _seen))
    return res
  if isinstance(target, dict):
    res = {}
    _seen[obj_id] = res
    for k, v in target.items():
      res[k] = _sapphire_cow_copy(v, _seen)
    return res
  cls = type(target)
  if hasattr(target, '__dict__'):
    res = copy.copy(target)
    _seen[obj_id] = res
    for k, v in list(res.__dict__.items()):
      if not k.startswith('__'):
        setattr(res, k, _sapphire_cow_copy(v, _seen))
    return res
  if hasattr(cls, '__slots__'):
    res = cls.__new__(cls)
    _seen[obj_id] = res
    for k in _iter_slots(cls):
      if not k.startswith('__') and hasattr(target, k):
        object.__setattr__(res, k, _sapphire_cow_copy(getattr(target, k), _seen))
    return res
  return copy.copy(target)

class _BoundProxyMethod:
  __slots__ = ('_func', '_proxy')

  def __init__(self, func, proxy):
    self._func = func
    self._proxy = proxy

  def __call__(self, *args, **kwargs):
    return self._func(self._proxy, *args, **kwargs)

class _LazyCoWProxy:
  __slots__ = ('_parent', '_name', '_target')

  def __init__(self, parent, name, target):
    if isinstance(target, _LazyCoWProxy):
      target = target._get_active()
    object.__setattr__(self, '_parent', parent)
    object.__setattr__(self, '_name', name)
    object.__setattr__(self, '_target', target)

  def _get_parent_obj(self):
    p = object.__getattribute__(self, '_parent')
    if type(p) is _LazyCoWProxy:
      return p._get_active()
    return p

  def _get_active(self):
    parent = self._get_parent_obj()
    name = object.__getattribute__(self, '_name')
    pt = type(parent)
    if pt is dict:
      return parent[name] if name in parent else object.__getattribute__(self, '_target')
    if pt is list:
      return parent[name] if 0 <= name < len(parent) else object.__getattribute__(self, '_target')
    p_dict = getattr(parent, '__dict__', None)
    if p_dict is not None:
      if name in p_dict:
        return p_dict[name]
      if '__proto__' in p_dict:
        return object.__getattribute__(self, '_target')
    if isinstance(name, str) and hasattr(parent, name):
      val = getattr(parent, name)
      if val is not None:
        return val
    return object.__getattribute__(self, '_target')

  def _ensure_cow(self):
    p = object.__getattribute__(self, '_parent')
    attr_name = object.__getattribute__(self, '_name')
    target = object.__getattribute__(self, '_target')
    if type(target) is _LazyCoWProxy:
      target = target._get_active()

    if type(p) is _LazyCoWProxy:
      parent_obj = p._ensure_cow()
    else:
      parent_obj = p

    pt = type(parent_obj)
    if pt is dict:
      if attr_name not in parent_obj or parent_obj[attr_name] is target:
        cow_val = _sapphire_cow_copy(target)
        parent_obj[attr_name] = cow_val
        return cow_val
      return parent_obj[attr_name]

    if pt is list:
      if parent_obj[attr_name] is target:
        cow_val = _sapphire_cow_copy(target)
        parent_obj[attr_name] = cow_val
        return cow_val
      return parent_obj[attr_name]

    p_dict = getattr(parent_obj, '__dict__', None)
    if p_dict is not None and '__proto__' in p_dict:
      if attr_name not in p_dict or p_dict[attr_name] is target:
        cow_val = _sapphire_cow_copy(target)
        p_dict[attr_name] = cow_val
        return cow_val
      return p_dict[attr_name]

    curr = getattr(parent_obj, attr_name, None)
    if curr is None or curr is target:
      cow_val = _sapphire_cow_copy(target)
      setattr(parent_obj, attr_name, cow_val)
      return cow_val
    return curr

  def __getattr__(self, name):
    active = self._get_active()
    val = getattr(active, name)
    if hasattr(val, '__self__') and hasattr(val, '__func__') and val.__self__ is active:
      return _BoundProxyMethod(val.__func__, self)
    if callable(val) and not isinstance(val, type):
      return val
    if not isinstance(val, (int, float, bool, str, type(None), Enum)):
      return _LazyCoWProxy(self, name, val)
    return val

  def __setattr__(self, name, value):
    if name in ('_parent', '_name', '_target'):
      object.__setattr__(self, name, value)
      return
    target_obj = self._ensure_cow()
    setattr(target_obj, name, value)

  def __getitem__(self, key):
    active = self._get_active()
    val = active[key]
    if callable(val) and not isinstance(val, type):
      return val
    if not isinstance(val, (int, float, bool, str, type(None), Enum)):
      return _LazyCoWProxy(self, key, val)
    return val

  def __setitem__(self, key, value):
    target_obj = self._ensure_cow()
    target_obj[key] = value

  def __len__(self):
    return len(self._get_active())

  def __iter__(self):
    return iter(self._get_active())

  def __repr__(self):
    return repr(self._get_active())

  def __str__(self):
    return str(self._get_active())

  def __bool__(self):
    return bool(self._get_active())

  def __call__(self, *args, **kwargs):
    return self._get_active()(*args, **kwargs)

  def __contains__(self, item):
    return item in self._get_active()

  def __eq__(self, other):
    return self._get_active() == (other._get_active() if isinstance(other, _LazyCoWProxy) else other)

  def __ne__(self, other):
    return not (self == other)

  def __lt__(self, other):
    return self._get_active() < (other._get_active() if isinstance(other, _LazyCoWProxy) else other)

  def __le__(self, other):
    return self._get_active() <= (other._get_active() if isinstance(other, _LazyCoWProxy) else other)

  def __gt__(self, other):
    return self._get_active() > (other._get_active() if isinstance(other, _LazyCoWProxy) else other)

  def __ge__(self, other):
    return self._get_active() >= (other._get_active() if isinstance(other, _LazyCoWProxy) else other)

  def __add__(self, other):
    return self._get_active() + (other._get_active() if isinstance(other, _LazyCoWProxy) else other)

  def __radd__(self, other):
    return (other._get_active() if isinstance(other, _LazyCoWProxy) else other) + self._get_active()

  def __iadd__(self, other):
    target_obj = self._ensure_cow()
    val = (other._get_active() if isinstance(other, _LazyCoWProxy) else other)
    target_obj += val
    return self

  def __sub__(self, other):
    return self._get_active() - (other._get_active() if isinstance(other, _LazyCoWProxy) else other)

  def __rsub__(self, other):
    return (other._get_active() if isinstance(other, _LazyCoWProxy) else other) - self._get_active()

  def __isub__(self, other):
    target_obj = self._ensure_cow()
    val = (other._get_active() if isinstance(other, _LazyCoWProxy) else other)
    target_obj -= val
    return self

  def __mul__(self, other):
    return self._get_active() * (other._get_active() if isinstance(other, _LazyCoWProxy) else other)

  def __rmul__(self, other):
    return (other._get_active() if isinstance(other, _LazyCoWProxy) else other) * self._get_active()

  def __imul__(self, other):
    target_obj = self._ensure_cow()
    val = (other._get_active() if isinstance(other, _LazyCoWProxy) else other)
    target_obj *= val
    return self

  def __truediv__(self, other):
    return self._get_active() / (other._get_active() if isinstance(other, _LazyCoWProxy) else other)

  def __itruediv__(self, other):
    target_obj = self._ensure_cow()
    val = (other._get_active() if isinstance(other, _LazyCoWProxy) else other)
    target_obj /= val
    return self

  def __floordiv__(self, other):
    return self._get_active() // (other._get_active() if isinstance(other, _LazyCoWProxy) else other)

  def __mod__(self, other):
    return self._get_active() % (other._get_active() if isinstance(other, _LazyCoWProxy) else other)

  def __imod__(self, other):
    target_obj = self._ensure_cow()
    val = (other._get_active() if isinstance(other, _LazyCoWProxy) else other)
    target_obj %= val
    return self

class SapphireObject:
  def __init__(self, proto=None):
    self.__dict__['__proto__'] = proto

  @classmethod
  def _from_proto(cls, proto):
    obj = cls.__new__(cls)
    obj.__dict__['__proto__'] = proto
    return obj

  def clone(self, _arena=_SP_UNSET):
    clone_obj = self.__class__._from_proto(self)
    arena = self.__dict__.get('__arena__') if _arena is _SP_UNSET else _arena
    if arena is not None:
      arena.register(clone_obj)
    return clone_obj

  def __getattr__(self, name):
    if name.startswith('__') and name.endswith('__'):
      raise AttributeError(f"Attribute '{name}' not found on {self.__class__.__name__}")
    proto = self.__dict__.get('__proto__')
    if proto is not None:
      val = getattr(proto, name)
      if callable(val) and not isinstance(val, type):
        return val
      if not isinstance(val, (int, float, bool, str, type(None), Enum)):
        return _LazyCoWProxy(self, name, val)
      return val
    raise AttributeError(f"Attribute '{name}' not found on {self.__class__.__name__}")

def _clone_helper(obj, init_fn=None, arena=None):
  if isinstance(obj, SapphireObject):
    target_arena = arena if arena is not None else obj.__dict__.get('__arena__')
    clone_obj = obj.clone(_arena=target_arena)
  else:
    if arena is None and hasattr(obj, '__arena__'):
      arena = getattr(obj, '__arena__', None)
    clone_obj = obj.clone()
    if arena is not None:
      arena.register(clone_obj)
  if init_fn:
    init_fn(clone_obj)
  return clone_obj

def _sapphire_unwrap_read(obj):
  t = type(obj)
  if t is list or t is dict:
    return obj
  while True:
    if isinstance(obj, _LazyCoWProxy):
      obj = obj._get_active()
    elif isinstance(obj, _SapphireRef):
      obj = obj._value
    elif isinstance(obj, _SapphireSharedRef):
      obj = obj._cb.value
    else:
      return obj

def _sapphire_unwrap_write(obj):
  t = type(obj)
  if t is list or t is dict:
    return obj
  while True:
    if isinstance(obj, _LazyCoWProxy):
      obj = obj._ensure_cow()
    elif isinstance(obj, _SapphireRef):
      obj = obj._value
    elif isinstance(obj, _SapphireSharedRef):
      obj = obj._cb.value
    else:
      return obj

def _sapphire_copy(val, _seen=None, _copy_refs=False):
  if isinstance(val, _SapphireSome):
    return _SapphireSome(_sapphire_copy(val.v, _seen, _copy_refs))
  if isinstance(val, _LazyCoWProxy):
    val = val._get_active()
  if isinstance(val, _SapphireRef):
    if _copy_refs:
      return _SapphireRef(_sapphire_copy(val._value, _seen, _copy_refs=True))
    return val
  if isinstance(val, (int, float, bool, str, type(None), Enum, SapphireObject, Arena, _SapphireSharedRef, _SapphireWeakRef, _SapphireCoroutine)):
    return val
  if callable(val) or isinstance(val, (type, types.ModuleType)):
    return val
  if _seen is None:
    _seen = {}
  obj_id = id(val)
  if obj_id in _seen:
    return _seen[obj_id]
  if isinstance(val, list):
    res = []
    _seen[obj_id] = res
    for item in val:
      res.append(_sapphire_copy(item, _seen, _copy_refs=_copy_refs))
    return res
  if isinstance(val, dict):
    res = {}
    _seen[obj_id] = res
    for k, v in val.items():
      res[k] = _sapphire_copy(v, _seen, _copy_refs=_copy_refs)
    return res
  cls = type(val)
  custom_copy = getattr(cls, '__copy__', None)
  if callable(custom_copy):
    res = custom_copy(val)
    _seen[obj_id] = res
    return res
  if not hasattr(cls, '__del__') and not hasattr(cls, '_sapphire_destroy'):
    if hasattr(val, '__dict__'):
      res = copy.copy(val)
      _seen[obj_id] = res
      for k, v in val.__dict__.items():
        res.__dict__[k] = _sapphire_copy(v, _seen, _copy_refs=_copy_refs)
      return res
    if hasattr(cls, '__slots__'):
      res = cls.__new__(cls)
      _seen[obj_id] = res
      for k in _iter_slots(cls):
        if hasattr(val, k):
          object.__setattr__(res, k, _sapphire_copy(getattr(val, k), _seen, _copy_refs=_copy_refs))
      return res
  return val

def _sapphire_string_split(s, sep=None):
  if s is None:
    return []
  if sep == "":
    return list(s)
  return s.split(sep)

def _sapphire_string_find(s, sub, start=0, reverse=False):
  if s is None or sub is None:
    return None
  if reverse:
    res = s.rfind(sub, start)
  else:
    res = s.find(sub, start)
  return None if res == -1 else res

def _sapphire_string_to_int(s, radix=10):
  s = _sapphire_unwrap_read(s)
  if s is None:
    return None
  try:
    return int(s, radix)
  except (ValueError, TypeError):
    return None

def _sapphire_string_to_float(s):
  s = _sapphire_unwrap_read(s)
  if s is None:
    return None
  try:
    return float(s)
  except (ValueError, TypeError):
    return None

def _sapphire_string_to_bool(s):
  s = _sapphire_unwrap_read(s)
  if not isinstance(s, str):
    return None
  val = s.strip().lower()
  if val == "true":
    return True
  if val == "false":
    return False
  return None

def _sapphire_string_from(val):
  val = _sapphire_unwrap_read(val)
  if val is True:
    return "true"
  if val is False:
    return "false"
  if isinstance(val, Enum):
    return str(val.value)
  return str(val)

def _sapphire_enum_from(enum_cls, val):
  if val is None:
    return None
  try:
    return enum_cls(val)
  except ValueError:
    if isinstance(val, str):
      try:
        return enum_cls[val]
      except KeyError:
        return None
    return None

def _sapphire_array_map(arr, fn, in_place=False):
  arr = _sapphire_unwrap_write(arr) if in_place else _sapphire_unwrap_read(arr)
  if in_place:
    for i in range(len(arr)):
      arr[i] = fn(arr[i])
    return arr
  return [fn(x) for x in arr]

def _sapphire_array_filter(arr, fn, in_place=False):
  arr = _sapphire_unwrap_write(arr) if in_place else _sapphire_unwrap_read(arr)
  if in_place:
    filtered = [x for x in arr if fn(x)]
    arr[:] = filtered
    return arr
  return [x for x in arr if fn(x)]

def _sapphire_array_reduce(arr, initial, fn, reverse=False):
  arr = _sapphire_unwrap_read(arr)
  items = reversed(arr) if reverse else arr
  acc = initial
  for x in items:
    acc = fn(acc, x)
  return acc

def _sapphire_array_contains(arr, element):
  arr = _sapphire_unwrap_read(arr)
  return element in arr

def _sapphire_array_reverse(arr, in_place=False):
  arr = _sapphire_unwrap_write(arr) if in_place else _sapphire_unwrap_read(arr)
  if in_place:
    arr.reverse()
    return arr
  return list(reversed(arr))

def _sapphire_array_slice(arr, start, end=None):
  arr = _sapphire_unwrap_read(arr)
  if end is None:
    return list(arr[start:])
  return list(arr[start:end])

def _sapphire_array_sort(arr, by=None, reverse=False, in_place=False):
  arr = _sapphire_unwrap_write(arr) if in_place else _sapphire_unwrap_read(arr)
  if by is None:
    has_nan = False
    for x in arr:
      if type(x) is float and x != x:
        has_nan = True
        break
    if not has_nan:
      if in_place:
        arr.sort(reverse=reverse)
        return arr
      return sorted(arr, reverse=reverse)
    nums = [x for x in arr if not (type(x) is float and x != x)]
    nans = [x for x in arr if type(x) is float and x != x]
    nums.sort(reverse=reverse)
    res = (nans + nums) if reverse else (nums + nans)
    if in_place:
      arr[:] = res
      return arr
    return res
  global _cmp_to_key
  if _cmp_to_key is None:
    from functools import cmp_to_key as _ctk
    _cmp_to_key = _ctk
  key_fn = _cmp_to_key(by)
  if in_place:
    arr.sort(key=key_fn, reverse=reverse)
    return arr
  return sorted(arr, key=key_fn, reverse=reverse)

def _sapphire_array_join(arr, sep=", "):
  arr = _sapphire_unwrap_read(arr)
  return sep.join([x if type(x) is str else _sapphire_string_from(x) for x in arr])

def _sapphire_array_push(arr, element):
  arr = _sapphire_unwrap_write(arr)
  arr.append(element)
  return element

def _sapphire_array_pop(arr):
  arr = _sapphire_unwrap_write(arr)
  if not arr:
    return None
  return arr.pop()

def _sapphire_array_insert(arr, index, element):
  arr = _sapphire_unwrap_write(arr)
  idx = len(arr) + index if index < 0 else index
  if idx < 0:
    idx = 0
  elif idx > len(arr):
    idx = len(arr)
  arr.insert(idx, element)
  return element

def _sapphire_array_remove(arr, index):
  arr = _sapphire_unwrap_write(arr)
  idx = len(arr) + index if index < 0 else index
  if 0 <= idx < len(arr):
    return arr.pop(idx)
  return None

def _sapphire_array_clear(arr):
  arr = _sapphire_unwrap_write(arr)
  arr.clear()

def _sapphire_array_swap(arr, i, j):
  arr = _sapphire_unwrap_write(arr)
  n = len(arr)
  idx_i = n + i if i < 0 else i
  idx_j = n + j if j < 0 else j
  if 0 <= idx_i < n and 0 <= idx_j < n:
    arr[idx_i], arr[idx_j] = arr[idx_j], arr[idx_i]

def _sapphire_map_size(m):
  m = _sapphire_unwrap_read(m)
  return len(m)

def _sapphire_map_empty(m):
  m = _sapphire_unwrap_read(m)
  return len(m) == 0

def _sapphire_map_contains(m, k):
  m = _sapphire_unwrap_read(m)
  return k in m

def _sapphire_map_keys(m):
  m = _sapphire_unwrap_read(m)
  return list(dict.keys(m)) if isinstance(m, dict) else list(m.keys())

def _sapphire_map_values(m):
  m = _sapphire_unwrap_read(m)
  return list(dict.values(m)) if isinstance(m, dict) else list(m.values())

def _sapphire_map_insert(m, k, v):
  m = _sapphire_unwrap_write(m)
  m[k] = v
  return v

def _sapphire_map_get_or_insert(m, k, default):
  m = _sapphire_unwrap_write(m)
  if k in m:
    return m[k]
  m[k] = default
  return default

def _sapphire_map_remove(m, k):
  m = _sapphire_unwrap_write(m)
  return dict.pop(m, k, None) if isinstance(m, dict) else m.pop(k, None)

def _sapphire_map_remove_opt(m, k):
  m = _sapphire_unwrap_write(m)
  if k in m:
    val = dict.pop(m, k) if isinstance(m, dict) else m.pop(k)
    return _SapphireSome(val)
  return None

def _sapphire_array_idx(index):
  if index < 0:
    raise IndexError(f"Array index out of bounds: {index}")
  return index

def _sapphire_array_get(arr, index):
  arr = _sapphire_unwrap_read(arr)
  if arr is None:
    return None
  if 0 <= index < len(arr):
    return arr[index]
  return None

def _sapphire_array_get_opt(arr, index):
  arr = _sapphire_unwrap_read(arr)
  if arr is None:
    return None
  if 0 <= index < len(arr):
    return _SapphireSome(arr[index])
  return None

def _sapphire_array_first(arr):
  arr = _sapphire_unwrap_read(arr)
  if arr is None or len(arr) == 0:
    return None
  return arr[0]

def _sapphire_array_first_opt(arr):
  arr = _sapphire_unwrap_read(arr)
  if arr is None or len(arr) == 0:
    return None
  return _SapphireSome(arr[0])

def _sapphire_array_last(arr):
  arr = _sapphire_unwrap_read(arr)
  if arr is None or len(arr) == 0:
    return None
  return arr[-1]

def _sapphire_array_last_opt(arr):
  arr = _sapphire_unwrap_read(arr)
  if arr is None or len(arr) == 0:
    return None
  return _SapphireSome(arr[-1])

def _sapphire_array_pop_opt(arr):
  arr = _sapphire_unwrap_write(arr)
  if not arr:
    return None
  return _SapphireSome(arr.pop())

def _sapphire_array_remove_opt(arr, index):
  arr = _sapphire_unwrap_write(arr)
  idx = len(arr) + index if index < 0 else index
  if 0 <= idx < len(arr):
    return _SapphireSome(arr.pop(idx))
  return None

def _sapphire_map_get(m, key):
  m = _sapphire_unwrap_read(m)
  if m is None or not isinstance(m, dict):
    return None
  return dict.get(m, key, None)

def _sapphire_map_get_opt(m, key):
  m = _sapphire_unwrap_read(m)
  if m is None or not isinstance(m, dict):
    return None
  if key in m:
    return _SapphireSome(m[key])
  return None

def _sapphire_map_clear(m):
  m = _sapphire_unwrap_write(m)
  if isinstance(m, dict):
    dict.clear(m)
  else:
    m.clear()

class _SapphireRef:
  __slots__ = ('_value', '_sapphire_disposed_')

  def __init__(self, value):
    object.__setattr__(self, '_value', value)
    object.__setattr__(self, '_sapphire_disposed_', False)

  def __getattr__(self, name):
    return getattr(self._value, name)

  def __setattr__(self, name, val):
    if name in ('_value', '_sapphire_disposed_'):
      object.__setattr__(self, name, val)
    else:
      setattr(self._value, name, val)

  def __len__(self):
    return len(self._value)

  def __getitem__(self, key):
    return self._value[key]

  def __setitem__(self, key, val):
    self._value[key] = val

  def __iter__(self):
    return iter(self._value)

  def __contains__(self, item):
    return item in self._value

  def __del__(self):
    if object.__getattribute__(self, '_sapphire_disposed_'):
      return
    object.__setattr__(self, '_sapphire_disposed_', True)
    val = object.__getattribute__(self, '_value')
    object.__setattr__(self, '_value', None)
    if _sapphire_del is not None:
      _sapphire_del(val)

  def __repr__(self):
    return f"Ref({self._value!r})"

class _SapphireSharedControlBlock:
  __slots__ = ('value', 'strong_count', 'weak_count')

  def __init__(self, value):
    self.value = value
    self.strong_count = 1
    self.weak_count = 0

class _SapphireSharedRef:
  __slots__ = ('_cb', '_sapphire_disposed_')

  def __init__(self, target):
    object.__setattr__(self, '_sapphire_disposed_', False)
    if isinstance(target, _SapphireRef):
      val = object.__getattribute__(target, '_value')
      object.__setattr__(target, '_sapphire_disposed_', True)
      object.__setattr__(target, '_value', None)
      object.__setattr__(self, '_cb', _SapphireSharedControlBlock(val))
    elif isinstance(target, _SapphireSharedControlBlock):
      object.__setattr__(self, '_cb', target)
    else:
      object.__setattr__(self, '_cb', _SapphireSharedControlBlock(target))

  def share(self):
    self._cb.strong_count += 1
    return _SapphireSharedRef(self._cb)

  def downgrade(self):
    self._cb.weak_count += 1
    return _SapphireWeakRef(self._cb)

  def __getattr__(self, name):
    return getattr(self._cb.value, name)

  def __setattr__(self, name, val):
    if name in ('_cb', '_sapphire_disposed_'):
      object.__setattr__(self, name, val)
    else:
      setattr(self._cb.value, name, val)

  def __len__(self):
    return len(self._cb.value)

  def __getitem__(self, key):
    return self._cb.value[key]

  def __setitem__(self, key, val):
    self._cb.value[key] = val

  def __iter__(self):
    return iter(self._cb.value)

  def __contains__(self, item):
    return item in self._cb.value

  def __del__(self):
    if object.__getattribute__(self, '_sapphire_disposed_'):
      return
    object.__setattr__(self, '_sapphire_disposed_', True)
    cb = object.__getattribute__(self, '_cb')
    if cb is not None:
      cb.strong_count -= 1
      if cb.strong_count == 0:
        val = cb.value
        cb.value = None
        if _sapphire_del is not None:
          _sapphire_del(val)

  def __repr__(self):
    return f"SharedRef({self._cb.value!r})"

class _SapphireWeakRef:
  __slots__ = ('_cb',)

  def __init__(self, cb):
    self._cb = cb

  def upgrade(self):
    if self._cb is not None and self._cb.strong_count > 0:
      self._cb.strong_count += 1
      return _SapphireSharedRef(self._cb)
    return None

  def __repr__(self):
    return f"WeakRef({self._cb.value!r})" if (self._cb and self._cb.strong_count > 0) else "WeakRef(expired)"

def Ref(val):
  return _SapphireRef(val)

def SharedRef(val):
  return _SapphireSharedRef(val)

def _sapphire_import_local(mod_path, base_file=None):
  import importlib
  import importlib.util
  import os
  import sys

  cache_key = f"_sp_mod_{mod_path}"
  if cache_key in sys.modules:
    return sys.modules[cache_key]
  rel_parts = mod_path.split(".")
  search_dirs = []
  if base_file:
    base_dir = os.path.dirname(os.path.abspath(base_file))
    search_dirs.append(base_dir)
  stdlib_roots = tuple(
    os.path.abspath(p)
    for p in (sys.prefix, getattr(sys, "base_prefix", sys.prefix))
    if p
  )
  for p in sys.path:
    if not p:
      continue
    abs_p = os.path.abspath(p)
    if any(abs_p == r or abs_p.startswith(r + os.sep) for r in stdlib_roots):
      continue
    if abs_p not in search_dirs:
      search_dirs.append(abs_p)
  for root in search_dirs:
    cands = (
      os.path.join(root, *rel_parts[:-1], f"_sp_mod_{rel_parts[-1]}.py"),
      os.path.join(root, *rel_parts) + ".py",
    )
    for cand in cands:
      if os.path.isfile(cand):
        spec = importlib.util.spec_from_file_location(cache_key, cand)
        if spec is not None and spec.loader is not None:
          mod = importlib.util.module_from_spec(spec)
          sys.modules[cache_key] = mod
          try:
            spec.loader.exec_module(mod)
          except Exception:
            sys.modules.pop(cache_key, None)
            raise
          return mod
  return importlib.import_module(mod_path)
"""

RUNTIME_PREAMBLE = PYTHON_RUNTIME_PREAMBLE

PYTHON_RUNTIME_MODULE_IMPORT = """# Sapphire Runtime Module Import
import sys

if '_sapphire_runtime' not in sys.modules:
  import os
  _curr_dir = os.path.dirname(os.path.abspath(__file__)) if '__file__' in globals() else os.getcwd()
  if _curr_dir not in sys.path:
    sys.path.insert(0, _curr_dir)
  _parent_dir = os.path.dirname(_curr_dir)
  for _cand in [os.path.join(_curr_dir, "lib"), os.path.join(_parent_dir, "lib"), os.path.join(_parent_dir, "sapphire", "lib"), _parent_dir]:
    if os.path.isdir(_cand) and _cand not in sys.path:
      sys.path.insert(0, _cand)

from _sapphire_runtime import *
"""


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
