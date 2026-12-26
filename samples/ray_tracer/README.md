# Sapphire software ray tracer

A self-contained, multi-module 3D software ray tracer written in pure Sapphire
with zero external dependencies. It renders a gallery scene featuring a
refractive glass sphere, brushed gold and mirror chrome spheres, matte colored
spheres, a sapphire monolith box pedestal, and a procedural checkerboard floor
into an ASCII PPM (`P3`) image, producing bit-for-bit identical output across
Python, Lua 5.1, LuaJIT, and Native LLVM (`-t native --release`).

![Sapphire native software ray tracer render (800x450 @ 24 spp)](showcase.png)

## Concept and rendering mechanics

The renderer traces anti-aliased primary rays through a pinhole perspective
camera using independent deterministic per-pixel RNG seeding:

* **Closed-world geometry (`[Hittable]`)**: Intersects rays against spheres
  (`Sphere`), an infinite horizontal ground plane (`Plane`), and slab-tested
  axis-aligned boxes (`AxisBox`).
* **Closed-world materials (`[Material]`)**: Dispatches surface scattering
  across matte diffuse (`Lambertian`), procedural floor tiles
  (`CheckerLambertian`), rough/mirror metals (`Metal`), and Fresnel Schlick
  refractive glass (`Dielectric`).
* **Lighting and shading**: Combines direct directional sunlight with jittered
  soft shadow rays, Blinn-Phong specular highlights, recursive multi-bounce
  reflections/refractions, sky-gradient backdrop with sun disc, distance fog on
  the horizon, and gamma-2.0 tone encoding.
* **Cross-backend determinism**: Uses a Park-Miller PRNG (`minstd_rand`) whose
  intermediate product (`48271 * 2147483646`) stays exact inside IEEE 754
  doubles (Lua 5.1 / LuaJIT), Python integers, and native 64-bit integers.

## Architecture overview

The project is split into five focused modules plus a `std.testing` suite:

| Module | Responsibility | Key Sapphire constructs |
| :--- | :--- | :--- |
| [vec3.sp](vec3.sp) | `Vec3`, `Ray`, and deterministic `Rng` | Unboxed stack value structs, `var` borrows |
| [material.sp](material.sp) | `Material` trait and four surface shaders | Closed-world `[Material]` tagged-union dispatch |
| [scene.sp](scene.sp) | `Hittable` trait, primitives, `Camera`, and `Scene` | Closed-world `[Hittable]` dispatch, `HitRecord?` |
| [renderer.sp](renderer.sp) | `trace_ray`, `render_scene`, `RenderGuard`, `format_ppm` | Deterministic RAII `func __del__()`, `guard let ?=` |
| [main.sp](main.sp) | Standalone CLI flag parser, stats, and PPM writer | `std.os.args`, `std.fs.write_file`, `std.time.now` |
| [ray_tracer_test.sp](ray_tracer_test.sp) | Unit, geometry, CLI, and render-determinism tests | `std.testing` (`TestCase`, `expect_*`, `assert_*`) |

## Running and building

Run the lightweight default render (`64x36 @ 2 spp`) on any backend:

```bash
pipenv run sapphire run samples/ray_tracer/main.sp
pipenv run sapphire run samples/ray_tracer/main.sp -t lua
pipenv run sapphire run samples/ray_tracer/main.sp -t native --release
```

Build a standalone native release binary to render higher resolutions and write
a `.ppm` image (supported flags: `--width`, `--height`, `--samples`, `--depth`,
`--seed`, `--out <path>`, `--timing`, `--quiet`):

```bash
pipenv run sapphire build samples/ray_tracer/main.sp \
    -t native --release -o /tmp/raytracer
/tmp/raytracer --width 800 --height 450 --samples 24 --timing \
    --out /tmp/showcase.ppm
```

Run the native `std.testing` suite across all three targets:

```bash
pipenv run sapphire test samples/ray_tracer/
pipenv run sapphire test samples/ray_tracer/ -t lua
pipenv run sapphire test samples/ray_tracer/ -t native
```

## Measured native backend snapshot

Measured on Linux x86\_64 with `clang` 18 (`-O2`), LuaJIT 2.1, Lua 5.1, and
CPython 3.12, with byte-for-byte identical SHA-256 PPM output across all four
runtimes:

| Workload | Native (`-O2`) | LuaJIT 2.1 | Lua 5.1 | CPython 3.12 | Native speedup |
| :--- | ---: | ---: | ---: | ---: | :--- |
| `160x90 @ 4 spp` (compute) | 87.75 ms | 1,857.75 ms | 2,044.80 ms | 9,256.69 ms | 21.2x vs. LuaJIT, 105.5x vs. CPython |
| `160x90 @ 4 spp` (+ PPM) | 98.07 ms | 1,717.82 ms | 1,890.07 ms | 8,326.89 ms | 17.5x vs. LuaJIT, 84.9x vs. CPython |
| `320x180 @ 8 spp` (+ PPM) | 755.86 ms | 13,970.13 ms | 14,919.54 ms | — | 18.5x vs. LuaJIT, 19.7x vs. Lua 5.1 |
| `800x450 @ 24 spp` (28.6M rays) | 12.11 s | — | — | — | 2.36 Mrays/s (`4.23 MB` PPM in 270 ms) |
