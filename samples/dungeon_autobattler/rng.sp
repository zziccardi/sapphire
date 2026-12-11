/*
 * Deterministic 31-bit Park-Miller PRNG (MINSTD) for Dungeon Squad.
 *
 * Intermediate products stay strictly below 2^53 (48271 * 2147483646 ~= 1.04e14
 * < 9.01e15), ensuring bit-exact sequences on both Python arbitrary-precision
 * ints and Lua 5.1 IEEE-754 double numbers.
 */

export {
  Rng,
}

struct Rng {
  static let MODULUS: int = 2147483647;
  static let MULTIPLIER: int = 48271;
  static let DEFAULT_SEED: int = 1;

  var _state: int;
}

impl Rng {
  func __init__(seed: int) {
    var normalized = seed % Rng.MODULUS;
    if normalized < 0 {
      normalized += Rng.MODULUS;
    }
    if normalized == 0 {
      normalized = Rng.DEFAULT_SEED;
    }
    self._state = normalized;
  }

  func state(): int {
    return self._state;
  }

  var func next_int(): int {
    self._state = (self._state * Rng.MULTIPLIER) % Rng.MODULUS;
    return self._state;
  }

  // Returns an integer uniformly in the inclusive range [low, high].
  var func range_int(low: int, high: int): int {
    if high <= low {
      return low;
    }
    let span = high - low + 1;
    return low + (self.next_int() % span);
  }

  // Returns true with probability percent / 100 (clamped to [0, 100]).
  var func chance(percent: int): bool {
    if percent <= 0 {
      return false;
    }
    if percent >= 100 {
      return true;
    }
    return (self.next_int() % 100) < percent;
  }
}
