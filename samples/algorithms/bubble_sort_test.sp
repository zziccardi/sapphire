/*
 * Unit tests for samples/algorithms/bubble_sort.sp
 */

import std.testing as testing;
import samples.algorithms.bubble_sort as bs;

struct BubbleSortTest {}

impl testing.TestCase for BubbleSortTest {
  @test
  func test_empty_and_single() {
    var empty_arr: [int] = [];
    bs.bubble_sort(empty_arr);
    self.expect_eq(empty_arr.size(), 0);

    var single = [42];
    bs.bubble_sort(single);
    self.expect_eq(single.size(), 1);
    self.expect_eq(single[0], 42);
  }

  @test
  func test_already_sorted() {
    var arr = [1, 2, 3, 4, 5];
    bs.bubble_sort(arr);
    self.expect_eq(arr, [1, 2, 3, 4, 5]);
  }

  @test
  func test_reverse_sorted_and_negatives() {
    var arr = [10, 3, 0, -4, -12];
    bs.bubble_sort(arr);
    self.expect_eq(arr, [-12, -4, 0, 3, 10]);
  }

  @test
  func test_duplicates() {
    var arr = [5, 1, 5, 2, 1, 3];
    bs.bubble_sort(arr);
    self.expect_eq(arr, [1, 1, 2, 3, 5, 5]);
  }
}
