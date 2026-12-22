# Built-in functions and types

This document provides a comprehensive reference for the standard built-in functions, primitive types, collections, and memory management constructs in the Sapphire language.

## Overview

Sapphire provides a set of built-in primitive types, strongly typed collections,
memory-management primitives, and standard functions. Built-ins are globally
available without requiring explicit module imports.

> **Naming convention**: Sapphire signals mutability with `var` bindings
> (`if var v ?= map.get(k)`, `for var v in arr`, `for var k, v in map`) and
> `in_place = true` named arguments (for example, `arr.filter(fn, in_place =
> true)`, `arr.sort(in_place = true)`) rather than `_mut` method suffixes.

## Built-in functions

### The print function

The `print` function is Sapphire's primary output primitive for writing textual data to standard output (`stdout`).

#### Signature and definition

```sapphire
func print(value: String)
```

* **Parameters**: `value` – a `String` expression (or an expression evaluated to a string via string concatenation).
* **Return type**: None (returns no value).

#### Description and behavior

`print` emits the specified string followed by a newline character to standard
output.

#### Usage examples

```sapphire
// Simple string output
print("Hello, Sapphire!");

// Printing string expressions and variables
let user = "Alice";
let score = 100;
print(f"Player {user} achieved a score of {score}");
```

### The assert function

The `assert` function verifies a runtime invariant and aborts execution with an error if the condition evaluates to `false`.

#### Signature and definition

```sapphire
func assert(cond: bool, msg: String = "assertion failed"): void
```

* **Parameters**:
  * `cond` – a `bool` condition expected to be `true`.
  * `msg` – an optional failure message (defaults to `"assertion failed"`).
* **Return type**: `void` (returns no value).

### The range function

The `range` function produces a sequence of integers over a half-open interval
`[start, stop)`.

#### Signature and definition

```sapphire
func range(stop: int): Range
func range(start: int, stop: int): Range
func range(start: int, stop: int, step: int = 1): Range
```

* **Parameters**:
  * `stop` – Exclusive upper bound integer.
  * `start` – Inclusive lower bound integer (defaults to `0` if omitted).
  * `step` – Increment/decrement step integer (defaults to `1` if omitted).
* **Return type**: `Range` – a first-class range sequence type.

#### Description and behavior

`range` creates a half-open numerical range. It is primarily used with `for-in`
loops for count-based or step-based iteration.
* **Positive step**: Iterates while `current < stop`.
* **Negative step**: Iterates while `current > stop`.
* **Zero step**: Panics / raises a runtime error (`step` must be non-zero).

#### Usage examples

```sapphire
// Iterate 0 through 4 (5 iterations)
for i in range(5) {
  print(String.from(i));
}

// Iterate 2 through 9 with step of 2
for i in range(2, 10, 2) {
  print(String.from(i));  // 2, 4, 6, 8
}

// Store a range in a variable
let r: Range = range(0, 5);
for i in r {
  print(String.from(i));
}
```

## Built-in types and structures

### String

The `String` type represents textual data encoded in UTF-8.

#### Key properties and semantics

* **Reference type**: Unlike primitive numeric types (`int`, `float`) and `bool` which have value semantics, `String` is a reference-passed type subject to Sapphire's scope-bound aliasing rules.
* **Immutability**: Strings in Sapphire are immutable once instantiated. String operations produce new string instances rather than mutating existing data.
* **Enum conversions**: Converting an `enum` variant to `String` requires
  explicit conversion via `variant as String`, `String.from(variant)`, or
  f-string interpolation (`f"Level: {variant}"`); `+` only concatenates
  `String` with `String`. Converting `String` to an enum variant requires
  explicit fallible parsing via `EnumName.from(val)`.

#### Built-in methods

Sapphire provides standard methods on `String` instances. Methods that do not find a match return `none` via optional types (`T?`) rather than throwing exceptions or returning sentinel values like `-1`.

| Method signature | Description |
| :--- | :--- |
| `String.from(val: <primitive> \| <enum> \| String): String` | Static constructor intrinsic that converts any primitive (`int`, `float`, `bool`), `enum`, or `String` to a `String`. |
| `size(): int` | Returns the number of characters in the string. |
| `empty(): bool` | Returns `true` if `size() == 0`, otherwise `false`. |
| `lower(): String` | Returns a new string with ASCII letters converted to lowercase (non-ASCII case folding is backend-defined in `v0.1`). |
| `upper(): String` | Returns a new string with ASCII letters converted to uppercase (non-ASCII case folding is backend-defined in `v0.1`). |
| `strip(chars: String? = none): String` | Returns a copy with leading & trailing ASCII whitespace (or characters in `chars`) removed (non-ASCII whitespace is backend-defined in `v0.1`). |
| `split(sep: String? = none): [String]`  | Splits the string by `sep` delimiter into an array of substrings. |
| `contains(sub: String): bool` | Returns `true` if `sub` is present within the string. |
| `starts_with(prefix: String): bool` | Returns `true` if the string starts with `prefix`. |
| `ends_with(suffix: String): bool` | Returns `true` if the string ends with `suffix`. |
| `find(sub: String, start: int = 0, reverse: bool = false): int?` | Searches for `sub` and returns its index, or `none` if not found. |
| `slice(start: int, end: int? = none): String` | Returns a 0-indexed half-open substring `[start, end)`, supporting negative indices. |
| `to_int(radix: int = 10): int?` | Parses the string as an integer with optional `radix` (rejecting underscores). Returns `none` if parsing fails. |
| `to_float(): float?` | Parses the string as a floating-point number (rejecting underscores; supports `±inf`, `±infinity`, `nan`). Returns `none` if parsing fails. |
| `to_bool(): bool?` | Parses `"true"` or `"false"` (case-insensitive) as a boolean. Returns `none` if parsing fails. |

### Enum associated methods

Every custom `enum` type implicitly provides a static associated function for fallible conversion from integer discriminators or string variant names into enum values:

| Method signature | Description |
| :--- | :--- |
| `EnumName.from(val: int \| String): EnumName?` | Converts an integer discriminator or string variant name into an `EnumName?`. Returns `none` if no variant matches. |

#### Usage example

```sapphire
enum Direction {
  North = 1,
  South = 2,
}

if let d ?= Direction.from(1) {
  // d is Direction.North
}

if let d ?= Direction.from("South") {
  // d is Direction.South
}

let invalid = Direction.from(99);  // none
```

#### Conversions and casting for string-based enums

String-based enums in Sapphire (enums whose variants are assigned string values) support explicit static casting to strings and fallible runtime parsing back into enum variants.

##### 1. Converting to `String`

Converting a variant of a string-based enum to `String` uses explicit casting
via `as String`, `String.from(variant)`, or f-string interpolation:

```sapphire
enum LogLevel {
  Info = "INFO",
  Warn = "WARN",
  Error = "ERROR",
}

let level: LogLevel = LogLevel.Info;

// Interpolation with f-strings
let msg: String = f"Level: {level}";  // "Level: INFO"

// Explicit static cast via `as`
let raw_str: String = level as String;  // "INFO"

// Conversion via String.from
let str_val: String = String.from(level);  // "INFO"
```

##### 2. Fallible parsing from `String` (`EnumName.from`)

Directly casting a string to an enum variant using `as` is prohibited (e.g. `"INFO" as LogLevel` results in a compile error) because string parsing is inherently fallible. Parsing a string into a string-based enum value is accomplished via `EnumName.from(val: String)`, which performs a two-stage evaluation:

1. **Value lookup**: Evaluates whether `val` matches the assigned string value of any variant (e.g., `"INFO"` -> `LogLevel.Info`).
2. **Name lookup**: If no string value matches, evaluates whether `val` matches the identifier name of any variant (e.g., `"Info"` -> `LogLevel.Info`).
3. If neither lookup succeeds, `EnumName.from` returns `none`.

```sapphire
// Stage 1: Value lookup (matches variant value "INFO")
if let level ?= LogLevel.from("INFO") {
  // level is LogLevel.Info
}

// Stage 2: Name lookup (matches variant name "Info")
if let level ?= LogLevel.from("Info") {
  // level is LogLevel.Info
}

// Unmatched string returns none
let unknown = LogLevel.from("DEBUG");  // none
```

##### Detailed method behavior

* **`size(): int`**

  Returns the length of the string in characters (codepoints).
  ```sapphire
  let len = "Hello".size();  // 5
  ```

* **`empty(): bool`**

  Returns `true` if the string length is zero (`size() == 0`).
  ```sapphire
  let is_blank = "".empty();  // true
  ```

* **`lower(): String`**

  Returns a new string with uppercase ASCII letters converted to lowercase
  (non-ASCII case folding is backend-defined in `v0.1`).
  ```sapphire
  let lower_str = "SAPPHIRE".lower();  // "sapphire"
  ```

* **`upper(): String`**

  Returns a new string with lowercase ASCII letters converted to uppercase
  (non-ASCII case folding is backend-defined in `v0.1`).
  ```sapphire
  let upper_str = "sapphire".upper();  // "SAPPHIRE"
  ```

* **`strip(chars: String? = none): String`**

  Strips leading and trailing ASCII whitespace when `chars` is `none`
  (non-ASCII whitespace is backend-defined in `v0.1`). If `chars` is specified,
  strips any characters listed in `chars` from both ends of the string.
  ```sapphire
  let clean = "  hello  ".strip();  // "hello"
  let trimmed = "///path///".strip("/");  // "path"
  ```

* **`split(sep: String? = none): [String]`**

  Splits the string into an array of substrings using `sep` as the delimiter.
  * If `sep` is `none` (default), splits on runs of ASCII whitespace
    (non-ASCII whitespace is backend-defined in `v0.1`).
  * If `sep` is `""`, splits the string into individual character substrings.
  ```sapphire
  // ["apple", "banana", "cherry"]
  let parts = "apple,banana,cherry".split(",");

  let words = "hello world".split();  // ["hello", "world"]
  ```

* **`contains(sub: String): bool`**

  Returns `true` if `sub` exists as a substring anywhere within the string. An empty `sub` (`""`) always returns `true`.
  ```sapphire
  let has_word = "hello world".contains("world");  // true
  ```

* **`starts_with(prefix: String): bool`**

  Returns `true` if the string begins with `prefix`. An empty `prefix` (`""`) always returns `true`.
  ```sapphire
  let is_cmd = "@init gold = 10".starts_with("@init ");  // true
  ```

* **`ends_with(suffix: String): bool`**

  Returns `true` if the string ends with `suffix`. An empty `suffix` (`""`) always returns `true`.
  ```sapphire
  let is_story = "tavern.story".ends_with(".story");  // true
  ```

* **`find(sub: String, start: int = 0, reverse: bool = false): int?`**

  Searches for `sub` starting at index `start`.
  * When `reverse` is `false` (default), searches forward from left to right.
  * When `reverse` is `true`, searches backward from right to left.
  * Returns the 0-based integer index if found; returns `none` if `sub` is not present.
  ```sapphire
  let text = "hello world";
  if let pos ?= text.find("o") {
    print(f"Found 'o' at index: {pos}");  // 4
  }

  let last_o = text.find("o", reverse = true);  // 7
  let missing = text.find("xyz");  // none
  ```

* **`slice(start: int, end: int? = none): String`**

  Returns a 0-indexed half-open UTF-8 character (codepoint) substring
  `[start, end)`. Negative indices wrap from the end of the string, and
  out-of-range bounds clamp safely.
  ```sapphire
  let text = "hello world";
  let hello = text.slice(0, 5);   // "hello"
  let world = text.slice(-5);     // "world"
  ```

* **`to_int(radix: int = 10): int?`**

  Parses the string as a base-`radix` integer, returning `none` if parsing fails.
  ```sapphire
  let num = "42".to_int();          // 42 (as int?)
  let hex = "ff".to_int(16);        // 255 (as int?)
  let bad = "abc".to_int();         // none
  ```

* **`to_float(): float?`**

  Parses the string as a floating-point number, returning `none` if parsing fails.
  ```sapphire
  let pi = "3.14".to_float();       // 3.14 (as float?)
  ```

* **`to_bool(): bool?`**

  Parses `"true"` or `"false"` (case-insensitive) into a boolean, returning `none` otherwise.
  ```sapphire
  let flag = "True".to_bool();      // true (as bool?)
  ```

#### Operations and capabilities

| Operation | Syntax / example | Description |
| :--- | :--- | :--- |
| **Concatenation** | `"Hello " + name` | Concatenates two `String` expressions into a new `String` (use f-strings or `String.from(...)` for non-strings). |
| **Equality** | `str1 == str2`, `str1 != str2` | Evaluates value equality across string contents. |
| **Nil-coalescing** | `opt_str ?? "default"` | Returns the fallback string when `opt_str` evaluates to `none`. |

#### Code example

```sapphire
enum LogLevel {
  Info = "INFO",
  Error = "ERROR",
}

// Explicit conversion from String enum variant
let prefix: String = LogLevel.Info as String;
let message = "System initialized";
let full_log = "[" + prefix + "] " + message;

print(full_log);

// Using built-in string methods
let raw_input = "  USER_NAME  ";
let clean_name = raw_input.strip().lower();  // "user_name"

if let index ?= clean_name.find("name") {
  print(f"Found 'name' at index: {index}");
}
```

### Array

Arrays in Sapphire represent ordered, sequential, homogeneous collections of elements.

#### Type syntax

Sapphire supports both dynamic (unbounded) arrays and fixed-size (statically bounded) arrays:
* **Dynamic array**: `[T]` where `T` is the element type.
* **Fixed-size array**: `[T; N]` where `T` is the element type and `N` is a positive integer compile-time constant.

#### Built-in methods

Sapphire provides standard methods on `Array` instances (`[T]` and `[T; N]`).

| Method signature | Description |
| :--- | :--- |
| `size(): int` | Returns the total number of elements in the array. |
| `empty(): bool` | Returns `true` if `size() == 0`, otherwise `false`. |
| `contains(element: T): bool` | Returns `true` if `element` exists in the array, otherwise `false`. |
| `get(index: int): T?` | Safely retrieves element at non-negative `index`, returning `none` if `index < 0` or `index >= size()`. |
| `first(): T?` | Returns the first element (`none` if the array is empty; returns `T??` for `[T?]`). |
| `last(): T?` | Returns the last element (`none` if the array is empty; returns `T??` for `[T?]`). |
| `map<U>(fn: (T) -> U, in_place: bool = false): [U]` | Returns an array by applying `fn` to each element (preserves `[U; N]` on fixed-size arrays). Mutates `self` in place when `in_place = true` (requires `U == T`). |
| `filter(fn: (T) -> bool, in_place: bool = false): [T]` | Returns a dynamic array containing elements for which `fn` returns `true`. Mutates `self` in place when `in_place = true` (rejected at compile time on fixed-size `[T; N]`). |
| `reduce<U>(initial: U, fn: (acc: U, item: T) -> U, reverse: bool = false): U` | Accumulates elements using `fn` starting from `initial`. Iterates right-to-left when `reverse = true`. |
| `reverse(in_place: bool = false): [T]` | Returns array with elements in reversed order (preserves `[T; N]` on fixed-size arrays). Mutates `self` in place when `in_place = true`. |
| `slice(start: int, end: int? = none): [T]` | Returns a 0-indexed half-open sub-array `[start, end)` (supports negative indices). |
| `sort(by: ((T, T) -> int)? = none, reverse: bool = false, in_place: bool = false): [T]` | Returns sorted array using optional comparator `by` and optional `reverse` flag (preserves `[T; N]` on fixed-size arrays). Mutates `self` in place when `in_place = true`. |
| `join(sep: String? = ", "): String` | Concatenates array elements into a string joined by `sep` (passing `none` falls back to `", "`). |
| `push(element: T): T` | Appends `element` to a mutable dynamic array (`var [T]`) and returns `element` (returns `void` when `T` is move-only or `SharedRef`). |
| `pop(): T?` | Removes and returns the last element of a mutable dynamic array (`var [T]`), or `none` if empty. |
| `insert(index: int, element: T): T` | Inserts `element` at `index` (supports negative indices) in a mutable dynamic array (`var [T]`) and returns `element` (returns `void` when `T` is move-only or `SharedRef`). |
| `remove(index: int): T?` | Removes and returns element at `index` (supports negative indices) in a mutable dynamic array (`var [T]`), or `none` if out of bounds. |
| `clear(): void` | Clears all elements from a mutable dynamic array (`var [T]`). |
| `swap(i: int, j: int): void` | Swaps elements at indices `i` and `j` in place on a mutable array (`var [T]` or `var [T; N]`). Negative indices count from the back (`-1` is the last element). If either index is out of bounds, the operation is a safe no-op. Returns `void` (`none`). |

##### Detailed method behavior

* **`size(): int`**

  Returns the length of the array in elements.
  ```sapphire
  let nums = [10, 20, 30];
  let len = nums.size();  // 3
  ```

* **`empty(): bool`**

  Returns `true` if the array contains no elements (`size() == 0`).
  ```sapphire
  let is_empty = [].empty();  // true
  ```

* **`contains(element: T): bool`**

  Returns `true` if `element` is found in the array.
  ```sapphire
  let has_two = [1, 2, 3].contains(2);  // true
  ```

* **`get(index: int): T?`**

  Safely accesses the element at 0-based non-negative `index`; returns `none` if `index < 0` or `index >= size()` (returns `T??` for `[T?]`).
  ```sapphire
  let items = [10, 20, 30];
  if let val ?= items.get(1) {
    print(f"Found: {val}");  // 20
  }
  let neg = items.get(-1);      // none (negative indices do not wrap)
  let missing = items.get(99);  // none
  ```

* **`first(): T?`**

  Returns the first element of the array, or `none` if empty (returns `T??` for
  `[T?]`).
  ```sapphire
  let items = [10, 20, 30];
  let head = items.first();  // 10 (as int?)
  ```

* **`last(): T?`**

  Returns the last element of the array, or `none` if empty (returns `T??` for
  `[T?]`).
  ```sapphire
  let items = [10, 20, 30];
  let tail = items.last();  // 30 (as int?)
  ```

* **`map<U>(fn: (T) -> U, in_place: bool = false): [U]`**

  Transforms each element in the array using the function `fn` and returns a new array. When called on a fixed-size array `[T; N]`, produces a fixed-size array `[U; N]`.
  ```sapphire
  let numbers = [1, 2, 3];
  let doubled = numbers.map(x -> x * 2);  // [2, 4, 6]
  ```

* **`filter(fn: (T) -> bool, in_place: bool = false): [T]`**

  Evaluates predicate `fn` on each element and returns a new dynamic array containing only elements that satisfy the condition. Passing `in_place = true` mutates a dynamic array in place and is rejected at compile time on fixed-size arrays `[T; N]`.
  ```sapphire
  let numbers = [1, 2, 3, 4, 5];
  let evens = numbers.filter(x -> x % 2 == 0);  // [2, 4]
  ```

* **`reduce<U>(initial: U, fn: (acc: U, item: T) -> U, reverse: bool = false): U`**

  Reduces the array elements to a single accumulated value starting with `initial`.
  * When `reverse` is `false` (default), iterates forward from left to right (index 0 to `size() - 1`).
  * When `reverse` is `true`, iterates backward from right to left (index `size() - 1` down to 0).

  ```sapphire
  let numbers = [1, 2, 3, 4];
  let sum = numbers.reduce(0, (acc, x) -> acc + x);  // 10

  let words = ["world", "hello"];
  let sentence = words.reduce("", (acc, w) -> acc + " " + w, reverse = true);  // " hello world"
  ```

* **`reverse(in_place: bool = false): [T]`**

  Returns a copy of the array with elements in reversed order (preserving `[T; N]` on fixed-size arrays).
  ```sapphire
  let rev = [1, 2, 3].reverse();  // [3, 2, 1]
  ```

* **`slice(start: int, end: int? = none): [T]`**

  Returns a 0-indexed half-open sub-array `[start, end)`. Negative indices wrap from the end and out-of-range bounds clamp safely.
  ```sapphire
  let items = [10, 20, 30, 40];
  let mid = items.slice(1, 3);    // [20, 30]
  let tail = items.slice(-2);     // [30, 40]
  ```

* **`sort(by: ((T, T) -> int)? = none, reverse: bool = false, in_place: bool = false): [T]`**

  Returns a sorted copy of the array (preserving `[T; N]` on fixed-size arrays).
  ```sapphire
  let sorted = [3, 1, 2].sort();  // [1, 2, 3]
  let desc = [1, 2, 3].sort(reverse = true);  // [3, 2, 1]
  ```

* **`join(sep: String? = ", "): String`**

  Joins array elements into a string with delimiter `sep` (defaults to `", "`;
  passing `none` also uses `", "`).
  ```sapphire
  let text = ["a", "b", "c"].join("-");  // "a-b-c"
  ```

* **`push(element: T): T`**

  Appends `element` to the end of a mutable dynamic array (`var [T]`) and
  returns `element` (returns `void` when `T` is move-only or `SharedRef<...>`
  so ownership is never duplicated).
  ```sapphire
  var items = [10, 20];
  let added = items.push(30);  // items is now [10, 20, 30], added is 30
  ```

* **`pop(): T?`**

  Removes and returns the last element of a mutable dynamic array (`var [T]`), or `none` if empty.
  ```sapphire
  var items = [10, 20];
  let last_val = items.pop();  // 20
  ```

* **`insert(index: int, element: T): T`**

  Inserts `element` at `index` (negative indices wrap from the end) in a
  mutable dynamic array (`var [T]`) and returns `element` (returns `void` when
  `T` is move-only or `SharedRef<...>`).
  ```sapphire
  var items = [10, 30];
  let added = items.insert(1, 20);  // items is now [10, 20, 30], added is 20
  ```

* **`remove(index: int): T?`**

  Removes and returns the element at `index` (negative indices wrap from the end) in a mutable dynamic array (`var [T]`), or `none` if out of bounds.
  ```sapphire
  var items = [10, 20, 30];
  let removed = items.remove(1);  // 20
  ```

* **`clear(): void`**

  Clears all elements from a mutable dynamic array (`var [T]`).
  ```sapphire
  var items = [10, 20];
  items.clear();  // items is now []
  ```

* **`swap(i: int, j: int): void`**

  Swaps the elements at indices `i` and `j` in place.
  * **Mutability**: Requires a mutable array binding (`var [T]` or
    `var [T; N]`). Rejects invocation on immutable `let` arrays and
    deeply immutable `SharedRef`.
  * **Negative indexing**: Negative integers count backwards from the end of the
    array (for example, `-1` references the last element, `-2` the
    second-to-last).
  * **Safe bounds handling**: If either `i` or `j` is out of bounds, the
    operation performs a safe no-op without halting or panicking.
  * **Return value**: Returns `void` (`none`), keeping call sites clean and
    avoiding unused-value warnings.
  * **Move-only support**: Safely swaps move-only RAII types (such as `struct`s
    defining `__del__()` or holding `Ref<T>`) without triggering ownership
    invalidation or duplicate drops.

  ```sapphire
  var items = [10, 20, 30, 40];
  items.swap(0, 2);   // [30, 20, 10, 40]
  items.swap(1, -1);  // Negative index wraps: swaps index 1 and 3 -> [30, 40, 10, 20]
  items.swap(0, 99);  // Out of bounds: safe no-op
  ```

#### Operations and capabilities

| Operation | Syntax / example | Description |
| :--- | :--- | :--- |
| **Literal initialization** | `let numbers = [10, 20, 30];` | Instantiates an array literal. Element types must be strictly homogeneous. |
| **Index access** | `let first = numbers[0];` | Reads element at 0-based non-negative index `i` and returns `T`. Panics/halts if `i < 0` or `i >= size()` at runtime. |
| **Safe optional access** | `let item: int? = numbers.get(i);` | Reads element at 0-based non-negative index `i` safely, returning `none` if `i < 0` or `i >= size()`. |
| **Index mutation** | `numbers[1] = 25;` | Updates the element at 0-based non-negative index `i` on mutable array instances (`var`). |
| **Iteration** | `for item in numbers { ... }` | Iterates sequentially over elements in the array. |

#### Tiered bounds-checking
For fixed-size arrays (`[T; N]`) and array literals, constant integer indices are checked at compile time by the type checker; out-of-bounds constant indices trigger a compile-time error. Dynamic array indexing `array[i]` returns concrete `T` and halts/panics at runtime if out of bounds. For non-panicking access, use `array.get(i)` which returns `T?` and safely evaluates to `none`.

#### Type compatibility and assignability

A fixed-size array `[T; N]` is compatible with and assignable to an unbounded array target `[T]`. However, an unbounded array `[T]` cannot be assigned to a fixed-size target `[T; N]` without explicit size verification.

#### Code example

```sapphire
// Fixed-size array declaration
let scores: [int; 3] = [95, 88, 72];

// Index access & size method
let count = scores.size();
let top_score = scores[0];

// Functional chaining
let total_high_scores = scores
    .filter(s -> s >= 80)
    .reduce(0, (acc, s) -> acc + s);
```

### Map

Maps in Sapphire are strongly typed, key–value associative arrays.

#### Type syntax

```sapphire
[K: V]
```

* `K` – the key type. Key types are strictly restricted to `String`, `int`, and `enum` types.
* `V` – the value type. Values can be any valid Sapphire type, including primitive types, user-defined structs, or nested collections.

#### Key constraints and rules

1. **Key restriction**: Map keys must be `String`, `int`, or an `enum`. Floating-point numbers (`float`), optionals, structs, and collections are disallowed as map keys.
2. **Homogeneity**: All keys within a map instance must share the exact same key type `K`, and all values must share the exact same value type `V`. Mixed key or value types are prohibited.

#### Built-in methods

Sapphire provides standard built-in instance methods on `Map` instances (`[K: V]`).

| Method signature | Description |
| :--- | :--- |
| `size(): int` | Returns the total number of entries in the map. |
| `empty(): bool` | Returns `true` if `size() == 0`, otherwise `false`. |
| `contains(key: K): bool` | Returns `true` if `key` exists in the map, otherwise `false`. |
| `get(key: K): V?` | Safely retrieves value associated with `key`, returning `none` if absent. |
| `keys(): [K]` | Returns a dynamic array `[K]` containing all keys in the map. |
| `values(): [V]` | Returns a dynamic array `[V]` containing all values in the map. |
| `insert(key: K, value: V): V` | Inserts or updates `key` with `value` in a mutable map (`var [K: V]`) and returns `value` (returns `void` when `V` is move-only or `SharedRef`). |
| `get_or_insert(key: K, default: V): V` | Returns the existing value for `key` if present; otherwise inserts `default` in a mutable map (`var [K: V]`) and returns `default` (returns `void` when `V` is move-only or `SharedRef`). |
| `remove(key: K): V?` | Removes entry for `key` in a mutable map (`var [K: V]`) and returns `V?` (`none` if missing). |
| `clear(): void` | Clears all key-value entries from a mutable map (`var [K: V]`). |

##### Detailed method behavior

* **`size(): int`**

  Returns the total number of key-value entries in the map.
  ```sapphire
  let roles = { "admin": 100, "user": 10 };
  let count = roles.size();  // 2
  ```

* **`empty(): bool`**

  Returns `true` if the map contains no entries (`size() == 0`).
  ```sapphire
  let is_empty = {}.empty();  // true
  ```

* **`contains(key: K): bool`**

  Returns `true` if `key` is present in the map.
  ```sapphire
  let has_admin = roles.contains("admin");  // true
  ```

* **`get(key: K): V?`**

  Safely accesses the value for `key`. Returns `none` if the key is not present in the map.
  ```sapphire
  let scores = { "alice": 95, "bob": 88 };
  if let val ?= scores.get("alice") {
    print(f"Alice's score: {val}");  // 95
  }
  let missing = scores.get("charlie");  // none
  ```

* **`keys(): [K]`**

  Returns a dynamic array containing all keys in the map.
  ```sapphire
  let k = roles.keys();  // ["admin", "user"]
  ```

* **`values(): [V]`**

  Returns a dynamic array containing all values in the map.
  ```sapphire
  let v = roles.values();  // [100, 10]
  ```

* **`insert(key: K, value: V): V`**

  Inserts or updates `key` with `value` on a mutable map instance (`var`) and
  returns `value` (returns `void` when `V` is move-only or `SharedRef<...>` so
  ownership is never duplicated).
  ```sapphire
  var scores = { "alice": 90 };
  let new_score = scores.insert("bob", 95);  // scores is now {"alice": 90, "bob": 95}, new_score is 95
  ```

* **`get_or_insert(key: K, default: V): V`**

  Returns the existing value for `key` if present; otherwise inserts `default`
  into the mutable map (`var`) and returns it (returns `void` when `V` is
  move-only or `SharedRef<...>`).
  ```sapphire
  var counts: [String: int] = {};
  let hits = counts.get_or_insert("sword", 1);  // 1 (inserted into counts)
  ```

* **`remove(key: K): V?`**

  Removes `key` from a mutable map instance (`var`) and returns its associated value as `V?`, or `none` if the key was missing.
  ```sapphire
  var scores = { "alice": 90, "bob": 95 };
  let removed = scores.remove("bob");  // 95 (as int?)
  ```

* **`clear(): void`**

  Clears all key-value entries from a mutable map instance (`var`).
  ```sapphire
  var scores = { "alice": 90 };
  scores.clear();  // scores is now {}
  ```

#### Operations and capabilities

| Operation | Syntax / example | Description |
| :--- | :--- | :--- |
| **Map literal** | `let map = { "a": 1, "b": 2 };` | Instantiates a map with key-value pairs separated by colons. Supports trailing commas. |
| **Key access** | `let val = map["a"];` | Accesses the value associated with the specified key using square-bracket indexing (returns concrete `V`, panics if absent). |
| **Safe optional access** | `let val: int? = map.get("a");` | Reads value for key safely, returning `none` if key is absent. |
| **Key insertion / update**| `map["c"] = 3;` | Inserts or updates the key-value pair on mutable map instances (`var`). |
| **Iteration** | `for key, val in map { ... }` | Iterates over key-value entries in the map using dual loop variables. |

#### Code example

```sapphire
enum Status {
  Active,
  Inactive,
}

// String-keyed map
let user_roles = {
  "admin": "Superuser",
  "editor": "Content Editor",
  "guest": "Visitor",  // Trailing commas supported & encouraged
};

// Enum-keyed map
let status_codes = {
  Status.Active: 200,
  Status.Inactive: 404,
};

let admin_role: String = user_roles["admin"];
let active_code: int = status_codes[Status.Active];

// Built-in map methods
let all_roles = user_roles.keys();
let has_guest = user_roles.contains("guest");

var mut_scores = { "alice": 100 };
mut_scores.insert("bob", 90);
mut_scores.remove("alice");

// Iterating over key-value pairs
for role, title in user_roles {
  print(role + ": " + title);
}
```

### Arena

`Arena` is Sapphire's built-in memory-management structure. It provides
scope-bound allocation and deterministic RAII (Resource Acquisition Is
Initialization) bulk deallocation for prototype objects (`proto`).

#### Type syntax and constructor

```sapphire
var my_arena = Arena();
```

* **Constructor**: `Arena()` instantiates an explicit, move-only arena object
  bound to the current lexical scope.
* **Mutable `var` requirement**: Because allocating into an arena mutates its
  internal bump pointer, bindings, parameters, and struct fields targeted with
  `in <arena>` must be declared with `var` (`var my_arena = Arena();`,
  `var a: Arena`).

#### Operations and capabilities

| Mechanism / syntax | Description |
| :--- | :--- |
| **Targeted allocation (`in`)** | `let e = Enemy { hp = 100 } in my_arena;`<br>`let c = clone base_goblin in my_arena;`<br>Directs `proto` allocation into an explicit mutable `Arena` instance. Only `proto` literals and `clone` expressions accept `in <arena>` (standard `struct`s live on the stack or in `Ref<T>`/`SharedRef<T>`). |
| **Scope-bound bulk teardown** | Explicit arenas have lexical lifecycles. When an `Arena` variable exits its enclosing block (or is replaced), the runtime bulk-frees all arena memory in `O(1)`. (`proto` types cannot define `__del__()` destructors or hold move-only RAII fields.) |
| **Clone arena propagation** | When cloning a prototype object (`clone base`), the cloned instance automatically inherits the arena of the original prototype unless explicitly overridden with `in` (where `base`'s arena must outlive the target arena). |

#### Static-escape rules

To prevent dangling pointers and reference corruption following arena teardown,
the Sapphire compiler statically enforces scope-bound and LIFO escape rules:

1. **Scope & LIFO outlives**: A reference to an object allocated in an arena
   (or a struct/collection storing one) can only be assigned into a variable,
   field, or collection whose owning `Arena` outlives the target—declared in an
   ancestor scope or earlier in the same lexical scope.
2. **Reassignment & move invalidation**: Reassigning (`a = Arena();`) or moving
   (`move a`) a local `var` arena invalidates all local variables backed by the
   prior arena generation. Struct `Arena` fields cannot be reassigned after
   `__init__` and must precede dependent `proto` fields.
3. **Function-return & sink escape**: A function cannot return a reference or
   container backed by a local arena, nor store inner-arena objects into an
   outer-scope `var` sink parameter.
4. **Prohibited stack & heap escapes**: `proto` instances cannot be allocated
   directly on the stack without an arena, and arena-backed values cannot be
   wrapped inside `Ref(...)` or `SharedRef(...)`.

#### Code example

```sapphire
struct Point {
  var x: float;
  var y: float;
}

proto Enemy {
  var hp: int;
  var pos: Point;
}

func demo_arena() {
  // Create an explicit mutable arena
  var level_arena = Arena();

  // Standard structs are allocated on the stack
  let spawn_pos = Point { x = 10.0, y = 20.0 };

  // Allocate a proto object inside level_arena
  let boss = Enemy {
    hp = 500,
    pos = copy spawn_pos,
  } in level_arena;

  // Clone inherits level_arena automatically
  let minion = clone boss {
    self.hp = 100;
  };

  {
    // Local temporary arena
    var temp_arena = Arena();
    let scout = Enemy {
      hp = 40,
      pos = Point { x = 0.0, y = 0.0 },
    } in temp_arena;

    // Leaving this block automatically tears down temp_arena and frees scout
  }

  // Leaving demo_arena tears down level_arena, deallocating boss and minion
}
```

### Ref

`Ref<T>` represents unique heap ownership of an underlying value or structure.
It provides zero-overhead, move-only smart pointer semantics analogous to
`Box<T>` in Rust or `std::unique_ptr<T>` in C++.

#### Key properties and semantics

* **Move-only**: `Ref<T>` cannot be copied implicitly. Assignment to another
  variable or passing by ownership requires an explicit `move` operation
  (`let b = move a;`). Bare identifier assignment raises a compile-time
  `SemanticError`.
* **Compile-time use-after-move enforcement**: Moving a `Ref<T>` variable
  transfers ownership and invalidates the source identifier in the enclosing
  scope.
* **Binding mutability**: Mutating fields or invoking `var func` methods
  through `Ref<T>` requires the handle to be declared with `var` (`var r =
  Ref(val)`); `let r = Ref(val)` exposes constant read-only access.
* **Auto-dereferencing**: Member accesses (`ref.field`) and method calls
  (`ref.method()`) automatically forward to the inner value without manual
  dereferencing operators.
* **Transparent borrowing**: Passing `Ref<T>` into a function expecting the
  underlying type `T` (or `var T`) automatically borrows by reference without
  moving the variable.
* **Heap self-containment**: Unlike allocations within an `Arena`, `Ref<T>` can
  be returned freely from functions and stored across dynamic scopes;
  accordingly, `Ref(...)` rejects values holding lexical `Arena` dependencies.

#### Syntax and usage

```sapphire
struct Node {
  var value: int;
  var next: Ref<Node>?;
}

// 1. Direct heap allocation
var head = Ref(Node { value = 10 });

// 2. Explicit move to transfer ownership
let moved_head = move head;

// 3. Auto-dereferencing
print(f"Value: {moved_head.value}");
```

### SharedRef and WeakRef

`SharedRef<T>` and `WeakRef<T>` provide reference-counted, deeply read-only
heap allocation and non-owning observation for shared DAGs, parent/observer
links, and caches within an isolate.

#### Key properties and semantics

* **Co-allocated control block**: `SharedRef(expr)` allocates a thread-local
  reference-count control block (tracking strong and weak counts) and the
  payload contiguously in a single heap allocation.
* **Deeply immutable**: `SharedRef<T>` grants strictly read-only access across
  all dereference chains. Mutating fields, nested fields, or collections,
  calling `var func` methods, or passing `SharedRef<T>` to `var` parameters is
  rejected at compile time. Mutable cyclic graphs use `proto` instances inside
  a lexical `Arena`.
* **Promotion from `Ref<T>`**: `SharedRef(move unique_ref)` freezes an existing
  unique heap allocation into a shared read-only handle without copying.
* **Explicit duplication (`.share()`)**: Calling `.share()` increments the
  strong reference count and returns an additional shared handle. Assigning a
  `SharedRef<T>` identifier without `.share()` or `move` is rejected at compile
  time.
* **Cycle breaking (`WeakRef<T>`)**: Calling `.downgrade()` on a `SharedRef<T>`
  returns a non-owning `WeakRef<T>`. Weak references do not keep the object
  alive. Calling `.upgrade()` on a `WeakRef<T>` returns an optional
  `SharedRef<T>?`, safely evaluating to `none` if all strong references have
  been destroyed.

#### Available methods

| Method | Receiver | Return type | Description |
| :--- | :--- | :--- | :--- |
| `share()` | `SharedRef<T>` | `SharedRef<T>` | Increments the strong refcount and returns a new shared handle. |
| `downgrade()` | `SharedRef<T>` | `WeakRef<T>` | Creates a non-owning weak observer handle. |
| `upgrade()` | `WeakRef<T>` | `SharedRef<T>?` | Safely unwraps to a strong handle, or `none` if expired. |

#### Syntax and usage

```sapphire
struct GraphNode {
  var id: int;
  var neighbors: [SharedRef<GraphNode>] = [];
  var parent: WeakRef<GraphNode>?;
}

// Instantiate shared root
let root = SharedRef(GraphNode { id = 1 });

// Share ownership across handles
let root_clone = root.share();

// Non-owning weak reference to break cycles
let weak_parent = root.downgrade();
if let active_parent ?= weak_parent.upgrade() {
  print(f"Parent ID: {active_parent.id}");
}
```

### Coroutine

The `Coroutine<T>` type represents a first-class, frame-steppable coroutine or
generator sequence.

#### Key properties and semantics
* **Type parameters**: `Coroutine<T>` yields values of type `T`. For execution
  sequencing where no values are produced, use `Coroutine<void>` (or
  `Coroutine`).
* **Move-only & borrow-escape safety**: `Coroutine<T>` handles are move-only
  (`var next = move co;`). Coroutines borrowing local stack arguments or
  receivers can be stepped within those bindings' scope, but cannot return or
  escape to outer/earlier LIFO scopes.
* **Suspension RAII safety**: Move-only RAII bindings (`struct`s with
  `__del__()`, `Arena`, `Ref<T>`) cannot remain live across a `yield` statement
  (scoped `{ ... }` RAII blocks that complete between yields are permitted).
* **Yield statements**:
  * In `Coroutine<void>`, use bare `yield;` to pause execution until the next
    tick.
  * In `Coroutine<T>`, use `yield <expr>;` to yield a value of type `T`.
* **Completion**: When a coroutine hits `return;` or reaches the end of its
  function body, it transitions to `is_done() == true`. Returning a value (e.g.
  `return 5;`) from a coroutine is prohibited at compile time.
* **Transpilation**:
  * **Lua 5.1 / Love2D target**: Transpiles to native Lua asymmetric coroutines
    (`coroutine.create`, `coroutine.resume`, `coroutine.yield`) with zero
    allocation overhead.
  * **Python target**: Transpiles to generator functions wrapped in a runtime
    `_SapphireCoroutine` class.

#### Built-in methods

Both `step()` and `reset()` require a mutable `var` coroutine binding;
`is_done()` is read-only.

| Method | Signature | Description |
| :--- | :--- | :--- |
| **`step`** | `var func step(): T?` (`void` for `Coroutine<void>`) | Resumes execution to the next `yield` point, returning the yielded value (or `none` once completed; returns `void` for `Coroutine<void>`). |
| **`is_done`** | `func is_done(): bool` | Returns `true` if the coroutine has completed execution. |
| **`reset`** | `var func reset(): void` | Resets the coroutine back to its initial entry state. |

#### Usage examples

```sapphire
struct Guard {
  let name: String;
}

impl Guard {
  func play_anim(anim: String) {
    print(f"{self.name}: {anim}");
  }

  func turn_around() {
    print(f"{self.name}: turn");
  }
}

// 1. Timed execution flow (Coroutine<void>)
func patrol_path(entity: Guard): Coroutine<void> {
  entity.play_anim("walk");
  yield;  // Pauses until next frame tick

  entity.turn_around();
  yield;
}

// 2. Value generation (Coroutine<int>)
func fibonacci(count: int): Coroutine<int> {
  var a = 0;
  var b = 1;
  for i in range(count) {
    yield a;
    let next = a + b;
    a = b;
    b = next;
  }
}

func main() {
  var fib = fibonacci(5);
  while !fib.is_done() {
    if let val ?= fib.step() {
      print(f"Fib: {val}");
    }
  }
}
```

## Standard library

For the complete reference across all six standard-library modules (`std.fs`,
`std.math`, `std.os`, `std.testing`, `std.time`, and `std.utf8`) and Love2D
bindings, see [Standard library reference](stdlib.md).

### Standard math module (`std.math`)

The `std.math` standard-library module provides generic mathematical functions
operating on numeric types (`int` and `float`). Import it with
`import std.math;`.

#### Available functions

| Function signature | Description |
| :--- | :--- |
| `abs<T>(x: T): T` | Returns the absolute value of `x`. Panics on `INT64_MIN` on native 64-bit signed `i64` backends. |
| `sqrt<T>(x: T): float?` | Returns the square root of `x`. Returns `none` if `x < 0`. |
| `min<T>(a: T, b: T): T` | Returns the minimum of `a` and `b`. |
| `max<T>(a: T, b: T): T` | Returns the maximum of `a` and `b`. |
| `safe_div<T>(a: T, b: T): T?` | Returns `a / b`. Returns `none` if `b == 0`. |
| `log<T>(x: T, base: float? = none): float?` | Returns the logarithm of `x` (defaults to natural log `e` if `base` is omitted). Returns `none` if `x <= 0` or `base <= 0` or `base == 1`. |
| `pow<T>(base: T, exp: T): float` | Raises `base` to the power of `exp`. |
| `ceil<T>(x: T): int` | Returns the smallest integer greater than or equal to `x`. Panics on `NaN`, `±Inf`, or floats outside signed 64-bit integer range `[-2^63, 2^63 - 1]`. |
| `floor<T>(x: T): int` | Returns the largest integer less than or equal to `x`. Panics on `NaN`, `±Inf`, or floats outside signed 64-bit integer range `[-2^63, 2^63 - 1]`. |

#### Usage example

```sapphire
import std.math;

func demo_math() {
  // Absolute value & min/max
  let abs_val  = math.abs(-42);         // 42
  let smallest = math.min(10, 20);      // 10
  let largest  = math.max(3.14, 2.71);  // 3.14

  // Square root
  if let root ?= math.sqrt(16.0) {
    print(f"Square root: {root}");  // 4.0
  }

  // Exponentiation
  let p = math.pow(2.0, 3.0);  // 8.0

  // Safe division (returns `T?`)
  if let res ?= math.safe_div(10, 2) {
    print(f"10 / 2 = {res}");  // 5
  }

  let div_by_zero = math.safe_div(10, 0);  // none

  // Logarithm
  if let l10 ?= math.log(100, base = 10.0) {
    print(f"log10(100) = {l10}");  // 2.0
  }

  // Ceiling and floor
  let c = math.ceil(3.14);   // 4
  let f = math.floor(3.89);  // 3
}
```

## Summary of built-in features

| Built-in | Category | Key syntax / signature | Primary use case |
| :--- | :--- | :--- | :--- |
| **`print`** | Function | `print(value: String): void` | Standard output logging |
| **`assert`** | Function | `assert(cond: bool, msg: String = "assertion failed"): void` | Runtime invariant assertion |
| **`range`** | Function | `range(...)` | Numeric iteration |
| **`String`** | Reference type | `String` | Immutable UTF-8 text representation |
| **`Array`** | Collection type | `[T]`, `[T; N]` | Sequential element collections with 0-based indexing |
| **`Map`** | Collection type | `[K: V]` | Key–value associative lookup (`K`: String, int, or enum) |
| **`Range`** | Iteration type | `Range` (constructed via `range(...)`) | Type returned by `range()` for numeric iteration |
| **`Arena`** | Memory manager | `Arena()`, `Proto { ... } in arena`, `clone ... in arena` | Scope-bound RAII memory allocation & safety control for `proto` types |
| **`Ref`** | Smart pointer | `Ref(T)`, `Ref<T>` | Unique move-only heap ownership |
| **`SharedRef`** | Smart pointer | `SharedRef(T)`, `SharedRef<T>` | Reference-counted shared heap ownership |
| **`WeakRef`** | Smart pointer | `WeakRef<T>` | Non-owning weak reference for cycle-breaking |
| **`Coroutine`** | Flow-control type | `Coroutine<T>`, `Coroutine` | Frame-steppable coroutines & generator streams |
