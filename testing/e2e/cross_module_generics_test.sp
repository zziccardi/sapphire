/*
 * E2E Test: cross_module_generics_test.sp
 * Tests cross-module generic struct constructor/impl monomorphization,
 * generic struct fields holding caller-local types, generic plain struct
 * literals, and `static let` constants on generic structs.
 */

import testing.e2e.cross_module_generics_lib as gen_lib;

struct LocalItem {
  var score: int;
}

struct Holder {
  var cell: gen_lib.Cell<LocalItem>;
}

@test
func test_cross_module_generic_impl_and_static_let(): int {
  let default_scale = gen_lib.Cell.DEFAULT_SCALE;
  var c = gen_lib.Cell<int>(7);
  let before = c.get_value();
  c.set_value(12);
  let after = c.get_value();
  // 10 + 7 + 12 + 10 = 39
  return default_scale + before + after + c.get_scale();
}

@test
func test_cross_module_generic_field_with_local_struct(): int {
  var h = Holder {
    cell = gen_lib.Cell<LocalItem>(LocalItem { score = 25 }, 3),
  };
  let s1 = h.cell.get_value().score;
  h.cell.set_value(LocalItem { score = 40 });
  let s2 = h.cell.get_value().score;
  // 25 + 40 + 3 = 68
  return s1 + s2 + h.cell.get_scale();
}

@test
func test_cross_module_generic_plain_struct_literal(): int {
  let b = gen_lib.PlainBox<int> { item = 99 };
  return b.item;
}
