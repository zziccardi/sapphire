/*
 * Standard library filesystem module for Sapphire.
 * Provides basic file read, write, and path existence query operations.
 */

export {
  read_file,
  write_file,
  remove_file,
  exists,
}

// Reads the UTF-8 contents of the file at `path`, or `none` on I/O or decode
// failure.
func read_file(path: String): String? {
  return none;
}

// Writes `content` to `path` (creating or truncating it) and returns whether
// the write succeeded.
func write_file(path: String, content: String): bool {
  return false;
}

// Removes the file at `path` (never removes directories) and returns `true` if
// deleted.
func remove_file(path: String): bool {
  return false;
}

// Returns `true` if a file or directory exists at `path`.
func exists(path: String): bool {
  return false;
}
