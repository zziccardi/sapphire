"""Arena lifetime and reference-aliasing validation helper for Sapphire.

Composes `ArenaTypesMixin`, `ArenaDepsMixin`, and `ArenaEscapeMixin` into
the public `ArenaChecker` facade. Borrow-checking entry points live directly on
`sapphire.semantics.borrow_checker.BorrowChecker`.
"""

from __future__ import annotations

from sapphire.semantics.arena_escape import ArenaEscapeMixin
from sapphire.semantics.arena_types import (
  _SELF_OWNED_SENTINEL as _SELF_OWNED_SENTINEL,
)
from sapphire.semantics.arena_types import (
  LocalArenaDeps as LocalArenaDeps,
)
from sapphire.semantics.arena_types import (
  LocalArenaMap as LocalArenaMap,
)
from sapphire.semantics.arena_types import (
  _dedup_dep_entries as _dedup_dep_entries,
)
from sapphire.semantics.arena_types import (
  _dedup_deps as _dedup_deps,
)
from sapphire.semantics.symbol_table import (
  ArenaDepEntry as ArenaDepEntry,
)
from sapphire.semantics.symbol_table import (
  ArenaDepLike as ArenaDepLike,
)


class ArenaChecker(ArenaEscapeMixin):
  """Public facade for arena safety, escape, and lifetime checks."""
