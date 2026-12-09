/*
 * Unit tests for samples/data_structures/binary_search_tree.sp
 */

import std.testing as testing;
import samples.data_structures.binary_search_tree as bst_lib;

struct BinarySearchTreeTest {}

impl testing.TestCase for BinarySearchTreeTest {
  @test
  func test_empty_tree() {
    var bst = bst_lib.BinarySearchTree();
    self.expect_true(bst.empty());
    self.expect_eq(bst.size(), 0);
    self.expect_false(bst.contains(10));
    self.expect_none(bst.min_value());
    self.expect_eq(bst.inorder(), []);
  }

  @test
  func test_insert_inorder_and_duplicates() {
    var bst = bst_lib.BinarySearchTree();
    self.expect_true(bst.insert(50));
    self.expect_true(bst.insert(30));
    self.expect_true(bst.insert(70));
    self.expect_true(bst.insert(20));
    self.expect_true(bst.insert(40));
    self.expect_false(bst.insert(30));

    self.expect_false(bst.empty());
    self.expect_eq(bst.size(), 5);
    self.expect_eq(bst.inorder(), [20, 30, 40, 50, 70]);
  }

  @test
  func test_contains_and_min_value() {
    var bst = bst_lib.BinarySearchTree();
    for val in [15, 10, 25, -5, 12, 30] {
      let _ = bst.insert(val);
    }

    self.expect_eq(bst.min_value() ?? 0, -5);
    self.expect_true(bst.contains(-5));
    self.expect_true(bst.contains(12));
    self.expect_true(bst.contains(30));
    self.expect_false(bst.contains(99));
    self.expect_false(bst.contains(-10));
  }
}
