/*
 * E2E Parity Matrix: collections_hof_and_methods_test.sp
 * Verifies Python and Lua 5.1 parity for:
 *  - Array.map, filter, reduce (forward & reverse=true), reverse, in_place=true
 *  - Array.sort (default, by=, reverse=true, bool, NaN, >16 items merge-sort)
 *  - Array.pop (incl. empty & [int?]), Array.join (incl. [int?], custom sep)
 *  - Map.keys, Map.values, Map.clear
 *  - `for var` over arrays and maps (primitive write-back & struct mutation)
 */

struct Entry {
  var key: int;
  var tag: int;
}

@test
func test_array_map_filter_reduce_and_reverse(): int {
  let nums = [1, 2, 3, 4, 5];
  let doubled = nums.map((val: int) -> val * 2);
  let evens = doubled.filter((val: int) -> val % 4 == 0);
  // evens = [4, 8]
  let fwd = nums.reduce(0, (acc: int, val: int) -> acc * 10 + val);
  let rev = nums.reduce(
    0, (acc: int, val: int) -> acc * 10 + val, reverse = true
  );
  let reversed = nums.reverse();

  var mut_nums = [1, 2, 3, 4];
  mut_nums.map((val: int) -> val + 10, in_place = true);
  mut_nums.filter((val: int) -> val % 2 == 1, in_place = true);
  mut_nums.reverse(in_place = true);
  // mut_nums = [13, 11]

  var fixed: [int; 3] = [2, 4, 6];
  fixed.map((val: int) -> val + 1, in_place = true);
  fixed.reverse(in_place = true);
  // fixed = [7, 5, 3]

  let ok = evens.size() == 2 && evens[0] == 4 && evens[1] == 8
    && fwd == 12345 && rev == 54321
    && reversed[0] == 5 && reversed[4] == 1
    && mut_nums.size() == 2 && mut_nums[0] == 13 && mut_nums[1] == 11
    && fixed[0] == 7 && fixed[2] == 3;
  if ok {
    return 1;
  }
  return 0;
}

@test
func test_array_sort_stability_bool_nan_and_large_merge(): int {
  // 20 bools exercises Lua's _stable_sort merge-sort phase (RUN = 16).
  var flags: [bool] = [
    true, false, true, false, true, false, true, false, true, false,
    true, false, true, false, true, false, true, false, true, false,
  ];
  flags.sort(in_place = true);
  var bool_ok = true;
  for i in range(10) {
    if flags[i] != false {
      bool_ok = false;
    }
  }
  for i in range(10, 20) {
    if flags[i] != true {
      bool_ok = false;
    }
  }

  // 20 structs with reverse=true exercises Lua's _stable_sort_cmp merge phase.
  var items: [Entry] = [];
  for i in range(20) {
    items.push(Entry { key = i % 5, tag = i });
  }
  let desc = items.sort(
    by = (left: Entry, right: Entry) -> left.key - right.key,
    reverse = true
  );
  // Largest key (4) first; stability preserves relative tag order for ties.
  let stab_ok = desc[0].key == 4 && desc[0].tag == 4
    && desc[1].key == 4 && desc[1].tag == 9
    && desc[2].key == 4 && desc[2].tag == 14
    && desc[3].key == 4 && desc[3].tag == 19
    && desc[19].key == 0 && desc[19].tag == 15;

  // NaN sorts deterministically after finite floats on both backends.
  let nan_val = 0.0 / 0.0;
  let floats = [3.0, nan_val, -1.5, 2.0, nan_val];
  let sorted_f = floats.sort();
  let nan_ok = sorted_f[0] == -1.5 && sorted_f[1] == 2.0 && sorted_f[2] == 3.0
    && sorted_f[3] != sorted_f[3] && sorted_f[4] != sorted_f[4];

  if bool_ok && stab_ok && nan_ok {
    return 1;
  }
  return 0;
}

@test
func test_array_pop_and_join(): String {
  var ints: [int] = [10, 20];
  let p1 = ints.pop() ?? -1;
  let p2 = ints.pop() ?? -1;
  let p3 = ints.pop() ?? -1;

  var opts: [int?] = [5, none];
  var popped_none_tag = 0;
  if let popped ?= opts.pop() {
    if let _ ?= popped {
      popped_none_tag = 9;
    } else {
      popped_none_tag = 1;
    }
  }
  let joined_opts = [1, none, 3].join("|");
  let joined_bools = [true, false].join();
  return f"{p1},{p2},{p3},{popped_none_tag}|{joined_opts}|{joined_bools}";
}

@test
func test_map_keys_values_clear_and_for_var(): int {
  var scores: [String: int] = {"a": 10, "b": 20, "c": 30};
  let key_list = scores.keys();
  let val_list = scores.values();
  var val_sum = 0;
  for val in val_list {
    val_sum += val;
  }
  for var key, val in scores {
    let _ = key;
    val += 5;
  }
  let after_map_mut = scores["a"] + scores["b"] + scores["c"];
  scores.clear();

  var nums = [1, 2, 3];
  for var item in nums {
    item *= 10;
  }
  var structs = [Entry { key = 1, tag = 2 }, Entry { key = 3, tag = 4 }];
  for var entry in structs {
    entry.tag += entry.key;
  }

  let ok = key_list.size() == 3 && val_sum == 60 && after_map_mut == 75
    && scores.empty() && nums[0] == 10 && nums[2] == 30
    && structs[0].tag == 3 && structs[1].tag == 7;
  if ok {
    return 1;
  }
  return 0;
}
