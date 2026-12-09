/*
 * Unit tests for samples/algorithms/binary_search.sp
 */

import std.testing as testing;
import samples.algorithms.binary_search as bsearch;

struct BinarySearchTest {}

impl testing.TestCase for BinarySearchTest {
  @test
  func test_empty_and_single() {
    let empty_arr: [int] = [];
    self.expect_none(bsearch.binary_search(empty_arr, 10));

    let single = [7];
    self.expect_eq(bsearch.binary_search(single, 7) ?? -1, 0);
    self.expect_none(bsearch.binary_search(single, 3));
    self.expect_none(bsearch.binary_search(single, 9));
  }

  @test
  func test_boundaries_and_middle() {
    let arr = [-10, -3, 0, 4, 9, 15, 22];
    self.expect_eq(bsearch.binary_search(arr, -10) ?? -1, 0);
    self.expect_eq(bsearch.binary_search(arr, 4) ?? -1, 3);
    self.expect_eq(bsearch.binary_search(arr, 22) ?? -1, 6);
  }

  @test
  func test_missing_targets() {
    let arr = [10, 20, 30, 40, 50];
    self.expect_none(bsearch.binary_search(arr, 5));
    self.expect_none(bsearch.binary_search(arr, 25));
    self.expect_none(bsearch.binary_search(arr, 60));
  }
}
