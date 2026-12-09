/*
 * Quick Sort in Sapphire
 *
 * Demonstrates in-place Lomuto partitioning, recursive `var` (inout) array
 * borrowing, and built-in `Array.swap(i, j)`.
 *
 * TODO: Parameterize over `<T: Comparable>` once Sapphire supports trait
 * bounds on generic type parameters; uses concrete `int` for now.
 */

export {
  quick_sort,
}

func partition(low: int, high: int, var arr: [int]): int {
  let pivot = arr[high];
  var store_idx = low;

  for j in range(low, high) {
    if arr[j] <= pivot {
      arr.swap(store_idx, j);
      store_idx += 1;
    }
  }
  arr.swap(store_idx, high);
  return store_idx;
}

func quick_sort_range(low: int, high: int, var arr: [int]) {
  if low >= high {
    return;
  }

  let pivot_idx = partition(low, high, arr);
  if pivot_idx > 0 {
    quick_sort_range(low, pivot_idx - 1, arr);
  }
  quick_sort_range(pivot_idx + 1, high, arr);
}

func quick_sort(var arr: [int]) {
  if arr.size() < 2 {
    return;
  }
  quick_sort_range(0, arr.size() - 1, arr);
}

func main() {
  var values = [38, 27, 43, 3, 9, 82, 10];
  quick_sort(values);
  let formatted = values.map(x -> String.from(x)).join(", ");
  print(f"Quick sorted: [{formatted}]");
}
