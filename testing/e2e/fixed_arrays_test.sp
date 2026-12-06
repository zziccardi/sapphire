/*
 * E2E Test: fixed_arrays_test.sp
 * Tests fixed-size array declarations [T; N] and .first() / .last() helpers.
 */

@test
func test_fixed_array_indexing(): int {
  let scores: [int; 3] = [10, 20, 30];
  return scores[0] + scores[1] + scores[2];
}

@test
func test_fixed_array_first_and_last(): int {
  let scores: [int; 3] = [10, 20, 30];
  let first = scores.first() ?? 0;
  let last = scores.last() ?? 0;
  return first + scores[1] + last;
}

@test
func test_dynamic_array_first_last_and_neg_get(): int {
  let items = [100, 200, 300, 400];
  let neg = items.get(-1) ?? 0;
  return (items.last() ?? 0) + (items.first() ?? 0) + neg;
}

@test
func test_fixed_array_assignment_to_dynamic(): int {
  let fixed: [int; 3] = [1, 2, 3];
  let dyn: [int] = fixed;
  return dyn.size();
}

@test
func test_fixed_array_mutation_by_index(): int {
  var fixed: [int; 3] = [10, 20, 30];
  fixed[2] = 99;
  return fixed.last() ?? 0;
}
