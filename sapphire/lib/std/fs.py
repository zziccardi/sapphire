"""Standard library filesystem module for Sapphire (Python target)."""

import os as _os


def read_file(path: str) -> str | None:
  """Reads file content as a string, or returns None if reading fails."""
  try:
    with open(path, encoding="utf-8", newline="") as f:
      return f.read()
  except Exception:
    return None


def write_file(path: str, content: str) -> bool:
  """Writes string content to a file, returning True on success."""
  try:
    with open(path, "w", encoding="utf-8", newline="") as f:
      f.write(content)
    return True
  except Exception:
    return False


def remove_file(path: str) -> bool:
  """Removes the file at the given path, returning True on success."""
  try:
    _os.remove(path)
    return True
  except Exception:
    return False


def exists(path: str) -> bool:
  """Returns True if the specified file or directory path exists."""
  try:
    return _os.path.exists(path)
  except (ValueError, OSError):
    return False
