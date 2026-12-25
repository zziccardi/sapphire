/*
 * Native std.testing suite for the Sapphire software ray tracer.
 * Verifies vector math, cross-backend PRNG determinism, closed-world Hittable
 * and Material dispatch, PPM formatting, and deterministic render checksums.
 */

import std.testing;

import samples.ray_tracer.main as cli;
import samples.ray_tracer.material;
import samples.ray_tracer.renderer;
import samples.ray_tracer.scene;
import samples.ray_tracer.vec3;

struct RayTracerTestSuite {}

impl testing.TestCase for RayTracerTestSuite {
  @test
  func test_vec3_operations() {
    let lhs = vec3.vec3(1.0, 2.0, 3.0);
    let rhs = vec3.vec3(4.0, -5.0, 6.0);
    let summed = lhs.add(rhs);
    self.expect_almost_eq(summed.x, 5.0, 0.0001);
    self.expect_almost_eq(summed.y, -3.0, 0.0001);
    self.expect_almost_eq(summed.z, 9.0, 0.0001);

    self.expect_almost_eq(lhs.dot(rhs), 12.0, 0.0001);
    let crossed = vec3.vec3(1.0, 0.0, 0.0).cross(vec3.vec3(0.0, 1.0, 0.0));
    self.expect_almost_eq(crossed.z, 1.0, 0.0001);

    let norm = vec3.vec3(3.0, 4.0, 0.0).unit();
    self.expect_almost_eq(norm.x, 0.6, 0.0001);
    self.expect_almost_eq(norm.y, 0.8, 0.0001);

    let reflected = vec3.vec3(1.0, -1.0, 0.0).reflect(vec3.vec3(0.0, 1.0, 0.0));
    self.expect_almost_eq(reflected.x, 1.0, 0.0001);
    self.expect_almost_eq(reflected.y, 1.0, 0.0001);
  }

  @test
  func test_rng_determinism_and_bounds() {
    var first = vec3.Rng { state = 42 };
    var second = vec3.Rng { state = 42 };
    for _ in range(10) {
      let val_a = first.next_float();
      let val_b = second.next_float();
      self.expect_almost_eq(val_a, val_b, 0.0000001);
      self.expect_true(val_a > 0.0 && val_a < 1.0);
    }
    let pt = first.random_in_unit_sphere();
    self.expect_true(pt.length_sq() < 1.0);
  }

  @test
  func test_hittable_primitives() {
    let world_objs: [scene.Hittable] = [
      scene.Sphere {
        center = vec3.vec3(0.0, 0.0, -4.0),
        radius = 1.0,
        material_id = 0,
      },
      scene.Plane { height_y = -1.0, material_id = 1 },
      scene.AxisBox {
        min_corner = vec3.vec3(2.0, -1.0, -5.0),
        max_corner = vec3.vec3(4.0, 1.0, -3.0),
        material_id = 2,
      },
    ];

    let sphere_ray = vec3.Ray {
      origin = vec3.vec3(0.0, 0.0, 0.0),
      direction = vec3.vec3(0.0, 0.0, -1.0),
    };
    let sphere_hit = self.assert_not_none(
      scene.hit_world(world_objs, sphere_ray, 0.001, 100.0)
    );
    self.expect_eq(sphere_hit.material_id, 0);
    self.expect_almost_eq(sphere_hit.dist, 3.0, 0.0001);
    self.expect_true(sphere_hit.front_face);

    let box_ray = vec3.Ray {
      origin = vec3.vec3(3.0, 0.0, 0.0),
      direction = vec3.vec3(0.0, 0.0, -1.0),
    };
    let box_hit = self.assert_not_none(
      scene.hit_world(world_objs, box_ray, 0.001, 100.0)
    );
    self.expect_eq(box_hit.material_id, 2);
    self.expect_almost_eq(box_hit.dist, 3.0, 0.0001);
    self.expect_almost_eq(box_hit.normal.z, 1.0, 0.0001);

    let plane_ray = vec3.Ray {
      origin = vec3.vec3(-5.0, 1.0, 0.0),
      direction = vec3.vec3(0.0, -1.0, 0.0),
    };
    let plane_hit = self.assert_not_none(
      scene.hit_world(world_objs, plane_ray, 0.001, 100.0)
    );
    self.expect_eq(plane_hit.material_id, 1);
    self.expect_almost_eq(plane_hit.dist, 2.0, 0.0001);
  }

  @test
  func test_materials_and_cli_parsing() {
    var rng = vec3.Rng { state = 99 };
    let ray = vec3.Ray {
      origin = vec3.vec3(0.0, 2.0, 0.0),
      direction = vec3.vec3(0.0, -1.0, 0.0),
    };
    let point = vec3.vec3(0.5, 0.0, 0.5);
    let normal = vec3.vec3(0.0, 1.0, 0.0);

    let glass = material.Dielectric {
      ior = 1.5,
      tint = vec3.vec3(1.0, 1.0, 1.0),
    };
    let res = self.assert_not_none(
      glass.scatter(ray, point, normal, true, rng)
    );
    self.expect_false(res.is_diffuse);

    let parsed, err = cli.parse_args([
      "raytracer",
      "--width",
      "64",
      "--height",
      "36",
      "--samples",
      "4",
      "--quiet",
      "--timing",
    ]);
    self.expect_none(err);
    let cfg = self.assert_not_none(parsed);
    self.expect_eq(cfg.render.width, 64);
    self.expect_eq(cfg.render.height, 36);
    self.expect_eq(cfg.render.samples, 4);
    self.expect_false(cfg.render.verbose);
    self.expect_true(cfg.render.show_timing);
  }

  @test
  func test_small_render_determinism_and_ppm() {
    let world = scene.build_showcase_scene();
    let cfg = renderer.RenderConfig {
      width = 16,
      height = 12,
      samples = 2,
      max_depth = 4,
      seed = 1337,
      verbose = false,
    };
    let first = renderer.render_scene(cfg, world);
    let second = renderer.render_scene(cfg, world);

    self.expect_eq(first.rgb.size(), 16 * 12 * 3);
    self.expect_eq(first.checksum, second.checksum);
    self.expect_eq(first.rays_traced, second.rays_traced);
    self.expect_true(first.rays_traced > 16 * 12 * 2);

    let ppm = renderer.format_ppm(first.width, first.height, first.rgb);
    self.expect_true(ppm.contains("P3\n16 12\n255\n"));
  }
}
