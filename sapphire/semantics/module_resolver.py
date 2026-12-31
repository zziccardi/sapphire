"""Module path resolution utility for Sapphire imports."""

import importlib.util
import os
import sys
from pathlib import Path


def find_sapphire_lib_dir() -> str | None:
  """Locates Sapphire standard library across local and installed locations."""
  # 1. Environment variable override
  env_dir = os.environ.get("SAPPHIRE_LIB_DIR")
  if env_dir and Path(env_dir).is_dir():
    return str(Path(env_dir).resolve())

  # 2. Frozen standalone bundle (e.g. PyInstaller --onedir via sys._MEIPASS)
  meipass = getattr(sys, "_MEIPASS", None)
  if meipass:
    for frozen_candidate in (
      Path(meipass) / "sapphire" / "lib",
      Path(meipass) / "lib",
    ):
      if frozen_candidate.is_dir():
        return str(frozen_candidate.resolve())
  if getattr(sys, "frozen", False):
    exe_lib = Path(sys.executable).resolve().parent / "sapphire" / "lib"
    if exe_lib.is_dir():
      return str(exe_lib.resolve())

  # 3. Bundled `sapphire/lib` inside the `sapphire` package
  pkg_root = Path(__file__).resolve().parent.parent
  candidate = pkg_root / "lib"
  if candidate.is_dir():
    return str(candidate)

  # 3. Direct sibling of package root (e.g. legacy repo layout)
  candidate = pkg_root.parent / "lib"
  if candidate.is_dir():
    return str(candidate)

  # 4. Importlib module spec lookup for installed sapphire.lib.std
  for spec_name in ("sapphire.lib.std", "lib.std"):
    try:
      spec = importlib.util.find_spec(spec_name)
      if spec:
        if spec.origin:
          lib_parent = Path(spec.origin).resolve().parent.parent
          if lib_parent.is_dir():
            return str(lib_parent)
        elif spec.submodule_search_locations:
          for loc in spec.submodule_search_locations:
            lib_parent = Path(loc).resolve().parent
            if lib_parent.is_dir():
              return str(lib_parent)
    except Exception:
      pass

  # 5. System prefix installation directories
  prefix_candidates = [
    Path(sys.prefix) / "lib" / "sapphire",
    Path(sys.prefix) / "share" / "sapphire" / "lib",
    Path(sys.prefix) / "lib" / "sapphire" / "lib",
  ]
  for cand_path in prefix_candidates:
    if cand_path.is_dir():
      return str(cand_path.resolve())

  return None


def resolve_module_path(
  import_path: str, source_file_path: str | None = None
) -> str | None:
  """Resolves a Sapphire module import path to an absolute path on disk."""
  rel_path = import_path.replace(".", "/") + ".sp"
  lib_dir = find_sapphire_lib_dir()

  # Prioritize built-in stdlib so local `std/` directories cannot shadow
  # built-in `std.*` modules, while allowing project-local
  # `lib/love2d/` overrides.
  if lib_dir and import_path.startswith(("std.", "lib.std.")):
    builtin_rel = (
      import_path[4:].replace(".", "/") + ".sp"
      if import_path.startswith("lib.")
      else rel_path
    )
    builtin_candidate = str(Path(lib_dir) / builtin_rel)
    if Path(builtin_candidate).is_file():
      return str(Path(builtin_candidate).resolve())

  search_dirs = []

  # 1. Search directory of source_file_path (strictly bounded to source
  #    file's directory root or enclosing package root when import_path
  #    starts with an ancestor directory name)
  if source_file_path:
    source_dir = str(Path(source_file_path).resolve().parent)
    search_dirs.append(source_dir)
    if "." in import_path:
      top_pkg = import_path.split(".")[0]
      curr = source_dir
      while curr and curr != str(Path(curr).parent):
        if Path(curr).name == top_pkg:
          pkg_root = str(Path(curr).parent)
          if pkg_root not in search_dirs:
            search_dirs.append(pkg_root)
          break
        curr = str(Path(curr).parent)

  # 2. Search current working directory
  cwd = str(Path.cwd().resolve())
  if cwd not in search_dirs:
    search_dirs.append(cwd)

  # 3. Built-in library directory (strictly bounded to `lib_dir` so bare names
  #    like `math` or unrelated directories in `lib_dir`'s parent do not leak).
  lib_dir = find_sapphire_lib_dir()
  if lib_dir and lib_dir not in search_dirs:
    search_dirs.append(lib_dir)

  for d in search_dirs:
    candidate = str(Path(d) / rel_path)
    if Path(candidate).is_file():
      return str(Path(candidate).resolve())

  # Support explicit `lib.*` qualified imports (e.g. `lib.love2d.enums`,
  # `lib.std.math`) directly within `lib_dir` without exposing `lib_dir`'s
  # parent directory.
  if lib_dir and import_path.startswith("lib."):
    sub_rel = import_path[4:].replace(".", "/") + ".sp"
    candidate = str(Path(lib_dir) / sub_rel)
    if Path(candidate).is_file():
      return str(Path(candidate).resolve())

  return None
