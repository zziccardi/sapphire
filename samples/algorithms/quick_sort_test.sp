/*
 * Unit tests for samples/algorithms/quick_sort.sp
 */

import std.testing as testing;
import samples.algorithms.quick_sort as qs;

struct QuickSortTest {}

impl testing.TestCase for QuickSortTest {
  @test
  func test_empty_and_single() {
    var empty_arr: [int] = [];
    qs.quick_sort(empty_arr);
    self.expect_eq(empty_arr.size(), 0);

    var single = [7];
    qs.quick_sort(single);
    self.expect_eq(single, [7]);
  }

  @test
  func test_sorted_and_reverse() {
    var sorted_arr = [-3, 0, 2, 8, 15];
    qs.quick_sort(sorted_arr);
    self.expect_eq(sorted_arr, [-3, 0, 2, 8, 15]);

    var rev = [9, 7, 5, 3, 1];
    qs.quick_sort(rev);
    self.expect_eq(rev, [1, 3, 5, 7, 9]);
  }

  @test
  func test_all_equal_and_duplicates() {
    var equal_arr = [4, 4, 4, 4];
    qs.quick_sort(equal_arr);
    self.expect_eq(equal_arr, [4, 4, 4, 4]);

    var dupes = [3, 1, 2, 1, 3, 0];
    qs.quick_sort(dupes);
    self.expect_eq(dupes, [0, 1, 1, 2, 3, 3]);
  }
}
