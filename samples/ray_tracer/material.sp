/*
 * Closed-world Material trait and concrete surface shaders.
 * On the native LLVM backend, heterogeneous [Material] arrays lower to tagged
 * unions with direct switch dispatch and zero vtable indirection.
 */

import std.math;

import samples.ray_tracer.vec3;

export {
  CheckerLambertian,
  Dielectric,
  Lambertian,
  Material,
  Metal,
  ScatterResult,
}

// Outcome of scattering an incident ray off a surface.
struct ScatterResult {
  var attenuation: vec3.Vec3;
  var scattered: vec3.Ray;
  var is_diffuse: bool;
}

// Surface reflectance contract implemented by all scene materials.
trait Material {
  func scatter(
    ray_in: vec3.Ray,
    hit_point: vec3.Vec3,
    normal: vec3.Vec3,
    front_face: bool,
    var rng: vec3.Rng
  ): ScatterResult?;

  func surface_albedo(hit_point: vec3.Vec3): vec3.Vec3;
  func specular_strength(): float;
}

// Matte diffuse surface with cosine-weighted hemisphere scatter.
struct Lambertian {
  var albedo: vec3.Vec3;
  var spec_strength: float = 0.12;
}

impl Material for Lambertian {
  func scatter(
    ray_in: vec3.Ray,
    hit_point: vec3.Vec3,
    normal: vec3.Vec3,
    front_face: bool,
    var rng: vec3.Rng
  ): ScatterResult? {
    var scatter_dir = normal.add(rng.random_unit_vector());
    if scatter_dir.near_zero() {
      scatter_dir = copy normal;
    }
    return ScatterResult {
      attenuation = copy self.albedo,
      scattered = vec3.Ray {
        origin = copy hit_point,
        direction = scatter_dir,
      },
      is_diffuse = true,
    };
  }

  func surface_albedo(hit_point: vec3.Vec3): vec3.Vec3 {
    return copy self.albedo;
  }

  func specular_strength(): float {
    return self.spec_strength;
  }
}

// Procedural checkerboard matte surface for ground planes.
struct CheckerLambertian {
  var even_color: vec3.Vec3;
  var odd_color: vec3.Vec3;
  var tile_scale: float = 1.0;
}

impl CheckerLambertian {
  // Selects tile color from floor-quantized XZ world coordinates.
  func sample_tile(hit_point: vec3.Vec3): vec3.Vec3 {
    let cell_x = math.floor(hit_point.x * self.tile_scale);
    let cell_z = math.floor(hit_point.z * self.tile_scale);
    // Offset before modulo so negative coordinates alternate consistently.
    let parity = (cell_x + cell_z) % 2;
    if parity == 0 {
      return copy self.even_color;
    }
    return copy self.odd_color;
  }
}

impl Material for CheckerLambertian {
  func scatter(
    ray_in: vec3.Ray,
    hit_point: vec3.Vec3,
    normal: vec3.Vec3,
    front_face: bool,
    var rng: vec3.Rng
  ): ScatterResult? {
    var scatter_dir = normal.add(rng.random_unit_vector());
    if scatter_dir.near_zero() {
      scatter_dir = copy normal;
    }
    return ScatterResult {
      attenuation = self.sample_tile(hit_point),
      scattered = vec3.Ray {
        origin = copy hit_point,
        direction = scatter_dir,
      },
      is_diffuse = true,
    };
  }

  func surface_albedo(hit_point: vec3.Vec3): vec3.Vec3 {
    return self.sample_tile(hit_point);
  }

  func specular_strength(): float {
    return 0.08;
  }
}

// Reflective metal surface with configurable roughness (fuzz in [0, 1]).
struct Metal {
  var albedo: vec3.Vec3;
  var fuzz: float = 0.0;
}

impl Material for Metal {
  func scatter(
    ray_in: vec3.Ray,
    hit_point: vec3.Vec3,
    normal: vec3.Vec3,
    front_face: bool,
    var rng: vec3.Rng
  ): ScatterResult? {
    let reflected = ray_in.direction.unit().reflect(normal);
    let fuzz_clamped = vec3.clamp_float(self.fuzz, 0.0, 1.0);
    let perturbed = reflected.add(
      rng.random_in_unit_sphere().scale(fuzz_clamped)
    );
    if perturbed.dot(normal) <= 0.0 {
      return none;
    }
    return ScatterResult {
      attenuation = copy self.albedo,
      scattered = vec3.Ray {
        origin = copy hit_point,
        direction = perturbed,
      },
      is_diffuse = false,
    };
  }

  func surface_albedo(hit_point: vec3.Vec3): vec3.Vec3 {
    return copy self.albedo;
  }

  func specular_strength(): float {
    return 0.0;
  }
}

// Schlick approximation for dielectric Fresnel reflectance at grazing angles.
func schlick_reflectance(cosine: float, ref_idx: float): float {
  let root = (1.0 - ref_idx) / (1.0 + ref_idx);
  let r0 = root * root;
  let inv = 1.0 - cosine;
  let inv2 = inv * inv;
  return r0 + (1.0 - r0) * inv2 * inv2 * inv;
}

// Transparent refractive glass with Fresnel reflection and tint.
struct Dielectric {
  var ior: float = 1.5;
  var tint: vec3.Vec3;
}

impl Material for Dielectric {
  func scatter(
    ray_in: vec3.Ray,
    hit_point: vec3.Vec3,
    normal: vec3.Vec3,
    front_face: bool,
    var rng: vec3.Rng
  ): ScatterResult? {
    var ratio = self.ior;
    if front_face {
      ratio = 1.0 / self.ior;
    }
    let unit_dir = ray_in.direction.unit();
    let cos_theta = math.min(-(unit_dir.dot(normal)), 1.0);
    let sin_theta = math.sqrt(math.max(0.0, 1.0 - cos_theta * cos_theta))
        ?? 0.0;

    let cannot_refract = ratio * sin_theta > 1.0;
    var direction = unit_dir.refract(normal, ratio);
    if cannot_refract ||
        schlick_reflectance(cos_theta, ratio) > rng.next_float() {
      direction = unit_dir.reflect(normal);
    }

    return ScatterResult {
      attenuation = copy self.tint,
      scattered = vec3.Ray {
        origin = copy hit_point,
        direction = direction,
      },
      is_diffuse = false,
    };
  }

  func surface_albedo(hit_point: vec3.Vec3): vec3.Vec3 {
    return copy self.tint;
  }

  func specular_strength(): float {
    return 0.0;
  }
}
