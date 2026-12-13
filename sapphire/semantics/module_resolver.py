"""Module path resolution utility for Sapphire imports."""

import importlib.util
import os
import sys


def find_sapphire_lib_dir() -> str | None:
  """Locates Sapphire standard library across local and installed locations."""
  # 1. Environment variable override
  env_dir = os.environ.get("SAPPHIRE_LIB_DIR")
  if env_dir and os.path.isdir(env_dir):
    return os.path.abspath(env_dir)

  # 2. Bundled `sapphire/lib` inside the `sapphire` package
  curr_dir = os.path.abspath(os.path.dirname(__file__))
  pkg_root = os.path.abspath(os.path.join(curr_dir, ".."))
  candidate = os.path.join(pkg_root, "lib")
  if os.path.isdir(candidate):
    return candidate

  # 3. Direct sibling of package root (e.g. legacy repo layout)
  parent_dir = os.path.dirname(pkg_root)
  candidate = os.path.join(parent_dir, "lib")
  if os.path.isdir(candidate):
    return candidate

  # 4. Importlib module spec lookup for installed sapphire.lib.std
  for spec_name in ("sapphire.lib.std", "lib.std"):
    try:
      spec = importlib.util.find_spec(spec_name)
      if spec:
        if spec.origin:
          std_dir = os.path.dirname(os.path.abspath(spec.origin))
          lib_parent = os.path.dirname(std_dir)
          if os.path.isdir(lib_parent):
            return lib_parent
        elif spec.submodule_search_locations:
          for loc in spec.submodule_search_locations:
            lib_parent = os.path.dirname(os.path.abspath(loc))
            if os.path.isdir(lib_parent):
              return lib_parent
    except Exception:
      pass

  # 5. System prefix installation directories
  prefix_candidates = [
    os.path.join(sys.prefix, "lib", "sapphire"),
    os.path.join(sys.prefix, "share", "sapphire", "lib"),
    os.path.join(sys.prefix, "lib", "sapphire", "lib"),
  ]
  for candidate in prefix_candidates:
    if os.path.isdir(candidate):
      return os.path.abspath(candidate)

  return None


def resolve_module_path(
  import_path: str, source_file_path: str | None = None
) -> str | None:
  """Resolves a Sapphire module import path to an absolute path on disk."""
  rel_path = import_path.replace(".", "/") + ".sp"
  lib_dir = find_sapphire_lib_dir()

  # Prioritize built-in stdlib so local `std/` directories cannot shadow
  # built-in `std.*` modules (PG-17), while allowing project-local
  # `lib/love2d/` overrides.
  if lib_dir and import_path.startswith(("std.", "lib.std.")):
    builtin_rel = (
      import_path[4:].replace(".", "/") + ".sp"
      if import_path.startswith("lib.")
      else rel_path
    )
    builtin_candidate = os.path.join(lib_dir, builtin_rel)
    if os.path.isfile(builtin_candidate):
      return os.path.abspath(builtin_candidate)

  search_dirs = []

  # 1. Search directory of source_file_path (strictly bounded to source
  #    file's directory root or enclosing package root when import_path
  #    starts with an ancestor directory name)
  if source_file_path:
    source_dir = os.path.abspath(os.path.dirname(source_file_path))
    search_dirs.append(source_dir)
    if "." in import_path:
      top_pkg = import_path.split(".")[0]
      curr = source_dir
      while curr and curr != os.path.dirname(curr):
        if os.path.basename(curr) == top_pkg:
          pkg_root = os.path.dirname(curr)
          if pkg_root not in search_dirs:
            search_dirs.append(pkg_root)
          break
        curr = os.path.dirname(curr)

  # 2. Search current working directory
  cwd = os.path.abspath(os.getcwd())
  if cwd not in search_dirs:
    search_dirs.append(cwd)

  # 3. Built-in library directory (strictly bounded to `lib_dir` so bare names
  #    like `math` or unrelated directories in `lib_dir`'s parent do not leak).
  lib_dir = find_sapphire_lib_dir()
  if lib_dir and lib_dir not in search_dirs:
    search_dirs.append(lib_dir)

  for d in search_dirs:
    candidate = os.path.join(d, rel_path)
    if os.path.isfile(candidate):
      return os.path.abspath(candidate)

  # Support explicit `lib.*` qualified imports (e.g. `lib.love2d.enums`,
  # `lib.std.math`) directly within `lib_dir` without exposing `lib_dir`'s
  # parent directory.
  if lib_dir and import_path.startswith("lib."):
    sub_rel = import_path[4:].replace(".", "/") + ".sp"
    candidate = os.path.join(lib_dir, sub_rel)
    if os.path.isfile(candidate):
      return os.path.abspath(candidate)

  return None
