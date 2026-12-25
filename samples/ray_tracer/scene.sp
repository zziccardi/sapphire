/*
 * Closed-world Hittable geometry primitives, pinhole camera, and showcase
 * scene builder. Exercises heterogeneous [Hittable] arrays (Sphere, Plane,
 * AxisBox) lowered to zero-vtable tagged unions on the native backend.
 */

import std.math;

import samples.ray_tracer.material;
import samples.ray_tracer.vec3;

export {
  AxisBox,
  Camera,
  HitRecord,
  Hittable,
  Plane,
  Scene,
  Sphere,
  build_showcase_scene,
  create_camera,
  hit_world,
}

// Closest ray-surface intersection record.
struct HitRecord {
  var point: vec3.Vec3;
  var normal: vec3.Vec3;
  var dist: float;
  var front_face: bool;
  var material_id: int;
}

impl HitRecord {
  // Builds a HitRecord with normal oriented opposite the incident ray.
  static func make(
    ray: vec3.Ray,
    dist: float,
    outward_normal: vec3.Vec3,
    material_id: int
  ): HitRecord {
    let front_face = ray.direction.dot(outward_normal) < 0.0;
    var normal = outward_normal.neg();
    if front_face {
      normal = copy outward_normal;
    }
    return HitRecord {
      point = ray.at(dist),
      normal = normal,
      dist = dist,
      front_face = front_face,
      material_id = material_id,
    };
  }
}

// Geometry intersection contract implemented by all scene primitives.
trait Hittable {
  func hit(ray: vec3.Ray, min_dist: float, max_dist: float): HitRecord?;
}

// Analytic sphere primitive.
struct Sphere {
  var center: vec3.Vec3;
  var radius: float;
  var material_id: int;
}

impl Hittable for Sphere {
  func hit(ray: vec3.Ray, min_dist: float, max_dist: float): HitRecord? {
    let oc = ray.origin.sub(self.center);
    let quad_a = ray.direction.length_sq();
    let half_b = oc.dot(ray.direction);
    let quad_c = oc.length_sq() - self.radius * self.radius;
    let discriminant = half_b * half_b - quad_a * quad_c;
    if discriminant < 0.0 {
      return none;
    }

    let sqrt_d = math.sqrt(discriminant) ?? 0.0;
    var root = (-half_b - sqrt_d) / quad_a;
    if root < min_dist || root > max_dist {
      root = (-half_b + sqrt_d) / quad_a;
      if root < min_dist || root > max_dist {
        return none;
      }
    }

    let hit_point = ray.at(root);
    let outward = hit_point.sub(self.center).scale(1.0 / self.radius);
    return HitRecord.make(ray, root, outward, self.material_id);
  }
}

// Infinite horizontal plane at y = height_y.
struct Plane {
  var height_y: float;
  var material_id: int;
}

impl Hittable for Plane {
  func hit(ray: vec3.Ray, min_dist: float, max_dist: float): HitRecord? {
    if math.abs(ray.direction.y) < 0.000001 {
      return none;
    }
    let root = (self.height_y - ray.origin.y) / ray.direction.y;
    if root < min_dist || root > max_dist {
      return none;
    }
    let outward = vec3.vec3(0.0, 1.0, 0.0);
    return HitRecord.make(ray, root, outward, self.material_id);
  }
}

// Axis-aligned bounding box primitive using the slab intersection method.
struct AxisBox {
  var min_corner: vec3.Vec3;
  var max_corner: vec3.Vec3;
  var material_id: int;
}

impl Hittable for AxisBox {
  func hit(ray: vec3.Ray, min_dist: float, max_dist: float): HitRecord? {
    var t_enter = min_dist;
    var t_exit = max_dist;
    // Track which axis produced the entry plane so the face normal is exact.
    var enter_axis = 0;
    var enter_sign = 1.0;

    // X slab
    if math.abs(ray.direction.x) < 0.0000001 {
      if ray.origin.x < self.min_corner.x || ray.origin.x > self.max_corner.x {
        return none;
      }
    } else {
      let inv_x = 1.0 / ray.direction.x;
      var t0 = (self.min_corner.x - ray.origin.x) * inv_x;
      var t1 = (self.max_corner.x - ray.origin.x) * inv_x;
      var sign_x = -1.0;
      if t0 > t1 {
        let tmp = t0;
        t0 = t1;
        t1 = tmp;
        sign_x = 1.0;
      }
      if t0 > t_enter {
        t_enter = t0;
        enter_axis = 0;
        enter_sign = sign_x;
      }
      if t1 < t_exit {
        t_exit = t1;
      }
      if t_exit <= t_enter {
        return none;
      }
    }

    // Y slab
    if math.abs(ray.direction.y) < 0.0000001 {
      if ray.origin.y < self.min_corner.y || ray.origin.y > self.max_corner.y {
        return none;
      }
    } else {
      let inv_y = 1.0 / ray.direction.y;
      var t0 = (self.min_corner.y - ray.origin.y) * inv_y;
      var t1 = (self.max_corner.y - ray.origin.y) * inv_y;
      var sign_y = -1.0;
      if t0 > t1 {
        let tmp = t0;
        t0 = t1;
        t1 = tmp;
        sign_y = 1.0;
      }
      if t0 > t_enter {
        t_enter = t0;
        enter_axis = 1;
        enter_sign = sign_y;
      }
      if t1 < t_exit {
        t_exit = t1;
      }
      if t_exit <= t_enter {
        return none;
      }
    }

    // Z slab
    if math.abs(ray.direction.z) < 0.0000001 {
      if ray.origin.z < self.min_corner.z || ray.origin.z > self.max_corner.z {
        return none;
      }
    } else {
      let inv_z = 1.0 / ray.direction.z;
      var t0 = (self.min_corner.z - ray.origin.z) * inv_z;
      var t1 = (self.max_corner.z - ray.origin.z) * inv_z;
      var sign_z = -1.0;
      if t0 > t1 {
        let tmp = t0;
        t0 = t1;
        t1 = tmp;
        sign_z = 1.0;
      }
      if t0 > t_enter {
        t_enter = t0;
        enter_axis = 2;
        enter_sign = sign_z;
      }
      if t1 < t_exit {
        t_exit = t1;
      }
      if t_exit <= t_enter {
        return none;
      }
    }

    if t_enter <= min_dist || t_enter >= max_dist {
      return none;
    }

    var outward = vec3.vec3(0.0, 0.0, enter_sign);
    if enter_axis == 0 {
      outward = vec3.vec3(enter_sign, 0.0, 0.0);
    } else if enter_axis == 1 {
      outward = vec3.vec3(0.0, enter_sign, 0.0);
    }
    return HitRecord.make(ray, t_enter, outward, self.material_id);
  }
}

// Pinhole perspective camera with precomputed image-plane basis vectors.
struct Camera {
  var origin: vec3.Vec3;
  var lower_left: vec3.Vec3;
  var horizontal: vec3.Vec3;
  var vertical: vec3.Vec3;
}

impl Camera {
  // Generates a primary ray for normalized viewport coordinates in [0, 1].
  func get_ray(coord_u: float, coord_v: float): vec3.Ray {
    let target = self.lower_left
        .add(self.horizontal.scale(coord_u))
        .add(self.vertical.scale(coord_v));
    return vec3.Ray {
      origin = copy self.origin,
      direction = target.sub(self.origin),
    };
  }
}

// Constructs a Camera looking from look_from toward look_at.
// half_height equals tan(vertical_fov / 2) at unit focal distance.
func create_camera(
  look_from: vec3.Vec3,
  look_at: vec3.Vec3,
  view_up: vec3.Vec3,
  half_height: float,
  aspect_ratio: float
): Camera {
  let viewport_h = 2.0 * half_height;
  let viewport_w = aspect_ratio * viewport_h;
  let basis_w = look_from.sub(look_at).unit();
  let basis_u = view_up.cross(basis_w).unit();
  let basis_v = basis_w.cross(basis_u);

  let horizontal = basis_u.scale(viewport_w);
  let vertical = basis_v.scale(viewport_h);
  let lower_left = look_from
      .sub(horizontal.scale(0.5))
      .sub(vertical.scale(0.5))
      .sub(basis_w);

  return Camera {
    origin = copy look_from,
    lower_left = lower_left,
    horizontal = horizontal,
    vertical = vertical,
  };
}

// Container holding heterogeneous scene objects, materials, and key lighting.
struct Scene {
  var objects: [Hittable];
  var materials: [material.Material];
  var sun_dir: vec3.Vec3;
  var sun_color: vec3.Vec3;
}

// Intersects a ray against every object in the world, returning the closest.
func hit_world(
  objects: [Hittable],
  ray: vec3.Ray,
  min_dist: float,
  max_dist: float
): HitRecord? {
  var closest_dist = max_dist;
  var best_hit: HitRecord? = none;
  for obj in objects {
    if let rec ?= obj.hit(ray, min_dist, closest_dist) {
      closest_dist = rec.dist;
      best_hit = copy rec;
    }
  }
  return best_hit;
}

// Builds the gallery showcase scene featuring glass, gold, chrome, matte
// spheres, a sapphire monolith pedestal, and a procedural checkerboard floor.
func build_showcase_scene(): Scene {
  let mat_checker = material.CheckerLambertian {
    even_color = vec3.vec3(0.86, 0.85, 0.81),
    odd_color = vec3.vec3(0.20, 0.24, 0.32),
    tile_scale = 1.0,
  };
  let mat_glass = material.Dielectric {
    ior = 1.5,
    tint = vec3.vec3(0.95, 0.98, 1.0),
  };
  let mat_coral = material.Lambertian {
    albedo = vec3.vec3(0.84, 0.28, 0.22),
    spec_strength = 0.14,
  };
  let mat_gold = material.Metal {
    albedo = vec3.vec3(0.93, 0.75, 0.36),
    fuzz = 0.08,
  };
  let mat_sapphire = material.Lambertian {
    albedo = vec3.vec3(0.14, 0.38, 0.80),
    spec_strength = 0.18,
  };
  let mat_chrome = material.Metal {
    albedo = vec3.vec3(0.92, 0.94, 0.97),
    fuzz = 0.01,
  };
  let mat_emerald = material.Lambertian {
    albedo = vec3.vec3(0.18, 0.68, 0.42),
    spec_strength = 0.14,
  };
  let mat_copper = material.Metal {
    albedo = vec3.vec3(0.88, 0.50, 0.40),
    fuzz = 0.14,
  };
  let mat_ochre = material.Lambertian {
    albedo = vec3.vec3(0.94, 0.74, 0.20),
    spec_strength = 0.16,
  };

  let materials: [material.Material] = [
    mat_checker,   // 0
    mat_glass,     // 1
    mat_coral,     // 2
    mat_gold,      // 3
    mat_sapphire,  // 4
    mat_chrome,    // 5
    mat_emerald,   // 6
    mat_copper,    // 7
    mat_ochre,     // 8
  ];

  let objects: [Hittable] = [
    Plane { height_y = 0.0, material_id = 0 },
    // Hero trio: central glass, left matte coral, right brushed gold.
    Sphere { center = vec3.vec3(0.0, 1.0, 0.0), radius = 1.0, material_id = 1 },
    Sphere {
      center = vec3.vec3(-2.15, 0.95, -0.35),
      radius = 0.95,
      material_id = 2,
    },
    Sphere {
      center = vec3.vec3(2.15, 0.95, -0.25),
      radius = 0.95,
      material_id = 3,
    },
    // Sapphire monolith pedestal with an ochre orb balanced on top.
    AxisBox {
      min_corner = vec3.vec3(-1.80, 0.0, -3.10),
      max_corner = vec3.vec3(-0.70, 1.55, -2.00),
      material_id = 4,
    },
    Sphere {
      center = vec3.vec3(-1.25, 1.90, -2.55),
      radius = 0.35,
      material_id = 8,
    },
    // Mirror chrome sphere behind right.
    Sphere {
      center = vec3.vec3(1.25, 0.85, -2.75),
      radius = 0.85,
      material_id = 5,
    },
    // Foreground accent spheres resting on the checkerboard.
    Sphere {
      center = vec3.vec3(-0.95, 0.38, 1.45),
      radius = 0.38,
      material_id = 6,
    },
    Sphere {
      center = vec3.vec3(0.95, 0.34, 1.55),
      radius = 0.34,
      material_id = 7,
    },
    Sphere {
      center = vec3.vec3(0.08, 0.28, 1.85),
      radius = 0.28,
      material_id = 1,
    },
  ];

  return Scene {
    objects = objects,
    materials = materials,
    sun_dir = vec3.vec3(0.65, 0.85, 0.45).unit(),
    sun_color = vec3.vec3(1.15, 1.08, 0.95),
  };
}
