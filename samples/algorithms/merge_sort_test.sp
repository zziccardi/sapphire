/*
 * Unit tests for samples/algorithms/merge_sort.sp
 */

import std.testing as testing;
import samples.algorithms.merge_sort as ms;

struct MergeSortTest {}

impl testing.TestCase for MergeSortTest {
  @test
  func test_empty_and_single() {
    let empty_arr: [int] = [];
    self.expect_eq(ms.merge_sort(empty_arr), []);

    let single = [99];
    self.expect_eq(ms.merge_sort(single), [99]);
  }

  @test
  func test_preserves_input_and_sorts() {
    let original = [5, 2, 8, 1, 9, 2];
    let sorted = ms.merge_sort(original);
    self.expect_eq(sorted, [1, 2, 2, 5, 8, 9]);
    self.expect_eq(original, [5, 2, 8, 1, 9, 2]);
  }

  @test
  func test_reverse_and_negatives() {
    let arr = [4, 0, -1, -7, -10];
    self.expect_eq(ms.merge_sort(arr), [-10, -7, -1, 0, 4]);
  }
}
