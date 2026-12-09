/*
 * Unit tests for samples/data_structures/linked_list.sp
 */

import std.testing as testing;
import samples.data_structures.linked_list as ll;

struct LinkedListTest {}

impl testing.TestCase for LinkedListTest {
  @test
  func test_empty_list() {
    var list = ll.LinkedList();
    self.expect_true(list.empty());
    self.expect_eq(list.size(), 0);
    self.expect_false(list.contains(10));
    self.expect_none(list.pop_front());
    self.expect_eq(list.to_array(), []);
  }

  @test
  func test_push_front_and_back() {
    var list = ll.LinkedList();
    list.push_front(2);
    list.push_front(1);
    list.push_back(3);
    list.push_back(4);

    self.expect_false(list.empty());
    self.expect_eq(list.size(), 4);
    self.expect_eq(list.to_array(), [1, 2, 3, 4]);
    self.expect_true(list.contains(1));
    self.expect_true(list.contains(4));
    self.expect_false(list.contains(99));
  }

  @test
  func test_pop_front_sequence() {
    var list = ll.LinkedList();
    list.push_back(10);
    list.push_back(20);
    list.push_back(30);

    self.expect_eq(list.pop_front() ?? -1, 10);
    self.expect_eq(list.pop_front() ?? -1, 20);
    self.expect_eq(list.size(), 1);
    self.expect_eq(list.pop_front() ?? -1, 30);
    self.expect_true(list.empty());
    self.expect_none(list.pop_front());
  }
}
