"""Shared typing host base for `sapphire/mir/lowerer_*.py` mixins.

Under static type-checking (`TYPE_CHECKING`), `_MirLowererHost` aliases
`_MirLowerer` so every MIR lowering mixin sees the complete host attribute and
sibling-mixin method surface without duplicating hundreds of `if TYPE_CHECKING:`
method stubs. At runtime `_MirLowererHost` is `object` to avoid circular imports
and keep the mixin MRO flat.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
  from .lowerer import _MirLowerer as _MirLowererHost
else:
  _MirLowererHost = object

__all__ = ["_MirLowererHost"]
