/*
 * Bubble Sort in Sapphire
 *
 * Demonstrates in-place array sorting via mutable `var` parameters, early-exit
 * optimization, and built-in `Array.swap(i, j)`.
 *
 * TODO: Parameterize over `<T: Comparable>` once Sapphire supports trait
 * bounds on generic type parameters; uses concrete `int` for now.
 */

export {
  bubble_sort,
}

func bubble_sort(var arr: [int]) {
  let n = arr.size();
  if n < 2 {
    return;
  }

  for i in range(n - 1) {
    var swapped = false;
    for j in range(n - 1 - i) {
      if arr[j] > arr[j + 1] {
        arr.swap(j, j + 1);
        swapped = true;
      }
    }
    if !swapped {
      break;
    }
  }
}

func main() {
  var values = [64, 34, 25, 12, 22, 11, 90];
  bubble_sort(values);
  let formatted = values.map(x -> String.from(x)).join(", ");
  print(f"Bubble sorted: [{formatted}]");
}
