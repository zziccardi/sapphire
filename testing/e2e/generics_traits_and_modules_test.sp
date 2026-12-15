/*
 * E2E Parity Matrix: generics_traits_and_modules_test.sp
 * Verifies Python and Lua 5.1 parity for:
 *  - Generic traits (`trait Container<T>`), `impl Trait for GenericStruct<T>`
 *    with trait default methods, `struct Child<T>: Base`, generic RAII/copy
 *  - Nested `Outer<Inner<T>>`, `Box<int?>`, generic `var` param function
 *  - Cross-module generic function import, re-exports, export aliases,
 *    and diamond module imports sharing enum keys and trait impls
 *  - Multi-parent `: Parent1(...), Parent2(...)` init chaining & trait conflict
 *    override + qualified ancestor dispatch
 *  - Host-keyword identifier mangling parity (`class`, `def`, `pass`, `pass_`,
 *    `local`, `end`, `repeat`, `until`)
 */

import cross_module_reexport_lib;
import cross_module_diamond_left;
import cross_module_diamond_right;

var GEN_DROPS: int = 0;

trait Container<T> {
  func get_item(): T;
}

trait Greetable {
  func label(): int;
  func doubled_label(): int {
    return self.label() * 2;
  }
}

struct BaseTag {
  var base_id: int;
}

struct TaggedBox<T> : BaseTag {
  var payload: T;
}

impl Container<T> for TaggedBox<T> {
  func get_item(): T {
    return copy self.payload;
  }
}

impl Greetable for TaggedBox<T> {
  func label(): int {
    return self.base_id + 5;
  }
}

struct GenericGuard<T> {
  var item: T;
  var weight: int;
}

impl GenericGuard<T> {
  func __del__() {
    GEN_DROPS += self.weight;
  }

  func __copy__(): GenericGuard<T> {
    return GenericGuard<T> { item = copy self.item, weight = self.weight * 2 };
  }
}

struct InnerWrap<T> {
  var val: T;
}

struct OuterWrap<U> {
  var inner: U;
}

trait Scoreable {
  func score(): int;
}

struct ParentOne {
  var one_v: int;
}
impl ParentOne {
  func __init__(val: int = 10) {
    self.one_v = val;
  }
}
impl Scoreable for ParentOne {
  func score(): int {
    return self.one_v;
  }
}

struct ParentTwo {
  var two_v: int;
}
impl ParentTwo {
  func __init__(var acc: int, scale: int = 2) {
    acc += 3;
    self.two_v = acc * scale;
  }
}
impl Scoreable for ParentTwo {
  func score(): int {
    return self.two_v;
  }
}

struct MultiChild : ParentOne, ParentTwo {
  var bonus: int;
}
impl MultiChild {
  func __init__(var acc: int) : ParentOne(val = 7), ParentTwo(scale = 4, acc = acc) {
    self.bonus = 1;
  }
}
impl Scoreable for MultiChild {
  func score(): int {
    return ParentOne.score(self) + ParentTwo.score(self) + self.bonus;
  }
}

struct KeywordStruct {
  var class: int;
  var local: int;
  var end: int;
  var pass: int;
  var pass_: int;
}

func use_container(box: Container<int>): int {
  return box.get_item();
}

func use_greetable(item: Greetable): int {
  return item.doubled_label();
}

@test
func test_generic_traits_inheritance_raii_and_nested(): int {
  let int_box = TaggedBox<int> { base_id = 10, payload = 42 };
  let str_box = TaggedBox<String> { base_id = 3, payload = "ok" };
  let opt_box = InnerWrap<int?> { val = none };
  let nested = OuterWrap<InnerWrap<int>> {
    inner = InnerWrap<int> { val = 99 }
  };

  GEN_DROPS = 0;
  {
    let g_int = GenericGuard<int> { item = 1, weight = 10 };
    let g_copy = copy g_int;
    let g_str = GenericGuard<String> { item = "a", weight = 5 };
    let _ = g_copy.weight + g_str.weight;
  }
  // Drops: 10 + 20 + 5 = 35
  let ok = use_container(int_box) == 42 && str_box.get_item() == "ok"
    && use_greetable(int_box) == 30 && use_greetable(str_box) == 16
    && opt_box.val == none && nested.inner.val == 99 && GEN_DROPS == 35;
  if ok {
    return 1;
  }
  return 0;
}

@test
func test_cross_module_generics_reexports_and_diamond(): int {
  let id_int = cross_module_reexport_lib.identity_val(17);
  let id_str = cross_module_reexport_lib.identity_val("hi");
  var first = 3;
  var second = 9;
  cross_module_reexport_lib.swap_pair(first, second);
  let aliased = cross_module_reexport_lib.aliased_helper(4);
  let reexp = cross_module_reexport_lib.BaseActor { base_power = 50 };

  let table: [cross_module_reexport_lib.SharedKey: cross_module_reexport_lib.Describable] = {
    cross_module_diamond_left.make_left_key(): cross_module_diamond_left.LeftItem { score = 5 },
    cross_module_diamond_right.make_right_key(): cross_module_diamond_right.RightItem { weight = 7 },
  };
  let left_v = table[cross_module_reexport_lib.SharedKey.First].describe();
  let right_v = table[cross_module_reexport_lib.SharedKey.Second].describe();

  let ok = id_int == 17 && id_str == "hi" && first == 9 && second == 3
    && aliased == 13 && reexp.base_power == 50 && left_v == 15 && right_v == 14;
  if ok {
    return 1;
  }
  return 0;
}

@test
func test_multiparent_init_trait_override_and_keyword_mangling(): int {
  var acc = 2;
  let child = MultiChild(acc);
  // ParentOne(7) -> one_v=7; ParentTwo(acc=2->5, scale=4) -> two_v=20; bonus=1
  let child_score = child.score();

  let def = 1;
  let repeat = 2;
  let until = 3;
  let kw = KeywordStruct {
    class = 10, local = 20, end = 30, pass = 40, pass_ = 50
  };
  let kw_sum = def + repeat + until + kw.class + kw.local + kw.end
    + kw.pass + kw.pass_;

  if acc == 5 && child_score == 28 && kw_sum == 156 {
    return 1;
  }
  return 0;
}
