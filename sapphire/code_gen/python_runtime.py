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
"""

_PYTHON_RUNTIME_BODY = """_SP_UNSET = _sp_builtins.object()
_cmp_to_key = None

def _sapphire_div(a, b):
  if _sp_builtins.type(a) is _sp_builtins.int and _sp_builtins.type(b) is _sp_builtins.int:
    if (a < 0) != (b < 0):
      return -(-a // b) if a < 0 else -(a // -b)
    return a // b
  return _sp_builtins.int(a / b)

def _sapphire_mod(a, b):
  if b == 0:
    raise _sp_builtins.ZeroDivisionError("integer modulo by zero")
  return a - _sapphire_div(a, b) * b

def _sapphire_fdiv(a, b):
  if b == 0.0:
    if a == 0.0 or a != a:
      return _sp_builtins.float("nan")
    sign = _sp_math.copysign(1.0, a) * _sp_math.copysign(1.0, b)
    return _sp_math.copysign(_sp_builtins.float("inf"), sign)
  return a / b

def _sapphire_fmod(a, b):
  if b == 0.0 or a != a or b != b or _sp_math.isinf(a):
    return _sp_builtins.float("nan")
  return _sp_math.fmod(a, b)

def _sapphire_cast_int(v):
  if _sp_builtins.isinstance(v, _sp_builtins.float):
    if not _sp_math.isfinite(v):
      raise _sp_builtins.ValueError("Cannot convert non-finite float (NaN or Inf) to int")
    if v < -9223372036854775808.0 or v >= 9223372036854775808.0:
      raise _sp_builtins.OverflowError("Cannot convert out-of-range float to 64-bit int")
  return _sp_builtins.int(v)

def _sapphire_assert(cond, msg="assertion failed"):
  if not cond:
    raise _sp_builtins.AssertionError(msg)

def _sapphire_string_contains(s, sub):
  return sub in s

class _SapphireSome:
  __slots__ = ("v",)

  def __init__(self, v):
    self.v = v

  def __eq__(self, other):
    if _sp_builtins.type(other) is _LazyCoWProxy:
      other = other._sapphire_get_active_()
    return _sp_builtins.isinstance(other, _SapphireSome) and _sapphire_eq(self.v, other.v)

  def __repr__(self):
    return _sp_builtins.repr(self.v)

  def __str__(self):
    return _sapphire_string_from(self.v)

def _sapphire_retain_shared_ref(val):
  if _sp_builtins.isinstance(val, _SapphireSharedRef):
    return val.share()
  if _sp_builtins.isinstance(val, _SapphireSome):
    return _SapphireSome(_sapphire_retain_shared_ref(val.v))
  return val

class _SapphireCoroutine:
  __slots__ = ('_fn', '_args', '_kwargs', '_gen', '_done', '_retained', '_sapphire_disposed_')

  def __init__(self, fn, *args, **kwargs):
    self._fn = fn
    retained = []
    new_args = []
    for a in args:
      ra = _sapphire_retain_shared_ref(a)
      if ra is not a:
        retained.append(ra)
      new_args.append(ra)
    self._args = _sp_builtins.tuple(new_args)
    self._kwargs = kwargs
    self._retained = retained
    self._sapphire_disposed_ = False
    self._gen = None
    self._done = False
    self.reset()

  def step(self):
    if self._done:
      return None
    try:
      return _sp_builtins.next(self._gen)
    except _sp_builtins.StopIteration:
      self._done = True
      return None

  def step_opt(self):
    if self._done:
      return None
    try:
      return _SapphireSome(_sp_builtins.next(self._gen))
    except _sp_builtins.StopIteration:
      self._done = True
      return None

  def is_done(self):
    return self._done

  def reset(self):
    self._gen = self._fn(*self._args, **self._kwargs)
    self._done = False

  def __del__(self):
    if _sp_builtins is None or self._sapphire_disposed_:
      return
    self._sapphire_disposed_ = True
    retained = self._retained
    self._retained = ()
    if _sapphire_del is not None:
      for r in retained:
        _sapphire_del(r)

class Arena:
  __slots__ = ('_objects', '_sapphire_disposed_')

  def __init__(self):
    self._objects = {}
    self._sapphire_disposed_ = False

  @_sp_builtins.property
  def objects(self):
    return _sp_builtins.list(self._objects.values())

  def register(self, obj):
    oid = _sp_builtins.id(obj)
    obj_dict = _sp_builtins.getattr(obj, '__dict__', None)
    prev = obj_dict.get('__arena__') if obj_dict is not None else _sp_builtins.getattr(obj, '__arena__', None)
    if prev is not None and prev is not self:
      prev._objects.pop(oid, None)
    if oid not in self._objects:
      self._objects[oid] = obj
    if obj_dict is not None:
      obj_dict['__arena__'] = self
    else:
      try:
        _sp_builtins.object.__setattr__(obj, '__arena__', self)
      except _sp_builtins.AttributeError:
        pass
    return obj

  def destroy(self):
    if self._sapphire_disposed_:
      return
    self._sapphire_disposed_ = True
    objs = _sp_builtins.list(self._objects.values())
    self._objects.clear()
    for obj in _sp_builtins.reversed(objs):
      _sapphire_del(obj)
      if _sp_builtins.isinstance(obj, SapphireObject):
        obj_dict = obj.__dict__
        is_clone = obj_dict.get('__proto__') is not None
        for k in _sp_builtins.list(obj_dict.keys()):
          if k in ('__proto__', '__arena__', '_sapphire_disposed_'):
            continue
          val = obj_dict.pop(k, None) if is_clone else obj_dict.get(k)
          if _sp_builtins.isinstance(val, (_SapphireSharedRef, _SapphireRef, Arena, _sp_builtins.list, _sp_builtins.dict, _SapphireSome)):
            obj_dict.pop(k, None)
            _sapphire_del(val)
          elif val is not None and (
            _sp_builtins.hasattr(_sp_builtins.type(val), '_sapphire_destroy')
            or _sp_builtins.hasattr(_sp_builtins.type(val), '__del__')
          ):
            obj_dict.pop(k, None)
            _sapphire_del(val)

  def __del__(self):
    self.destroy()

  def __enter__(self):
    return self

  def __exit__(self, exc_type, exc_val, exc_tb):
    self.destroy()

def _sapphire_del(obj):
  while _sp_builtins.isinstance(obj, _SapphireSome):
    obj = obj.v
  if obj is None:
    return
  cls = _sp_builtins.type(obj)
  if cls is _sp_builtins.list:
    # Snapshot and clear before tearing down elements in reverse LIFO order so
    # disposal is idempotent and matches native Array release semantics.
    items = _sp_builtins.list(obj)
    obj.clear()
    for item in _sp_builtins.reversed(items):
      _sapphire_del(item)
    return
  if cls is _sp_builtins.dict:
    vals = _sp_builtins.list(obj.values())
    obj.clear()
    for val in _sp_builtins.reversed(vals):
      _sapphire_del(val)
    return
  if cls is Arena:
    obj.destroy()
    return
  destroy_fn = _sp_builtins.getattr(cls, '_sapphire_destroy', None)
  if destroy_fn is not None:
    d = _sp_builtins.getattr(obj, '__dict__', None)
    if d is not None:
      if d.get('_sapphire_disposed_', False):
        return
    elif obj._sapphire_disposed_:
      return
    destroy_fn(obj)
    return
  d = _sp_builtins.getattr(obj, '__dict__', None)
  if d is not None:
    if d.get('_sapphire_disposed_', False):
      return
  elif _sp_builtins.getattr(obj, '_sapphire_disposed_', False):
    return
  del_fn = _sp_builtins.getattr(cls, '__del__', None)
  if del_fn is not None:
    del_fn(obj)

def _sapphire_del_attr(obj, name):
  if _sp_builtins.type(obj) is _LazyCoWProxy:
    obj = obj._sapphire_ensure_cow_()
  if _sp_builtins.isinstance(obj, SapphireObject):
    d = obj.__dict__
    if d.get('__proto__') is not None and name not in d:
      return
  _sapphire_del(_sp_builtins.getattr(obj, name, None))

def _sapphire_del_item(container, key):
  if _sp_builtins.type(container) is _LazyCoWProxy:
    container = container._sapphire_ensure_cow_()
  c = _sapphire_unwrap_write(container)
  if _sp_builtins.isinstance(c, _sp_builtins.dict):
    if key in c:
      _sapphire_del(c[key])
  elif _sp_builtins.isinstance(c, _sp_builtins.list):
    n = _sp_builtins.len(c)
    idx = n + key if key < 0 else key
    if 0 <= idx < n:
      _sapphire_del(c[idx])

def _iter_slots(cls):
  for base in cls.__mro__:
    slots = base.__dict__.get('__slots__')
    if slots:
      if _sp_builtins.isinstance(slots, _sp_builtins.str):
        yield slots
      else:
        yield from slots

_SP_INTERNAL_STRUCT_FIELDS = ('_sapphire_disposed_', '_sapphire_destroyed_classes_')

def _sapphire_eq(a, b):
  if _sp_builtins.type(a) is _LazyCoWProxy:
    a = a._sapphire_get_active_()
  if _sp_builtins.type(b) is _LazyCoWProxy:
    b = b._sapphire_get_active_()
  ta = _sp_builtins.type(a)
  tb = _sp_builtins.type(b)
  if ta is _SapphireSome or tb is _SapphireSome:
    return ta is _SapphireSome and tb is _SapphireSome and _sapphire_eq(a.v, b.v)
  if ta is _sp_builtins.list and tb is _sp_builtins.list:
    if _sp_builtins.len(a) != _sp_builtins.len(b):
      return False
    for i in _sp_builtins.range(_sp_builtins.len(a)):
      if not _sapphire_eq(a[i], b[i]):
        return False
    return True
  if ta is _sp_builtins.dict and tb is _sp_builtins.dict:
    if _sp_builtins.len(a) != _sp_builtins.len(b):
      return False
    for k, va in a.items():
      if k not in b or not _sapphire_eq(va, b[k]):
        return False
    return True
  return a == b

def _sapphire_struct_eq(a, b):
  d_a = _sp_builtins.getattr(a, '__dict__', None)
  if d_a is not None:
    d_b = b.__dict__
    for k, va in d_a.items():
      if k in _SP_INTERNAL_STRUCT_FIELDS:
        continue
      if k not in d_b or not _sapphire_eq(va, d_b[k]):
        return False
    for k in d_b:
      if k not in _SP_INTERNAL_STRUCT_FIELDS and k not in d_a:
        return False
  for slot in _iter_slots(_sp_builtins.type(a)):
    if slot in _SP_INTERNAL_STRUCT_FIELDS:
      continue
    if not _sapphire_eq(_sp_builtins.getattr(a, slot, _SP_UNSET), _sp_builtins.getattr(b, slot, _SP_UNSET)):
      return False
  return True

def _inherit_multi_py(cls, *bases):
  for base in bases:
    for b in base.__mro__:
      if b is _sp_builtins.object:
        continue
      for k, v in b.__dict__.items():
        if k.startswith('__') and k.endswith('__') and k != '__del__':
          continue
        if k in ('_init_fields', '_init_sapphire'):
          continue
        if _sp_builtins.isinstance(v, (_sp_types.MemberDescriptorType, _sp_types.GetSetDescriptorType)):
          continue
        if k not in cls.__dict__:
          _sp_builtins.setattr(cls, k, v)

def _sapphire_cow_copy(target, _seen=None):
  if _sp_builtins.isinstance(target, _SapphireSome):
    return _SapphireSome(_sapphire_cow_copy(target.v, _seen))
  if _sp_builtins.isinstance(target, _LazyCoWProxy):
    target = target._sapphire_get_active_()
  if _sp_builtins.isinstance(target, (_sp_builtins.int, _sp_builtins.float, _sp_builtins.bool, _sp_builtins.str, _sp_builtins.type(None), _SpEnum)):
    return target
  if _sp_builtins.isinstance(target, _SapphireSharedRef):
    return target.share()
  if _sp_builtins.isinstance(target, _SapphireWeakRef):
    cb = _sp_builtins.object.__getattribute__(target, '_sapphire_wref_cb_')
    if cb is not None:
      cb.weak_count += 1
    return _SapphireWeakRef(cb)
  if _sp_builtins.isinstance(target, (Arena, _SapphireCoroutine, _SapphireRef)):
    return target
  if _sp_builtins.isinstance(target, SapphireObject):
    return target.clone()
  if _sp_builtins.callable(target) or _sp_builtins.isinstance(target, (_sp_builtins.type, _sp_types.ModuleType)):
    return target
  if _seen is None:
    _seen = {}
  obj_id = _sp_builtins.id(target)
  if obj_id in _seen:
    return _seen[obj_id]
  if _sp_builtins.isinstance(target, _sp_builtins.list):
    res = []
    _seen[obj_id] = res
    for item in target:
      res.append(_sapphire_cow_copy(item, _seen))
    return res
  if _sp_builtins.isinstance(target, _sp_builtins.dict):
    res = {}
    _seen[obj_id] = res
    for k, v in target.items():
      res[k] = _sapphire_cow_copy(v, _seen)
    return res
  cls = _sp_builtins.type(target)
  custom_copy = _sp_builtins.getattr(cls, '__copy__', None)
  if _sp_builtins.callable(custom_copy):
    res = custom_copy(target)
    _seen[obj_id] = res
    return res
  if _sp_builtins.hasattr(cls, '__del__'):
    return target
  if _sp_builtins.hasattr(target, '__dict__'):
    res = _sp_copy.copy(target)
    _seen[obj_id] = res
    for k, v in _sp_builtins.list(res.__dict__.items()):
      if not k.startswith('__'):
        _sp_builtins.setattr(res, k, _sapphire_cow_copy(v, _seen))
    return res
  if _sp_builtins.hasattr(cls, '__slots__'):
    res = cls.__new__(cls)
    _seen[obj_id] = res
    for k in _iter_slots(cls):
      if not k.startswith('__') and _sp_builtins.hasattr(target, k):
        _sp_builtins.object.__setattr__(res, k, _sapphire_cow_copy(_sp_builtins.getattr(target, k), _seen))
    return res
  return _sp_copy.copy(target)

class _BoundProxyMethod:
  __slots__ = ('_func', '_proxy')

  def __init__(self, func, proxy):
    self._func = func
    self._proxy = proxy

  def __call__(self, *args, **kwargs):
    return self._func(self._proxy, *args, **kwargs)

class _LazyCoWProxy:
  __slots__ = ('_sapphire_proxy_parent_', '_sapphire_proxy_name_', '_sapphire_proxy_target_')

  def __init__(self, parent, name, target):
    if _sp_builtins.isinstance(target, _LazyCoWProxy):
      target = target._sapphire_get_active_()
    _sp_builtins.object.__setattr__(self, '_sapphire_proxy_parent_', parent)
    _sp_builtins.object.__setattr__(self, '_sapphire_proxy_name_', name)
    _sp_builtins.object.__setattr__(self, '_sapphire_proxy_target_', target)

  def _sapphire_get_parent_(self):
    p = _sp_builtins.object.__getattribute__(self, '_sapphire_proxy_parent_')
    if _sp_builtins.type(p) is _LazyCoWProxy:
      return p._sapphire_get_active_()
    return p

  def _sapphire_get_active_(self):
    parent = self._sapphire_get_parent_()
    name = _sp_builtins.object.__getattribute__(self, '_sapphire_proxy_name_')
    pt = _sp_builtins.type(parent)
    if pt is _sp_builtins.dict:
      return parent[name] if name in parent else _sp_builtins.object.__getattribute__(self, '_sapphire_proxy_target_')
    if pt is _sp_builtins.list:
      return parent[name] if 0 <= name < _sp_builtins.len(parent) else _sp_builtins.object.__getattribute__(self, '_sapphire_proxy_target_')
    p_dict = _sp_builtins.getattr(parent, '__dict__', None)
    if p_dict is not None:
      if name in p_dict:
        return p_dict[name]
      if '__proto__' in p_dict:
        return _sp_builtins.object.__getattribute__(self, '_sapphire_proxy_target_')
    if _sp_builtins.isinstance(name, _sp_builtins.str) and _sp_builtins.hasattr(parent, name):
      val = _sp_builtins.getattr(parent, name)
      if val is not None:
        return val
    return _sp_builtins.object.__getattribute__(self, '_sapphire_proxy_target_')

  def _sapphire_ensure_cow_(self):
    p = _sp_builtins.object.__getattribute__(self, '_sapphire_proxy_parent_')
    attr_name = _sp_builtins.object.__getattribute__(self, '_sapphire_proxy_name_')
    target = _sp_builtins.object.__getattribute__(self, '_sapphire_proxy_target_')
    if _sp_builtins.type(target) is _LazyCoWProxy:
      target = target._sapphire_get_active_()

    if _sp_builtins.type(p) is _LazyCoWProxy:
      parent_obj = p._sapphire_ensure_cow_()
    else:
      parent_obj = p

    pt = _sp_builtins.type(parent_obj)
    if pt is _sp_builtins.dict:
      if attr_name not in parent_obj or parent_obj[attr_name] is target:
        cow_val = _sapphire_cow_copy(target)
        parent_obj[attr_name] = cow_val
        return cow_val
      return parent_obj[attr_name]

    if pt is _sp_builtins.list:
      if parent_obj[attr_name] is target:
        cow_val = _sapphire_cow_copy(target)
        parent_obj[attr_name] = cow_val
        return cow_val
      return parent_obj[attr_name]

    p_dict = _sp_builtins.getattr(parent_obj, '__dict__', None)
    if p_dict is not None and '__proto__' in p_dict:
      if attr_name not in p_dict or p_dict[attr_name] is target:
        cow_val = _sapphire_cow_copy(target)
        p_dict[attr_name] = cow_val
        return cow_val
      return p_dict[attr_name]

    curr = _sp_builtins.getattr(parent_obj, attr_name, None)
    if curr is None or curr is target:
      cow_val = _sapphire_cow_copy(target)
      _sp_builtins.setattr(parent_obj, attr_name, cow_val)
      return cow_val
    return curr

  def __getattr__(self, name):
    active = self._sapphire_get_active_()
    val = _sp_builtins.getattr(active, name)
    if _sp_builtins.hasattr(val, '__self__') and _sp_builtins.hasattr(val, '__func__') and val.__self__ is active:
      return _BoundProxyMethod(val.__func__, self)
    if _sp_builtins.callable(val) and not _sp_builtins.isinstance(val, _sp_builtins.type):
      return val
    if not _sp_builtins.isinstance(val, (_sp_builtins.int, _sp_builtins.float, _sp_builtins.bool, _sp_builtins.str, _sp_builtins.type(None), _SpEnum)):
      return _LazyCoWProxy(self, name, val)
    return val

  def __setattr__(self, name, value):
    if name in ('_sapphire_proxy_parent_', '_sapphire_proxy_name_', '_sapphire_proxy_target_'):
      _sp_builtins.object.__setattr__(self, name, value)
      return
    if _sp_builtins.type(value) is _LazyCoWProxy:
      value = value._sapphire_get_active_()
    target_obj = self._sapphire_ensure_cow_()
    _sp_builtins.setattr(target_obj, name, value)

  def __getitem__(self, key):
    active = self._sapphire_get_active_()
    val = active[key]
    if _sp_builtins.callable(val) and not _sp_builtins.isinstance(val, _sp_builtins.type):
      return val
    if not _sp_builtins.isinstance(val, (_sp_builtins.int, _sp_builtins.float, _sp_builtins.bool, _sp_builtins.str, _sp_builtins.type(None), _SpEnum)):
      return _LazyCoWProxy(self, key, val)
    return val

  def __setitem__(self, key, value):
    if _sp_builtins.type(value) is _LazyCoWProxy:
      value = value._sapphire_get_active_()
    target_obj = self._sapphire_ensure_cow_()
    target_obj[key] = value

  def __len__(self):
    return _sp_builtins.len(self._sapphire_get_active_())

  def __iter__(self):
    return _sp_builtins.iter(self._sapphire_get_active_())

  def __repr__(self):
    return _sp_builtins.repr(self._sapphire_get_active_())

  def __str__(self):
    return _sp_builtins.str(self._sapphire_get_active_())

  def __bool__(self):
    return _sp_builtins.bool(self._sapphire_get_active_())

  def __call__(self, *args, **kwargs):
    return self._sapphire_get_active_()(*args, **kwargs)

  def __contains__(self, item):
    return item in self._sapphire_get_active_()

  def __eq__(self, other):
    return _sapphire_eq(self._sapphire_get_active_(), other._sapphire_get_active_() if _sp_builtins.isinstance(other, _LazyCoWProxy) else other)

  def __ne__(self, other):
    return not (self == other)

  def __lt__(self, other):
    return self._sapphire_get_active_() < (other._sapphire_get_active_() if _sp_builtins.isinstance(other, _LazyCoWProxy) else other)

  def __le__(self, other):
    return self._sapphire_get_active_() <= (other._sapphire_get_active_() if _sp_builtins.isinstance(other, _LazyCoWProxy) else other)

  def __gt__(self, other):
    return self._sapphire_get_active_() > (other._sapphire_get_active_() if _sp_builtins.isinstance(other, _LazyCoWProxy) else other)

  def __ge__(self, other):
    return self._sapphire_get_active_() >= (other._sapphire_get_active_() if _sp_builtins.isinstance(other, _LazyCoWProxy) else other)

  def __add__(self, other):
    return self._sapphire_get_active_() + (other._sapphire_get_active_() if _sp_builtins.isinstance(other, _LazyCoWProxy) else other)

  def __radd__(self, other):
    return (other._sapphire_get_active_() if _sp_builtins.isinstance(other, _LazyCoWProxy) else other) + self._sapphire_get_active_()

  def __iadd__(self, other):
    target_obj = self._sapphire_ensure_cow_()
    val = (other._sapphire_get_active_() if _sp_builtins.isinstance(other, _LazyCoWProxy) else other)
    target_obj += val
    return self

  def __sub__(self, other):
    return self._sapphire_get_active_() - (other._sapphire_get_active_() if _sp_builtins.isinstance(other, _LazyCoWProxy) else other)

  def __rsub__(self, other):
    return (other._sapphire_get_active_() if _sp_builtins.isinstance(other, _LazyCoWProxy) else other) - self._sapphire_get_active_()

  def __isub__(self, other):
    target_obj = self._sapphire_ensure_cow_()
    val = (other._sapphire_get_active_() if _sp_builtins.isinstance(other, _LazyCoWProxy) else other)
    target_obj -= val
    return self

  def __mul__(self, other):
    return self._sapphire_get_active_() * (other._sapphire_get_active_() if _sp_builtins.isinstance(other, _LazyCoWProxy) else other)

  def __rmul__(self, other):
    return (other._sapphire_get_active_() if _sp_builtins.isinstance(other, _LazyCoWProxy) else other) * self._sapphire_get_active_()

  def __imul__(self, other):
    target_obj = self._sapphire_ensure_cow_()
    val = (other._sapphire_get_active_() if _sp_builtins.isinstance(other, _LazyCoWProxy) else other)
    target_obj *= val
    return self

  def __truediv__(self, other):
    return self._sapphire_get_active_() / (other._sapphire_get_active_() if _sp_builtins.isinstance(other, _LazyCoWProxy) else other)

  def __itruediv__(self, other):
    target_obj = self._sapphire_ensure_cow_()
    val = (other._sapphire_get_active_() if _sp_builtins.isinstance(other, _LazyCoWProxy) else other)
    target_obj /= val
    return self

  def __floordiv__(self, other):
    return self._sapphire_get_active_() // (other._sapphire_get_active_() if _sp_builtins.isinstance(other, _LazyCoWProxy) else other)

  def __mod__(self, other):
    return self._sapphire_get_active_() % (other._sapphire_get_active_() if _sp_builtins.isinstance(other, _LazyCoWProxy) else other)

  def __imod__(self, other):
    target_obj = self._sapphire_ensure_cow_()
    val = (other._sapphire_get_active_() if _sp_builtins.isinstance(other, _LazyCoWProxy) else other)
    target_obj %= val
    return self

class SapphireObject:
  def __init__(self, proto=None):
    self.__dict__['__proto__'] = proto

  @_sp_builtins.classmethod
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

  def __setattr__(self, name, value):
    if _sp_builtins.type(value) is _LazyCoWProxy:
      value = value._sapphire_get_active_()
    _sp_builtins.object.__setattr__(self, name, value)

  def __getattr__(self, name):
    if name.startswith('__') and name.endswith('__'):
      raise _sp_builtins.AttributeError(f"Attribute '{name}' not found on {self.__class__.__name__}")
    proto = self.__dict__.get('__proto__')
    if proto is not None:
      val = _sp_builtins.getattr(proto, name)
      if _sp_builtins.callable(val) and not _sp_builtins.isinstance(val, _sp_builtins.type):
        return val
      if not _sp_builtins.isinstance(val, (_sp_builtins.int, _sp_builtins.float, _sp_builtins.bool, _sp_builtins.str, _sp_builtins.type(None), _SpEnum)):
        return _LazyCoWProxy(self, name, val)
      return val
    raise _sp_builtins.AttributeError(f"Attribute '{name}' not found on {self.__class__.__name__}")

def _clone_helper(obj, init_fn=None, arena=None):
  if _sp_builtins.isinstance(obj, SapphireObject):
    target_arena = arena if arena is not None else obj.__dict__.get('__arena__')
    clone_obj = obj.clone(_arena=target_arena)
  else:
    if arena is None and _sp_builtins.hasattr(obj, '__arena__'):
      arena = _sp_builtins.getattr(obj, '__arena__', None)
    clone_obj = obj.clone()
    if arena is not None:
      arena.register(clone_obj)
  if init_fn:
    init_fn(clone_obj)
  return clone_obj

def _sapphire_unwrap_read(obj):
  t = _sp_builtins.type(obj)
  if t is _sp_builtins.list or t is _sp_builtins.dict:
    return obj
  while True:
    if _sp_builtins.isinstance(obj, _LazyCoWProxy):
      obj = obj._sapphire_get_active_()
    elif _sp_builtins.isinstance(obj, _SapphireRef):
      obj = _sp_builtins.object.__getattribute__(obj, '_sapphire_ref_value_')
    elif _sp_builtins.isinstance(obj, _SapphireSharedRef):
      obj = _sp_builtins.object.__getattribute__(obj, '_sapphire_sref_cb_').value
    else:
      return obj

def _sapphire_unwrap_write(obj):
  t = _sp_builtins.type(obj)
  if t is _sp_builtins.list or t is _sp_builtins.dict:
    return obj
  while True:
    if _sp_builtins.isinstance(obj, _LazyCoWProxy):
      obj = obj._sapphire_ensure_cow_()
    elif _sp_builtins.isinstance(obj, _SapphireRef):
      obj = _sp_builtins.object.__getattribute__(obj, '_sapphire_ref_value_')
    elif _sp_builtins.isinstance(obj, _SapphireSharedRef):
      obj = _sp_builtins.object.__getattribute__(obj, '_sapphire_sref_cb_').value
    else:
      return obj

def _sapphire_maybe_cow_wrap(recv, key, val):
  if _sp_builtins.type(recv) is not _LazyCoWProxy:
    return val
  if _sp_builtins.callable(val) and not _sp_builtins.isinstance(val, _sp_builtins.type):
    return val
  if not _sp_builtins.isinstance(val, (_sp_builtins.int, _sp_builtins.float, _sp_builtins.bool, _sp_builtins.str, _sp_builtins.type(None), _SpEnum, _SapphireSome)):
    return _LazyCoWProxy(recv, key, val)
  return val

def _sapphire_copy(val, _seen=None, _copy_refs=False):
  if _sp_builtins.isinstance(val, _SapphireSome):
    return _SapphireSome(_sapphire_copy(val.v, _seen, _copy_refs))
  if _sp_builtins.isinstance(val, _LazyCoWProxy):
    val = val._sapphire_get_active_()
  if _sp_builtins.isinstance(val, _SapphireRef):
    if _copy_refs:
      return _SapphireRef(_sapphire_copy(_sp_builtins.object.__getattribute__(val, '_sapphire_ref_value_'), _seen, _copy_refs=True))
    return val
  if _sp_builtins.isinstance(val, (_sp_builtins.int, _sp_builtins.float, _sp_builtins.bool, _sp_builtins.str, _sp_builtins.type(None), _SpEnum, SapphireObject, Arena, _SapphireSharedRef, _SapphireWeakRef, _SapphireCoroutine)):
    return val
  if _sp_builtins.callable(val) or _sp_builtins.isinstance(val, (_sp_builtins.type, _sp_types.ModuleType)):
    return val
  if _seen is None:
    _seen = {}
  obj_id = _sp_builtins.id(val)
  if obj_id in _seen:
    return _seen[obj_id]
  if _sp_builtins.isinstance(val, _sp_builtins.list):
    res = []
    _seen[obj_id] = res
    for item in val:
      res.append(_sapphire_copy(item, _seen, _copy_refs=_copy_refs))
    return res
  if _sp_builtins.isinstance(val, _sp_builtins.dict):
    res = {}
    _seen[obj_id] = res
    for k, v in val.items():
      res[k] = _sapphire_copy(v, _seen, _copy_refs=_copy_refs)
    return res
  cls = _sp_builtins.type(val)
  custom_copy = _sp_builtins.getattr(cls, '__copy__', None)
  if _sp_builtins.callable(custom_copy):
    res = custom_copy(val)
    _seen[obj_id] = res
    return res
  if not _sp_builtins.hasattr(cls, '__del__') and not _sp_builtins.hasattr(cls, '_sapphire_destroy'):
    if _sp_builtins.hasattr(val, '__dict__'):
      res = _sp_copy.copy(val)
      _seen[obj_id] = res
      for k, v in val.__dict__.items():
        res.__dict__[k] = _sapphire_copy(v, _seen, _copy_refs=_copy_refs)
      return res
    if _sp_builtins.hasattr(cls, '__slots__'):
      res = cls.__new__(cls)
      _seen[obj_id] = res
      for k in _iter_slots(cls):
        if _sp_builtins.hasattr(val, k):
          _sp_builtins.object.__setattr__(res, k, _sapphire_copy(_sp_builtins.getattr(val, k), _seen, _copy_refs=_copy_refs))
      return res
  return val

def _sapphire_string_split(s, sep=None):
  if s is None:
    return []
  if sep == "":
    return _sp_builtins.list(s)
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
  if not _sp_builtins.isinstance(s, _sp_builtins.str) or "_" in s:
    return None
  try:
    return _sp_builtins.int(s, radix)
  except (_sp_builtins.ValueError, _sp_builtins.TypeError):
    return None

def _sapphire_string_to_float(s):
  s = _sapphire_unwrap_read(s)
  if not _sp_builtins.isinstance(s, _sp_builtins.str) or "_" in s:
    return None
  try:
    return _sp_builtins.float(s)
  except (_sp_builtins.ValueError, _sp_builtins.TypeError):
    return None

def _sapphire_string_to_bool(s):
  s = _sapphire_unwrap_read(s)
  if not _sp_builtins.isinstance(s, _sp_builtins.str):
    return None
  val = s.strip().lower()
  if val == "true":
    return True
  if val == "false":
    return False
  return None

def _sapphire_format_collection_elem(val):
  while _sp_builtins.isinstance(val, _SapphireSome):
    val = val.v
  val = _sapphire_unwrap_read(val)
  while _sp_builtins.isinstance(val, _SapphireSome):
    val = val.v
  if val is True:
    return "true"
  if val is False:
    return "false"
  if val is None:
    return "None"
  if _sp_builtins.isinstance(val, _SpEnum):
    return _sp_builtins.repr(val.value) if _sp_builtins.isinstance(val.value, _sp_builtins.str) else _sp_builtins.str(val.value)
  if _sp_builtins.isinstance(val, _sp_builtins.list):
    return "[" + ", ".join(_sapphire_format_collection_elem(x) for x in val) + "]"
  if _sp_builtins.isinstance(val, _sp_builtins.dict):
    return "{" + ", ".join(f"{_sapphire_format_collection_elem(k)}: {_sapphire_format_collection_elem(v)}" for k, v in val.items()) + "}"
  return _sp_builtins.repr(val)

def _sapphire_string_from(val):
  while _sp_builtins.isinstance(val, _SapphireSome):
    val = val.v
  val = _sapphire_unwrap_read(val)
  while _sp_builtins.isinstance(val, _SapphireSome):
    val = val.v
  if val is True:
    return "true"
  if val is False:
    return "false"
  if _sp_builtins.isinstance(val, _SpEnum):
    return _sp_builtins.str(val.value)
  if _sp_builtins.isinstance(val, (_sp_builtins.list, _sp_builtins.dict)):
    return _sapphire_format_collection_elem(val)
  return _sp_builtins.str(val)

def _sapphire_enum_from(enum_cls, val):
  if val is None:
    return None
  try:
    return enum_cls(val)
  except _sp_builtins.ValueError:
    if _sp_builtins.isinstance(val, _sp_builtins.str):
      try:
        return enum_cls[val]
      except _sp_builtins.KeyError:
        return None
    return None

def _sapphire_array_map(arr, fn, in_place=False):
  arr = _sapphire_unwrap_write(arr) if in_place else _sapphire_unwrap_read(arr)
  if in_place:
    for i in _sp_builtins.range(_sp_builtins.len(arr)):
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
  items = _sp_builtins.reversed(arr) if reverse else arr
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
  return _sp_builtins.list(_sp_builtins.reversed(arr))

def _sapphire_array_slice(arr, start, end=None):
  arr = _sapphire_unwrap_read(arr)
  if end is None:
    return _sp_builtins.list(arr[start:])
  return _sp_builtins.list(arr[start:end])

def _sapphire_array_sort(arr, by=None, reverse=False, in_place=False):
  arr = _sapphire_unwrap_write(arr) if in_place else _sapphire_unwrap_read(arr)
  if by is None:
    has_nan = False
    for x in arr:
      if _sp_builtins.type(x) is _sp_builtins.float and x != x:
        has_nan = True
        break
    if not has_nan:
      if in_place:
        arr.sort(reverse=reverse)
        return arr
      return _sp_builtins.sorted(arr, reverse=reverse)
    nums = [x for x in arr if not (_sp_builtins.type(x) is _sp_builtins.float and x != x)]
    nans = [x for x in arr if _sp_builtins.type(x) is _sp_builtins.float and x != x]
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
  return _sp_builtins.sorted(arr, key=key_fn, reverse=reverse)

def _sapphire_array_join(arr, sep=", "):
  arr = _sapphire_unwrap_read(arr)
  if sep is None:
    sep = ", "
  return sep.join([x if _sp_builtins.type(x) is _sp_builtins.str else _sapphire_string_from(x) for x in arr])

def _sapphire_array_push(arr, element):
  arr = _sapphire_unwrap_write(arr)
  if _sp_builtins.type(element) is _LazyCoWProxy:
    element = element._sapphire_get_active_()
  arr.append(element)
  return element

def _sapphire_array_pop(arr):
  arr = _sapphire_unwrap_write(arr)
  if not arr:
    return None
  return arr.pop()

def _sapphire_array_insert(arr, index, element):
  arr = _sapphire_unwrap_write(arr)
  if _sp_builtins.type(element) is _LazyCoWProxy:
    element = element._sapphire_get_active_()
  n = _sp_builtins.len(arr)
  idx = n + index if index < 0 else index
  if idx < 0:
    idx = 0
  elif idx > n:
    idx = n
  arr.insert(idx, element)
  return element

def _sapphire_array_remove(arr, index):
  arr = _sapphire_unwrap_write(arr)
  n = _sp_builtins.len(arr)
  idx = n + index if index < 0 else index
  if 0 <= idx < n:
    return arr.pop(idx)
  return None

def _sapphire_array_clear(arr):
  arr = _sapphire_unwrap_write(arr)
  items = _sp_builtins.list(arr)
  arr.clear()
  for item in _sp_builtins.reversed(items):
    _sapphire_del(item)

def _sapphire_array_swap(arr, i, j):
  arr = _sapphire_unwrap_write(arr)
  n = _sp_builtins.len(arr)
  idx_i = n + i if i < 0 else i
  idx_j = n + j if j < 0 else j
  if 0 <= idx_i < n and 0 <= idx_j < n:
    arr[idx_i], arr[idx_j] = arr[idx_j], arr[idx_i]

def _sapphire_map_size(m):
  m = _sapphire_unwrap_read(m)
  return _sp_builtins.len(m)

def _sapphire_map_empty(m):
  m = _sapphire_unwrap_read(m)
  return _sp_builtins.len(m) == 0

def _sapphire_map_contains(m, k):
  m = _sapphire_unwrap_read(m)
  return k in m

def _sapphire_map_keys(m):
  m = _sapphire_unwrap_read(m)
  return _sp_builtins.list(_sp_builtins.dict.keys(m)) if _sp_builtins.isinstance(m, _sp_builtins.dict) else _sp_builtins.list(m.keys())

def _sapphire_map_values(m):
  m = _sapphire_unwrap_read(m)
  return _sp_builtins.list(_sp_builtins.dict.values(m)) if _sp_builtins.isinstance(m, _sp_builtins.dict) else _sp_builtins.list(m.values())

def _sapphire_map_insert(m, k, v):
  m = _sapphire_unwrap_write(m)
  if _sp_builtins.type(v) is _LazyCoWProxy:
    v = v._sapphire_get_active_()
  had_old = k in m
  old = m[k] if had_old else None
  m[k] = v
  if had_old and old is not v:
    _sapphire_del(old)
  return v

def _sapphire_map_get_or_insert(m, k, default):
  m = _sapphire_unwrap_write(m)
  if k in m:
    return m[k]
  if _sp_builtins.type(default) is _LazyCoWProxy:
    default = default._sapphire_get_active_()
  m[k] = default
  return default

def _sapphire_map_remove(m, k):
  m = _sapphire_unwrap_write(m)
  return _sp_builtins.dict.pop(m, k, None) if _sp_builtins.isinstance(m, _sp_builtins.dict) else m.pop(k, None)

def _sapphire_map_remove_opt(m, k):
  m = _sapphire_unwrap_write(m)
  if k in m:
    val = _sp_builtins.dict.pop(m, k) if _sp_builtins.isinstance(m, _sp_builtins.dict) else m.pop(k)
    return _SapphireSome(val)
  return None

def _sapphire_array_idx(index):
  if index < 0:
    raise _sp_builtins.IndexError(f"Array index out of bounds: {index}")
  return index

def _sapphire_array_get(arr, index):
  raw = _sapphire_unwrap_read(arr)
  if raw is None:
    return None
  if 0 <= index < _sp_builtins.len(raw):
    return _sapphire_maybe_cow_wrap(arr, index, raw[index])
  return None

def _sapphire_array_get_opt(arr, index):
  raw = _sapphire_unwrap_read(arr)
  if raw is None:
    return None
  if 0 <= index < _sp_builtins.len(raw):
    return _SapphireSome(_sapphire_maybe_cow_wrap(arr, index, raw[index]))
  return None

def _sapphire_array_first(arr):
  raw = _sapphire_unwrap_read(arr)
  if raw is None or _sp_builtins.len(raw) == 0:
    return None
  return _sapphire_maybe_cow_wrap(arr, 0, raw[0])

def _sapphire_array_first_opt(arr):
  raw = _sapphire_unwrap_read(arr)
  if raw is None or _sp_builtins.len(raw) == 0:
    return None
  return _SapphireSome(_sapphire_maybe_cow_wrap(arr, 0, raw[0]))

def _sapphire_array_last(arr):
  raw = _sapphire_unwrap_read(arr)
  if raw is None or _sp_builtins.len(raw) == 0:
    return None
  idx = _sp_builtins.len(raw) - 1
  return _sapphire_maybe_cow_wrap(arr, idx, raw[idx])

def _sapphire_array_last_opt(arr):
  raw = _sapphire_unwrap_read(arr)
  if raw is None or _sp_builtins.len(raw) == 0:
    return None
  idx = _sp_builtins.len(raw) - 1
  return _SapphireSome(_sapphire_maybe_cow_wrap(arr, idx, raw[idx]))

def _sapphire_array_pop_opt(arr):
  arr = _sapphire_unwrap_write(arr)
  if not arr:
    return None
  return _SapphireSome(arr.pop())

def _sapphire_array_remove_opt(arr, index):
  arr = _sapphire_unwrap_write(arr)
  n = _sp_builtins.len(arr)
  idx = n + index if index < 0 else index
  if 0 <= idx < n:
    return _SapphireSome(arr.pop(idx))
  return None

def _sapphire_map_get(m, key):
  raw = _sapphire_unwrap_read(m)
  if raw is None or not _sp_builtins.isinstance(raw, _sp_builtins.dict):
    return None
  if key in raw:
    return _sapphire_maybe_cow_wrap(m, key, raw[key])
  return None

def _sapphire_map_get_opt(m, key):
  raw = _sapphire_unwrap_read(m)
  if raw is None or not _sp_builtins.isinstance(raw, _sp_builtins.dict):
    return None
  if key in raw:
    return _SapphireSome(_sapphire_maybe_cow_wrap(m, key, raw[key]))
  return None

def _sapphire_map_clear(m):
  m = _sapphire_unwrap_write(m)
  if _sp_builtins.isinstance(m, _sp_builtins.dict):
    vals = _sp_builtins.list(_sp_builtins.dict.values(m))
    _sp_builtins.dict.clear(m)
  else:
    vals = _sp_builtins.list(m.values())
    m.clear()
  for val in _sp_builtins.reversed(vals):
    _sapphire_del(val)

class _SapphireRef:
  __slots__ = ('_sapphire_ref_value_', '_sapphire_disposed_')

  def __init__(self, value):
    _sp_builtins.object.__setattr__(self, '_sapphire_ref_value_', value)
    _sp_builtins.object.__setattr__(self, '_sapphire_disposed_', False)

  def __getattr__(self, name):
    return _sp_builtins.getattr(_sp_builtins.object.__getattribute__(self, '_sapphire_ref_value_'), name)

  def __setattr__(self, name, val):
    if name in ('_sapphire_ref_value_', '_sapphire_disposed_'):
      _sp_builtins.object.__setattr__(self, name, val)
    else:
      _sp_builtins.setattr(_sp_builtins.object.__getattribute__(self, '_sapphire_ref_value_'), name, val)

  def __len__(self):
    return _sp_builtins.len(_sp_builtins.object.__getattribute__(self, '_sapphire_ref_value_'))

  def __getitem__(self, key):
    return _sp_builtins.object.__getattribute__(self, '_sapphire_ref_value_')[key]

  def __setitem__(self, key, val):
    _sp_builtins.object.__getattribute__(self, '_sapphire_ref_value_')[key] = val

  def __iter__(self):
    return _sp_builtins.iter(_sp_builtins.object.__getattribute__(self, '_sapphire_ref_value_'))

  def __contains__(self, item):
    return item in _sp_builtins.object.__getattribute__(self, '_sapphire_ref_value_')

  def __del__(self):
    if _sp_builtins is None:
      return
    if _sp_builtins.object.__getattribute__(self, '_sapphire_disposed_'):
      return
    _sp_builtins.object.__setattr__(self, '_sapphire_disposed_', True)
    val = _sp_builtins.object.__getattribute__(self, '_sapphire_ref_value_')
    _sp_builtins.object.__setattr__(self, '_sapphire_ref_value_', None)
    if _sapphire_del is not None:
      _sapphire_del(val)

  def __repr__(self):
    return f"Ref({_sp_builtins.object.__getattribute__(self, '_sapphire_ref_value_')!r})"

class _SapphireSharedControlBlock:
  __slots__ = ('value', 'strong_count', 'weak_count')

  def __init__(self, value):
    self.value = value
    self.strong_count = 1
    self.weak_count = 0

class _SapphireSharedRef:
  __slots__ = ('_sapphire_sref_cb_', '_sapphire_disposed_')

  def __init__(self, target):
    _sp_builtins.object.__setattr__(self, '_sapphire_disposed_', False)
    if _sp_builtins.isinstance(target, _SapphireRef):
      val = _sp_builtins.object.__getattribute__(target, '_sapphire_ref_value_')
      _sp_builtins.object.__setattr__(target, '_sapphire_disposed_', True)
      _sp_builtins.object.__setattr__(target, '_sapphire_ref_value_', None)
      _sp_builtins.object.__setattr__(self, '_sapphire_sref_cb_', _SapphireSharedControlBlock(val))
    elif _sp_builtins.isinstance(target, _SapphireSharedControlBlock):
      _sp_builtins.object.__setattr__(self, '_sapphire_sref_cb_', target)
    else:
      _sp_builtins.object.__setattr__(self, '_sapphire_sref_cb_', _SapphireSharedControlBlock(target))

  def share(self):
    cb = _sp_builtins.object.__getattribute__(self, '_sapphire_sref_cb_')
    cb.strong_count += 1
    return _SapphireSharedRef(cb)

  def downgrade(self):
    cb = _sp_builtins.object.__getattribute__(self, '_sapphire_sref_cb_')
    cb.weak_count += 1
    return _SapphireWeakRef(cb)

  def __getattr__(self, name):
    return _sp_builtins.getattr(_sp_builtins.object.__getattribute__(self, '_sapphire_sref_cb_').value, name)

  def __setattr__(self, name, val):
    if name in ('_sapphire_sref_cb_', '_sapphire_disposed_'):
      _sp_builtins.object.__setattr__(self, name, val)
    else:
      _sp_builtins.setattr(_sp_builtins.object.__getattribute__(self, '_sapphire_sref_cb_').value, name, val)

  def __len__(self):
    return _sp_builtins.len(_sp_builtins.object.__getattribute__(self, '_sapphire_sref_cb_').value)

  def __getitem__(self, key):
    return _sp_builtins.object.__getattribute__(self, '_sapphire_sref_cb_').value[key]

  def __setitem__(self, key, val):
    _sp_builtins.object.__getattribute__(self, '_sapphire_sref_cb_').value[key] = val

  def __iter__(self):
    return _sp_builtins.iter(_sp_builtins.object.__getattribute__(self, '_sapphire_sref_cb_').value)

  def __contains__(self, item):
    return item in _sp_builtins.object.__getattribute__(self, '_sapphire_sref_cb_').value

  def __del__(self):
    if _sp_builtins is None:
      return
    if _sp_builtins.object.__getattribute__(self, '_sapphire_disposed_'):
      return
    _sp_builtins.object.__setattr__(self, '_sapphire_disposed_', True)
    cb = _sp_builtins.object.__getattribute__(self, '_sapphire_sref_cb_')
    if cb is not None:
      cb.strong_count -= 1
      if cb.strong_count == 0:
        val = cb.value
        cb.value = None
        if _sapphire_del is not None:
          _sapphire_del(val)

  def __eq__(self, other):
    if _sp_builtins.type(other) is _LazyCoWProxy:
      other = other._sapphire_get_active_()
    if _sp_builtins.type(other) is not _SapphireSharedRef:
      return False
    return (
      _sp_builtins.object.__getattribute__(self, '_sapphire_sref_cb_')
      is _sp_builtins.object.__getattribute__(other, '_sapphire_sref_cb_')
    )

  def __repr__(self):
    return f"SharedRef({_sp_builtins.object.__getattribute__(self, '_sapphire_sref_cb_').value!r})"

class _SapphireWeakRef:
  __slots__ = ('_sapphire_wref_cb_',)

  def __init__(self, cb):
    _sp_builtins.object.__setattr__(self, '_sapphire_wref_cb_', cb)

  def upgrade(self):
    cb = _sp_builtins.object.__getattribute__(self, '_sapphire_wref_cb_')
    if cb is not None and cb.strong_count > 0:
      cb.strong_count += 1
      return _SapphireSharedRef(cb)
    return None

  def __eq__(self, other):
    if _sp_builtins.type(other) is _LazyCoWProxy:
      other = other._sapphire_get_active_()
    if _sp_builtins.type(other) is not _SapphireWeakRef:
      return False
    return (
      _sp_builtins.object.__getattribute__(self, '_sapphire_wref_cb_')
      is _sp_builtins.object.__getattribute__(other, '_sapphire_wref_cb_')
    )

  def __repr__(self):
    cb = _sp_builtins.object.__getattribute__(self, '_sapphire_wref_cb_')
    return f"WeakRef({cb.value!r})" if (cb and cb.strong_count > 0) else "WeakRef(expired)"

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
  stdlib_roots = _sp_builtins.tuple(
    os.path.abspath(p)
    for p in (sys.prefix, _sp_builtins.getattr(sys, "base_prefix", sys.prefix))
    if p
  )
  for p in sys.path:
    if not p:
      continue
    abs_p = os.path.abspath(p)
    if _sp_builtins.any(abs_p == r or abs_p.startswith(r + os.sep) for r in stdlib_roots):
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
          except _sp_builtins.Exception:
            sys.modules.pop(cache_key, None)
            raise
          return mod
  return importlib.import_module(mod_path)
"""

_PYTHON_RUNTIME_FOOTER = """  _sp_rt_mod = _sp_types.ModuleType("_sapphire_runtime_singleton_")
  _sp_rt_mod._sp_exports = {
    _k: _v for _k, _v in _sp_builtins.globals().items()
    if _k not in _sp_before and not _k.startswith("__") and _k not in ("_sp_before", "_sp_rt_mod")
  }
  _sp_sys.modules["_sapphire_runtime_singleton_"] = _sp_rt_mod
  del _sp_before
else:
  _sp_builtins.globals().update(_sp_rt_mod._sp_exports)
"""


def _build_python_runtime_preamble() -> str:
  indented = "\n".join(
    ("  " + line) if line else ""
    for line in _PYTHON_RUNTIME_BODY.splitlines()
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
