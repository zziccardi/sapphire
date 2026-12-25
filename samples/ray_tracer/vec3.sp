/*
 * 3D vector math, rays, and cross-backend deterministic PRNG.
 * All value structs stay unboxed on the native LLVM stack and promote into
 * registers under -O2 optimization.
 */

import std.math;

export {
  Ray,
  Rng,
  Vec3,
  clamp_float,
  vec3,
}

// 3D Euclidean vector used for points, directions, and linear RGB colors.
struct Vec3 {
  var x: float = 0.0;
  var y: float = 0.0;
  var z: float = 0.0;
}

impl Vec3 {
  // Returns the component-wise sum of two vectors.
  func add(other: Vec3): Vec3 {
    return Vec3 {
      x = self.x + other.x,
      y = self.y + other.y,
      z = self.z + other.z,
    };
  }

  // Returns the component-wise difference (self - other).
  func sub(other: Vec3): Vec3 {
    return Vec3 {
      x = self.x - other.x,
      y = self.y - other.y,
      z = self.z - other.z,
    };
  }

  // Scales every component by a scalar factor.
  func scale(factor: float): Vec3 {
    return Vec3 {
      x = self.x * factor,
      y = self.y * factor,
      z = self.z * factor,
    };
  }

  // Component-wise product used for RGB color attenuation.
  func mul(other: Vec3): Vec3 {
    return Vec3 {
      x = self.x * other.x,
      y = self.y * other.y,
      z = self.z * other.z,
    };
  }

  // Returns the negated vector.
  func neg(): Vec3 {
    return Vec3 { x = -self.x, y = -self.y, z = -self.z };
  }

  // Returns the scalar dot product.
  func dot(other: Vec3): float {
    return self.x * other.x + self.y * other.y + self.z * other.z;
  }

  // Returns the 3D cross product.
  func cross(other: Vec3): Vec3 {
    return Vec3 {
      x = self.y * other.z - self.z * other.y,
      y = self.z * other.x - self.x * other.z,
      z = self.x * other.y - self.y * other.x,
    };
  }

  // Returns the squared Euclidean norm.
  func length_sq(): float {
    return self.x * self.x + self.y * self.y + self.z * self.z;
  }

  // Returns the Euclidean norm.
  func length(): float {
    return math.sqrt(self.length_sq()) ?? 0.0;
  }

  // Returns a unit-length vector, or zero if degenerate.
  func unit(): Vec3 {
    let norm = self.length();
    if norm <= 0.000000001 {
      return Vec3 {};
    }
    return self.scale(1.0 / norm);
  }

  // Linearly interpolates between self (weight=0) and other (weight=1).
  func lerp(other: Vec3, weight: float): Vec3 {
    let inv = 1.0 - weight;
    return Vec3 {
      x = self.x * inv + other.x * weight,
      y = self.y * inv + other.y * weight,
      z = self.z * inv + other.z * weight,
    };
  }

  // Reflects self about a unit surface normal.
  func reflect(normal: Vec3): Vec3 {
    let proj = 2.0 * self.dot(normal);
    return Vec3 {
      x = self.x - normal.x * proj,
      y = self.y - normal.y * proj,
      z = self.z - normal.z * proj,
    };
  }

  // Refracts a unit incoming vector across a unit normal via Snell's law.
  func refract(normal: Vec3, etai_over_etat: float): Vec3 {
    let neg_dot = -(self.dot(normal));
    let cos_theta = math.min(neg_dot, 1.0);
    let perp = self.add(normal.scale(cos_theta)).scale(etai_over_etat);
    let parallel_sq = math.abs(1.0 - perp.length_sq());
    let parallel_len = -(math.sqrt(parallel_sq) ?? 0.0);
    return perp.add(normal.scale(parallel_len));
  }

  // Returns true when all components are close to zero.
  func near_zero(): bool {
    let eps = 0.00000001;
    return math.abs(self.x) < eps &&
        math.abs(self.y) < eps &&
        math.abs(self.z) < eps;
  }
}

// Convenience constructor for Vec3 literals.
func vec3(x: float, y: float, z: float): Vec3 {
  return Vec3 { x = x, y = y, z = z };
}

// Clamps a floating-point value to the inclusive interval [low, high].
func clamp_float(val: float, low: float, high: float): float {
  if val < low {
    return low;
  }
  if val > high {
    return high;
  }
  return val;
}

// Parametric 3D ray: point(dist) = origin + direction * dist.
struct Ray {
  var origin: Vec3;
  var direction: Vec3;
}

impl Ray {
  // Evaluates the 3D point along the ray at parameter dist.
  func at(dist: float): Vec3 {
    return Vec3 {
      x = self.origin.x + self.direction.x * dist,
      y = self.origin.y + self.direction.y * dist,
      z = self.origin.z + self.direction.z * dist,
    };
  }
}

// Deterministic Park-Miller PRNG (minstd_rand).
// Product 48271 * 2147483646 (~1.04e14) stays exact inside IEEE 754 doubles
// (Lua 5.1/LuaJIT), arbitrary-precision Python ints, and native 64-bit ints.
struct Rng {
  var state: int = 1234567;
}

impl Rng {
  // Advances the generator and returns a uniform float in (0, 1).
  var func next_float(): float {
    if self.state <= 0 {
      self.state = 1234567;
    }
    self.state = (self.state * 48271) % 2147483647;
    return (self.state as float) / 2147483647.0;
  }

  // Returns a uniform float in [low, high).
  var func range_float(low: float, high: float): float {
    return low + (high - low) * self.next_float();
  }

  // Samples a random point strictly inside the unit sphere.
  var func random_in_unit_sphere(): Vec3 {
    for _ in range(64) {
      let cand = Vec3 {
        x = self.range_float(-1.0, 1.0),
        y = self.range_float(-1.0, 1.0),
        z = self.range_float(-1.0, 1.0),
      };
      if cand.length_sq() < 1.0 {
        return cand;
      }
    }
    return Vec3 { x = 0.0, y = 0.5, z = 0.0 };
  }

  // Samples an approximately uniform unit direction vector.
  var func random_unit_vector(): Vec3 {
    return self.random_in_unit_sphere().unit();
  }
}
