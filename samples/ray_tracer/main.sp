/*
 * CLI entrypoint for the Sapphire software ray tracer showcase.
 *
 * Usage:
 *   sapphire run samples/ray_tracer/main.sp -- --width 320 --height 180 \
 *     --samples 8 --out render.ppm
 *   sapphire build samples/ray_tracer/main.sp -t native --release -o raytracer
 *   ./raytracer --width 640 --height 360 --samples 16 --out render.ppm
 */

import std.fs;
import std.os;
import std.time;

import samples.ray_tracer.renderer;
import samples.ray_tracer.scene;

export {
  CliConfig,
  parse_args,
}

// Parsed CLI flags combining render configuration and optional PPM output path.
struct CliConfig {
  var render: renderer.RenderConfig;
  var out_path: String = "";
}

// Parses command-line flags or returns an error message on invalid usage.
func parse_args(args: [String]): CliConfig?, String? {
  var cfg = CliConfig {
    render = renderer.RenderConfig {},
    out_path = "",
  };
  var arg_idx = 1;
  while arg_idx < args.size() {
    let flag = args[arg_idx];
    if flag == "--quiet" {
      cfg.render.verbose = false;
      arg_idx += 1;
    } else if flag == "--timing" {
      cfg.render.show_timing = true;
      arg_idx += 1;
    } else if flag == "--width" || flag == "--height" ||
        flag == "--samples" || flag == "--depth" || flag == "--seed" {
      if arg_idx + 1 >= args.size() {
        return none, f"Missing integer value after {flag}";
      }
      guard let parsed ?= args[arg_idx + 1].to_int(); parsed > 0 else {
        return none, f"Expected positive integer after {flag}";
      }
      if flag == "--width" {
        cfg.render.width = parsed;
      } else if flag == "--height" {
        cfg.render.height = parsed;
      } else if flag == "--samples" {
        cfg.render.samples = parsed;
      } else if flag == "--depth" {
        cfg.render.max_depth = parsed;
      } else {
        cfg.render.seed = parsed;
      }
      arg_idx += 2;
    } else if flag == "--out" {
      if arg_idx + 1 >= args.size() {
        return none, "Missing output path after --out";
      }
      cfg.out_path = args[arg_idx + 1];
      arg_idx += 2;
    } else {
      return none, f"Unknown flag: {flag}";
    }
  }
  return cfg, none;
}

// Runs the ray tracer CLI and prints summary, checksum, and optional timing.
func main() {
  let parsed_cfg, err_msg = parse_args(os.args());
  if let err ?= err_msg {
    print(f"Error: {err}");
    os.exit(1);
    return;
  }
  guard let cfg ?= parsed_cfg else {
    os.exit(1);
    return;
  }

  let world = scene.build_showcase_scene();
  let result = renderer.render_scene(cfg.render, world);

  print(
    f"Resolution: {result.width}x{result.height}, " +
    f"samples={cfg.render.samples}, depth={cfg.render.max_depth}"
  );
  print(f"Rays traced: {result.rays_traced}");
  print(f"Checksum: {result.checksum}");

  if cfg.render.show_timing {
    let render_ms = result.elapsed_sec * 1000.0;
    var krays_per_sec = 0.0;
    if result.elapsed_sec > 0.000001 {
      krays_per_sec =
          ((result.rays_traced as float) / result.elapsed_sec) / 1000.0;
    }
    print(
      f"Render time: {renderer.format_fixed_two(render_ms)} ms " +
      f"({renderer.format_fixed_two(krays_per_sec)} Krays/s)"
    );
  }

  if !cfg.out_path.empty() {
    let io_start = time.now();
    let ppm_text = renderer.format_ppm(result.width, result.height, result.rgb);
    let wrote_ok = fs.write_file(cfg.out_path, ppm_text);
    let io_ms = (time.now() - io_start) * 1000.0;
    if !wrote_ok {
      print(f"Error: failed to write PPM file to {cfg.out_path}");
      os.exit(1);
      return;
    }
    if cfg.render.show_timing {
      print(
        f"Wrote PPM: {cfg.out_path} ({ppm_text.size()} bytes in " +
        f"{renderer.format_fixed_two(io_ms)} ms)"
      );
    } else {
      print(f"Wrote PPM: {cfg.out_path} ({ppm_text.size()} bytes)");
    }
  }
}
