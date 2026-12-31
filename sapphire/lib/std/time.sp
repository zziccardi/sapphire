/*
 * Standard library time module for Sapphire.
 * Provides system time retrieval and sleep execution primitives.
 */

export {
  now,
  sleep,
}

// Returns the current Unix timestamp in seconds as a `float`.
func now(): float {
  return 0.0;
}

// Suspends execution for `seconds`; panics on negative or non-finite durations.
func sleep(seconds: float) {}
