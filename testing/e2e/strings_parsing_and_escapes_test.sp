/*
 * E2E Parity Matrix: strings_parsing_and_escapes_test.sp
 * Verifies Python and Lua 5.1 parity for:
 *  - String.find (forward, start, negative start, reverse=true, "", UTF-8, regex chars)
 *  - String.to_float (incl. inf, -Infinity, NaN, underscore rejection), to_bool, to_int(radix=16)
 *  - Default whitespace String.strip(), String.split(), and String.split("")
 *  - Escape sequences (\uXXXX, \xNN, \010, \r, \t, \", \\, \'), f-string {{}}, f"{none}", f"{Ref}"
 *  - Enum.from(int) and Enum.from(String) (value match + variant-name fallback)
 */

enum Level {
  Low = 10,
  High = 20,
}

enum Tag {
  Alpha = "alpha_v",
  Beta,
}

@test
func test_string_find_utf8_and_patterns(): int {
  let text = "héllo.a[b]héllo";
  let f1 = text.find("hé") ?? -1;
  let f2 = text.find("hé", 1) ?? -1;
  let f3 = text.find("hé", reverse = true) ?? -1;
  let f4 = text.find(".a[b]") ?? -1;
  let f5 = text.find("ll", -5) ?? -1;
  let f6 = text.find("missing") ?? -9;
  let f7 = "abc".find("") ?? -1;
  let f8 = "abc".find("", reverse = true) ?? -1;
  if f1 == 0 && f2 == 10 && f3 == 10 && f4 == 5 && f5 == 12
    && f6 == -9 && f7 == 0 && f8 == 3 {
    return 1;
  }
  return 0;
}

@test
func test_string_parsing_float_bool_and_radix(): int {
  let flt = "  -3.25 ".to_float() ?? 0.0;
  let pos_inf = "inf".to_float() ?? 0.0;
  let neg_inf = "-Infinity".to_float() ?? 0.0;
  let bad_under = "1_000".to_float() ?? -9.0;
  let nan_opt = "NaN".to_float();
  var nan_ok = false;
  if let nan_v ?= nan_opt {
    nan_ok = nan_v != nan_v;
  }

  let b_true = " True ".to_bool() ?? false;
  let b_false = "false".to_bool() ?? true;
  let b_none = "yes".to_bool();
  let hex_v = "0x1f".to_int(radix = 16) ?? -1;
  let hex_neg = "-ff".to_int(radix = 16) ?? 0;
  let bad_hex = "1_0".to_int(radix = 16) ?? -7;

  if flt == -3.25 && pos_inf > 1000000.0 && neg_inf < -1000000.0
    && bad_under == -9.0 && nan_ok && b_true && !b_false
    && b_none == none && hex_v == 31 && hex_neg == -255 && bad_hex == -7 {
    return 1;
  }
  return 0;
}

@test
func test_string_default_strip_split_and_escapes(): String {
  let stripped = " \t\n hi there \r\n ".strip();
  let words = "  one\t\ttwo\nthree  ".split();
  let chars = "a💡b".split("");
  let esc_hex = "\x41\u00e9";
  let esc_nul = "\010";
  let esc_quote = "\"\\\'";
  let f_braces = f"{{ok}}";
  let opt_none: int? = none;
  let ref_val = Ref(7);
  let flags = [true, false];
  let interp = f"{opt_none}|{ref_val}|{flags}";
  return f"{stripped}|{words.size()}|{chars.size()}|{esc_hex}|{esc_nul.size()}|{esc_quote.size()}|{f_braces}|{interp}";
}

@test
func test_enum_from_int_and_string(): int {
  let l_val = Level.from(20);
  let l_name = Level.from("Low");
  let l_bad = Level.from(99);
  let t_val = Tag.from("alpha_v");
  let t_name = Tag.from("Alpha");
  let t_auto = Tag.from("Beta");
  let t_bad = Tag.from("Gamma");

  let ok = l_val == Level.High && l_name == Level.Low && l_bad == none
    && t_val == Tag.Alpha && t_name == Tag.Alpha && t_auto == Tag.Beta
    && t_bad == none;
  if ok {
    return 1;
  }
  return 0;
}
