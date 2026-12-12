/*
 * E2E Test: strings_test.sp
 * Tests string interpolation and common string instance methods.
 */

@test
func test_interpolation(): String {
  let name = "World";
  return f"Hello, {name}!";
}

@test
func test_size(): int {
  let s = "hello";
  return s.size();
}

@test
func test_empty_false(): int {
  let s = "hi";
  if s.empty() {
    return 1;
  }
  return 0;
}

@test
func test_empty_true(): int {
  let s = "";
  if s.empty() {
    return 1;
  }
  return 0;
}

@test
func test_contains(): int {
  let s = "hello world";
  if s.contains("world") {
    return 1;
  }
  return 0;
}

@test
func test_upper(): String {
  return "hello".upper();
}

@test
func test_lower(): String {
  return "HELLO".lower();
}

@test
func test_nested_quotes(): String {
  let scores = {"alice": 100};
  return f"Alice: {scores.contains("alice")}";
}

@test
func test_to_int_valid(): int {
  let pos = "42".to_int() ?? -1;
  let neg = "-7".to_int() ?? 0;
  return pos + neg;
}

@test
func test_to_int_invalid(): int {
  let bad = "abc".to_int() ?? -1;
  let empty = "".to_int() ?? -1;
  return bad + empty;
}

@test
func test_split_basic_and_newline(): String {
  let words = "alpha beta gamma".split(" ");
  let lines = "first\nsecond".split("\n");
  return f"{words.size()}:{lines[1]}";
}

@test
func test_slice_positive_and_negative(): String {
  let mid = "abcdef".slice(1, 4);
  let tail = "abcdef".slice(-2);
  return f"{mid}:{tail}";
}


struct TextBuf {
  var text: String;
}

@test
func test_string_compound_concat_assign(): String {
  var s = "a";
  let part = "b";
  s += "-" + part;
  var buf = TextBuf { text = s };
  buf.text += ":" + "c";
  var arr = [buf.text];
  arr[0] += "!";
  return arr[0];
}

@test
func test_fstring_collections(): String {
  let nums = [1, 2, 3];
  let empty_arr: [int] = [];
  let nested = [[1, 2], []];
  let scores: [String: int] = {"a": 7};
  return f"{nums}|{empty_arr}|{nested}|{scores}";
}

@test
func test_starts_with_and_ends_with(): String {
  let a = "hello.story".starts_with("hello");
  let b = "hello.story".ends_with(".story");
  let c = "hi".starts_with("longer");
  let d = "hi".ends_with("longer");
  let e = "".starts_with("") && "".ends_with("");
  let f = "%d[a.b]".starts_with("%d[") && "%d[a.b]".ends_with(".b]");
  let g = "Café—日本語".starts_with("Café") && "Café—日本語".ends_with("日本語");
  return f"{a},{b},{c},{d},{e},{f},{g}";
}

