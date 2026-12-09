/*
 * Binary Search in Sapphire
 *
 * Demonstrates iterative binary search returning `int?` (`none` when absent)
 * and overflow-safe integer midpoint calculation (`low + (high - low) / 2`).
 *
 * TODO: Parameterize over `<T: Comparable>` once Sapphire supports trait
 * bounds on generic type parameters; uses concrete `int` for now.
 */

export {
  binary_search,
}

func binary_search(arr: [int], target: int): int? {
  if arr.empty() {
    return none;
  }

  var low = 0;
  var high = arr.size() - 1;

  while low <= high {
    let mid = low + (high - low) / 2;
    let val = arr[mid];

    if val == target {
      return mid;
    } else if val < target {
      low = mid + 1;
    } else {
      if mid == 0 {
        return none;
      }
      high = mid - 1;
    }
  }

  return none;
}

func main() {
  let sorted = [2, 5, 8, 12, 16, 23, 38, 56, 72, 91];
  if let idx ?= binary_search(sorted, 23) {
    print(f"Found 23 at index {idx}");
  }

  let missing = binary_search(sorted, 40);
  if missing == none {
    print("40 not found");
  }
}
