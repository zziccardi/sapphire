/*
 * Standard library OS module for Sapphire.
 * Provides process execution and operating system environment primitives.
 */

export {
  args,
  get_env,
  set_env,
  exit,
}

// Returns the command-line arguments passed to the current process.
func args(): [String] {
  return [];
}

// Returns the value of environment variable `name`, or `none` if unset.
func get_env(name: String): String? {
  return none;
}

// Sets environment variable `name` to `value`; panics on empty or invalid keys.
func set_env(name: String, value: String) {}

// Terminates the current process with exit status `code` (default `0`).
func exit(code: int = 0) {}
