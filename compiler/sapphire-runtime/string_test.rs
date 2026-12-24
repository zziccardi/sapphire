use std::cell::Cell;
use std::ptr;

use super::{
    format_sapphire_float, json_escape_bytes, sp_string_as_str, sp_string_cmp, sp_string_concat,
    sp_string_contains, sp_string_empty, sp_string_ends_with, sp_string_eq, sp_string_find,
    sp_string_from_bool, sp_string_from_bytes, sp_string_from_float, sp_string_from_int,
    sp_string_lower, sp_string_new_from_str, sp_string_release, sp_string_retain, sp_string_size,
    sp_string_slice, sp_string_starts_with, sp_string_strip, sp_string_to_bool, sp_string_to_float,
    sp_string_to_int, sp_string_upper, SpStringHeader,
};

#[repr(C)]
struct StaticString5 {
    header: SpStringHeader,
    bytes: [u8; 6],
}

#[test]
fn immortal_static_and_heap_rc_lifecycle() {
    let immortal_literal = StaticString5 {
        header: SpStringHeader {
            refcount: Cell::new(0),
            len: 5,
        },
        bytes: *b"hello\0",
    };
    let static_ptr = ptr::addr_of!(immortal_literal)
        .cast::<SpStringHeader>()
        .cast_mut();
    unsafe {
        assert_eq!(sp_string_as_str(static_ptr), "hello");
        assert_eq!(sp_string_retain(static_ptr), static_ptr);
        assert_eq!((*static_ptr).refcount.get(), 0);
        sp_string_release(static_ptr);
        assert_eq!((*static_ptr).refcount.get(), 0);

        let heap = sp_string_from_bytes(b"world".as_ptr(), 5);
        assert_eq!((*heap).refcount.get(), 1);
        assert_eq!(sp_string_retain(heap), heap);
        assert_eq!((*heap).refcount.get(), 2);
        sp_string_release(heap);
        assert_eq!((*heap).refcount.get(), 1);
        sp_string_release(heap);
        sp_string_release(ptr::null_mut());
    }
}

#[test]
fn concat_equality_comparison_and_case_strip_methods() {
    let left = sp_string_new_from_str("Hello");
    let right = sp_string_new_from_str(", World!");
    let empty = sp_string_new_from_str("");
    unsafe {
        let joined = sp_string_concat(left, right);
        assert_eq!(sp_string_as_str(joined), "Hello, World!");
        assert_eq!(sp_string_size(joined), 13);
        assert!(!sp_string_empty(joined));
        assert!(sp_string_empty(empty));
        assert!(sp_string_contains(joined, right));
        assert!(sp_string_starts_with(joined, left));
        assert!(sp_string_ends_with(joined, right));
        assert!(!sp_string_eq(left, right));
        assert_eq!(sp_string_cmp(left, left), 0);
        assert!(sp_string_cmp(left, right) > 0);

        let upper = sp_string_upper(left);
        let lower = sp_string_lower(upper);
        assert_eq!(sp_string_as_str(upper), "HELLO");
        assert_eq!(sp_string_as_str(lower), "hello");

        let padded = sp_string_new_from_str(" \t hi \r\n ");
        let stripped = sp_string_strip(padded, false, ptr::null());
        assert_eq!(sp_string_as_str(stripped), "hi");
        let custom_chars = sp_string_new_from_str("x!");
        let noisy = sp_string_new_from_str("xxhi!!");
        let custom_stripped = sp_string_strip(noisy, true, custom_chars);
        assert_eq!(sp_string_as_str(custom_stripped), "hi");

        for handle in [
            left,
            right,
            empty,
            joined,
            upper,
            lower,
            padded,
            stripped,
            custom_chars,
            noisy,
            custom_stripped,
        ] {
            sp_string_release(handle);
        }
    }
}

#[test]
fn utf8_slice_and_find_match_sapphire_codepoint_indexing() {
    let text = sp_string_new_from_str("héllo.a[b]héllo");
    let needle = sp_string_new_from_str("hé");
    let empty = sp_string_new_from_str("");
    let missing = sp_string_new_from_str("zzz");
    unsafe {
        assert_eq!(sp_string_size(text), 15);
        let sliced = sp_string_slice(text, 0, true, 5);
        assert_eq!(sp_string_as_str(sliced), "héllo");
        let tail = sp_string_slice(text, -5, false, 0);
        assert_eq!(sp_string_as_str(tail), "héllo");

        let mut found = 0_u8;
        assert_eq!(sp_string_find(text, needle, 0, false, &raw mut found), 0);
        assert_eq!(found, 1);
        assert_eq!(sp_string_find(text, needle, 1, false, &raw mut found), 10);
        assert_eq!(found, 1);
        assert_eq!(sp_string_find(text, needle, 0, true, &raw mut found), 10);
        assert_eq!(found, 1);
        assert_eq!(sp_string_find(text, empty, 0, true, &raw mut found), 15);
        assert_eq!(found, 1);
        assert_eq!(sp_string_find(text, missing, 0, false, &raw mut found), 0);
        assert_eq!(found, 0);

        for handle in [text, needle, empty, missing, sliced, tail] {
            sp_string_release(handle);
        }
    }
}

#[test]
fn parsing_int_float_and_bool_edge_cases() {
    let hex = sp_string_new_from_str(" 0x1f ");
    let bad_under = sp_string_new_from_str("1_000");
    let neg_inf = sp_string_new_from_str("-Infinity");
    let nan_str = sp_string_new_from_str("NaN");
    let bool_str = sp_string_new_from_str(" True ");
    let bad_bool = sp_string_new_from_str("yes");
    unsafe {
        let mut ok = 0_u8;
        assert_eq!(sp_string_to_int(hex, 16, &raw mut ok), 31);
        assert_eq!(ok, 1);
        assert_eq!(sp_string_to_int(bad_under, 10, &raw mut ok), 0);
        assert_eq!(ok, 0);

        let parsed_inf = sp_string_to_float(neg_inf, &raw mut ok);
        assert_eq!(ok, 1);
        assert!(parsed_inf.is_infinite() && parsed_inf.is_sign_negative());
        let parsed_nan = sp_string_to_float(nan_str, &raw mut ok);
        assert_eq!(ok, 1);
        assert!(parsed_nan.is_nan());
        let _ = sp_string_to_float(bad_under, &raw mut ok);
        assert_eq!(ok, 0);

        assert_eq!(sp_string_to_bool(bool_str, &raw mut ok), 1);
        assert_eq!(ok, 1);
        assert_eq!(sp_string_to_bool(bad_bool, &raw mut ok), 0);
        assert_eq!(ok, 0);

        for handle in [hex, bad_under, neg_inf, nan_str, bool_str, bad_bool] {
            sp_string_release(handle);
        }
    }
}

#[test]
fn formatting_and_json_escaping_match_python_and_lua() {
    unsafe {
        let from_int = sp_string_from_int(-42);
        let from_float = sp_string_from_float(2.0);
        let from_bool = sp_string_from_bool(true);
        assert_eq!(sp_string_as_str(from_int), "-42");
        assert_eq!(sp_string_as_str(from_float), "2.0");
        assert_eq!(sp_string_as_str(from_bool), "true");
        assert_eq!(format_sapphire_float(f64::INFINITY), "inf");
        assert_eq!(format_sapphire_float(f64::NAN), "nan");
        assert_eq!(json_escape_bytes("a\"b\n\t\\"), b"a\\\"b\\n\\t\\\\\0");

        for handle in [from_int, from_float, from_bool] {
            sp_string_release(handle);
        }
    }
}
