/*
 * Merge Sort in Sapphire
 *
 * Demonstrates divide-and-conquer sorting using `Array.slice(start, end)`,
 * integer midpoint division (`arr.size() / 2`), and non-mutating borrows.
 *
 * TODO: Parameterize over `<T: Comparable>` once Sapphire supports trait
 * bounds on generic type parameters; uses concrete `int` for now.
 */

export {
  merge_sort,
}

func merge(left: [int], right: [int]): [int] {
  var result: [int] = [];
  var i = 0;
  var j = 0;

  while i < left.size() && j < right.size() {
    if left[i] <= right[j] {
      let _ = result.push(left[i]);
      i += 1;
    } else {
      let _ = result.push(right[j]);
      j += 1;
    }
  }

  while i < left.size() {
    let _ = result.push(left[i]);
    i += 1;
  }

  while j < right.size() {
    let _ = result.push(right[j]);
    j += 1;
  }

  return result;
}

func merge_sort(arr: [int]): [int] {
  if arr.size() <= 1 {
    return copy arr;
  }

  let mid = arr.size() / 2;
  let left = merge_sort(arr.slice(0, mid));
  let right = merge_sort(arr.slice(mid));
  return merge(left, right);
}

func main() {
  let values = [38, 27, 43, 3, 9, 82, 10];
  let sorted = merge_sort(values);
  let orig_str = values.map(x -> String.from(x)).join(", ");
  let sorted_str = sorted.map(x -> String.from(x)).join(", ");
  print(f"Original: [{orig_str}]");
  print(f"Merge sorted: [{sorted_str}]");
}
