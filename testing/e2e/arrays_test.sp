/*
 * E2E Test: arrays_test.sp
 * Tests array creation, 0-based indexing, bounds behavior, element mutation, and size.
 */

@test
func test_array_indexing(): int {
  let numbers = [10, 20, 30, 40];
  return numbers[1];
}

@test
func test_array_size(): int {
  let items = [1, 2, 3, 4, 5];
  return items.size();
}

@test
func test_array_mutation(): int {
  var mut_arr = [1, 2, 3];
  mut_arr[1] = 99;
  return mut_arr[1];
}

@test
func test_array_push(): int {
  var mut_arr = [5, 10];
  mut_arr.push(15);
  return mut_arr.size();
}

@test
func test_array_contains(): int {
  let items = [100, 200, 300];
  if items.contains(200) {
    return 1;
  }
  return 0;
}

@test
func test_array_get(): int {
  let items = [10, 20, 30];
  let val_found = items.get(1);
  let val_oob = items.get(99);
  if val_found == 20 && val_oob == none {
    return 1;
  }
  return 0;
}

@test
func test_array_swap(): int {
  var items = [10, 20, 30];
  items.swap(0, 2);
  items.swap(1, -1);
  items.swap(0, 100);
  if items[0] == 30 && items[1] == 10 && items[2] == 20 {
    return 1;
  }
  return 0;
}


@test
func test_array_slice(): int {
  let nums = [10, 20, 30, 40, 50];
  let mid = nums.slice(1, 4);
  let tail = nums.slice(-2);
  let empty = nums.slice(4, 2);
  // mid = [20, 30, 40] (sum 90), tail = [40, 50] (sum 90), empty.size() = 0
  var total = empty.size();
  for v in mid {
    total += v;
  }
  for v in tail {
    total += v;
  }
  return total;
}

func append_to_first_row(var grid: [[int]]) {
  if var row ?= grid.get(0) {
    row.push(20);
  }
}

@test
func test_nested_dynamic_array_mutation(): int {
  var grid = [[10]];
  append_to_first_row(grid = grid);
  grid[0].push(30);
  return grid[0][0] + grid[0][1] + grid[0][2];
}

