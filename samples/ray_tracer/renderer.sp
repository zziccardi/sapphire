/*
 * Core recursive ray tracer, deterministic RAII render timer, and PPM (P3)
 * image serializer. Runs identically on Python, Lua 5.1/LuaJIT, and Native
 * LLVM (--release) with bit-identical pixel checksums.
 */

import std.math;
import std.time;

import samples.ray_tracer.scene;
import samples.ray_tracer.vec3;

export {
  RenderConfig,
  RenderGuard,
  RenderResult,
  format_fixed_two,
  format_ppm,
  render_scene,
  sky_color,
}

// Tunable rendering parameters.
// Defaults stay lightweight so zero-arg runs finish quickly even on CPython
// and produce deterministic stdout across Python, Lua, and Native targets.
struct RenderConfig {
  var width: int = 64;
  var height: int = 36;
  var samples: int = 2;
  var max_depth: int = 6;
  var seed: int = 1337;
  var verbose: bool = true;
  var show_timing: bool = false;
}

// Completed framebuffer, parity checksum, and performance counters.
struct RenderResult {
  var width: int;
  var height: int;
  var rgb: [int];
  var checksum: int;
  var rays_traced: int;
  var elapsed_sec: float;
}

// Scope-bound RAII timer that logs deterministic completion on scope exit.
struct RenderGuard {
  var label: String;
  var start_time: float;
  var verbose: bool;
  var show_timing: bool;
}

impl RenderGuard {
  func __del__() {
    if self.verbose {
      if self.show_timing {
        let elapsed_ms = (time.now() - self.start_time) * 1000.0;
        print(
          f"[RAII] {self.label} finished in {format_fixed_two(elapsed_ms)} ms"
        );
      } else {
        print(f"[RAII] {self.label} finished");
      }
    }
  }
}

// Formats a non-negative float with two decimal places identically on every
// backend without relying on host-specific printf format specifiers.
func format_fixed_two(val: float): String {
  let clamped = math.max(0.0, val);
  let hundredths = math.floor(clamped * 100.0 + 0.5);
  let whole = hundredths / 100;
  let frac = hundredths % 100;
  if frac < 10 {
    return f"{whole}.0{frac}";
  }
  return f"{whole}.{frac}";
}

// Computes the gradient sky backdrop plus a subtle directional sun disc.
func sky_color(ray: vec3.Ray, sun_dir: vec3.Vec3): vec3.Vec3 {
  let unit_dir = ray.direction.unit();
  let blend = vec3.clamp_float(0.5 * (unit_dir.y + 1.0), 0.0, 1.0);
  let horizon = vec3.vec3(0.94, 0.96, 1.0);
  let zenith = vec3.vec3(0.24, 0.48, 0.88);
  let base_sky = horizon.lerp(zenith, blend);

  let sun_align = math.max(0.0, unit_dir.dot(sun_dir));
  let sun_glow = math.pow(sun_align, 256.0) * 1.4;
  return base_sky.add(vec3.vec3(1.0, 0.94, 0.80).scale(sun_glow));
}

// Tracks mutable ray statistics across recursive bounces.
struct TraceStats {
  var rays_traced: int = 0;
}

// Recursively traces a ray through the scene with direct sun lighting,
// jittered soft shadows, indirect diffuse GI, metal reflections, and glass
// Fresnel refraction.
func trace_ray(
  world: scene.Scene,
  ray: vec3.Ray,
  depth: int,
  var rng: vec3.Rng,
  var stats: TraceStats
): vec3.Vec3 {
  stats.rays_traced += 1;
  if depth <= 0 {
    return vec3.Vec3 {};
  }

  guard let hit ?= scene.hit_world(world.objects, ray, 0.001, 1000.0) else {
    return sky_color(ray, world.sun_dir);
  }

  let mat = world.materials[hit.material_id];
  guard let scattered ?= mat.scatter(
    ray, hit.point, hit.normal, hit.front_face, rng
  ) else {
    return vec3.Vec3 {};
  }

  var color = vec3.Vec3 {};
  if scattered.is_diffuse {
    // Jittered shadow ray toward the sun produces smooth soft shadow edges.
    let shadow_dir = world.sun_dir
        .add(rng.random_in_unit_sphere().scale(0.06))
        .unit();
    let shadow_ray = vec3.Ray {
      origin = copy hit.point,
      direction = shadow_dir,
    };
    stats.rays_traced += 1;
    let occluded = scene.hit_world(world.objects, shadow_ray, 0.001, 1000.0);
    if occluded == none {
      let ndotl = math.max(0.0, hit.normal.dot(world.sun_dir));
      let albedo = mat.surface_albedo(hit.point);
      color = albedo.mul(world.sun_color).scale(ndotl * 0.72);

      // Blinn-Phong specular accent on matte/satin surfaces.
      let spec_strength = mat.specular_strength();
      if spec_strength > 0.0 && ndotl > 0.0 {
        let view_dir = ray.direction.neg().unit();
        let half_vec = world.sun_dir.add(view_dir).unit();
        let ndoth = math.max(0.0, hit.normal.dot(half_vec));
        let spec = math.pow(ndoth, 48.0) * spec_strength;
        color = color.add(world.sun_color.scale(spec));
      }
    }

    let bounce = trace_ray(world, scattered.scattered, depth - 1, rng, stats);
    color = color.add(scattered.attenuation.mul(bounce).scale(0.68));
  } else {
    let bounce = trace_ray(world, scattered.scattered, depth - 1, rng, stats);
    color = scattered.attenuation.mul(bounce);
  }

  // Distance fog softly merges the infinite checkerboard into the horizon.
  if hit.dist > 14.0 {
    let fog = vec3.clamp_float((hit.dist - 14.0) / 48.0, 0.0, 1.0);
    color = color.lerp(sky_color(ray, world.sun_dir), fog);
  }
  return color;
}

// Applies gamma-2.0 encoding and quantizes a linear channel into [0, 255].
func to_channel_byte(linear_val: float): int {
  let clamped = vec3.clamp_float(linear_val, 0.0, 1.0);
  let gamma = math.sqrt(clamped) ?? 0.0;
  let scaled = math.floor(gamma * 255.999);
  if scaled < 0 {
    return 0;
  }
  if scaled > 255 {
    return 255;
  }
  return scaled;
}

// Renders the full scene into an RGB integer buffer and computes a parity hash.
func render_scene(config: RenderConfig, world: scene.Scene): RenderResult {
  let aspect = (config.width as float) / (config.height as float);
  let camera = scene.create_camera(
    vec3.vec3(0.2, 2.15, 5.2),
    vec3.vec3(0.0, 0.85, -0.4),
    vec3.vec3(0.0, 1.0, 0.0),
    0.44,
    aspect
  );

  var rgb: [int] = [];
  var checksum = 0;
  var stats = TraceStats {};
  let start_time = time.now();

  {
    let _timer = RenderGuard {
      label = f"Ray trace ({config.width}x{config.height} " +
          f"@ {config.samples} spp)",
      start_time = start_time,
      verbose = config.verbose,
      show_timing = config.show_timing,
    };

    let inv_w = 1.0 / (config.width as float);
    let inv_h = 1.0 / (config.height as float);
    let inv_samples = 1.0 / (config.samples as float);

    for row in range(config.height) {
      let y_from_bottom = config.height - 1 - row;
      for col in range(config.width) {
        // Independent deterministic seed per pixel keeps outputs reproducible.
        let pixel_seed =
            ((config.seed + row * 7919 + col * 104729) % 2147483646) + 1;
        var rng = vec3.Rng { state = pixel_seed };
        var accum = vec3.Vec3 {};

        for _ in range(config.samples) {
          let coord_u = ((col as float) + rng.next_float()) * inv_w;
          let coord_v = ((y_from_bottom as float) + rng.next_float()) * inv_h;
          let primary = camera.get_ray(coord_u, coord_v);
          let sample_color = trace_ray(
            world, primary, config.max_depth, rng, stats
          );
          accum = accum.add(sample_color);
        }

        let avg = accum.scale(inv_samples);
        let red = to_channel_byte(avg.x);
        let green = to_channel_byte(avg.y);
        let blue = to_channel_byte(avg.z);
        rgb.push(red);
        rgb.push(green);
        rgb.push(blue);

        checksum = (checksum * 131 + red) % 1000000007;
        checksum = (checksum * 131 + green) % 1000000007;
        checksum = (checksum * 131 + blue) % 1000000007;
      }
    }
  }

  let elapsed_sec = time.now() - start_time;
  return RenderResult {
    width = config.width,
    height = config.height,
    rgb = rgb,
    checksum = checksum,
    rays_traced = stats.rays_traced,
    elapsed_sec = elapsed_sec,
  };
}

// Serializes an RGB integer buffer into an ASCII PPM (P3) UTF-8 document.
func format_ppm(width: int, height: int, rgb: [int]): String {
  var lines: [String] = ["P3", f"{width} {height}", "255"];
  var idx = 0;
  for _ in range(height) {
    var row_tokens: [String] = [];
    for _ in range(width) {
      let red = rgb[idx];
      let green = rgb[idx + 1];
      let blue = rgb[idx + 2];
      row_tokens.push(f"{red} {green} {blue}");
      idx += 3;
    }
    lines.push(row_tokens.join(" "));
  }
  return lines.join("\n") + "\n";
}
