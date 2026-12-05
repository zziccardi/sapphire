/*
 * E2E Test: generics_test.sp
 * Tests monomorphization and specialization of generic structs and functions,
 * including type inference, nested structs, optionals, and collections.
 */

struct Box<T> {
  var item: T;
}

impl Box<T> {
  func get_item(): T {
    return copy self.item;
  }
}

struct Pair<K, V> {
  var first: K;
  var second: V;
}

struct Score {
  var points: int;
}

func wrap_double<T>(val: int): int {
  return val * 2;
}

func identity<T>(x: T): T {
  return copy x;
}

@test
func test_generic_struct_int(): int {
  let b = Box<int> { item = 42 };
  return b.get_item();
}

@test
func test_generic_struct_string_len(): int {
  let b = Box<String> { item = "Sapphire" };
  return b.item.size();
}

@test
func test_generic_function_specialization(): int {
  return wrap_double<int>(21);
}

@test
func test_generic_function_type_param_and_inference(): int {
  let a = identity(17);
  let s = identity(Score { points = 25 });
  return a + s.points;
}

@test
func test_generic_struct_with_optional_and_array(): int {
  let p = Pair<Score, int?> { first = Score { points = 12 }, second = 8 };
  let boxed_arr = Box<[int]> { item = [1, 2, 3, 4] };
  var sum = p.first.points + (p.second ?? 0);
  for n in boxed_arr.get_item() {
    sum += n;
  }
  return sum;
}
