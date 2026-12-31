use std::os::raw::c_char;
use std::ptr;

use super::{
    checked_inc_rc, decode_panic_bytes, decode_panic_cstr, format_panic_message, require,
    require_mut, require_ref, write_panic_message,
};

#[test]
fn formats_canonical_sapphire_panic_prefix() {
    assert_eq!(
        format_panic_message("index out of bounds"),
        "Sapphire panic: index out of bounds\n"
    );
    assert_eq!(format_panic_message(""), "Sapphire panic: \n");
}

#[test]
fn writes_and_decodes_panic_messages_from_bytes_and_cstrs() {
    let mut buf = Vec::new();
    write_panic_message(&mut buf, "division by zero");
    assert_eq!(buf, b"Sapphire panic: division by zero\n");

    let valid = b"bad index";
    let lossy = [b'a', 0xFF, b'b'];
    let lossy_cstr: [u8; 4] = [b'x', 0xFE, b'y', 0];
    // SAFETY: slices and C strings are valid for their stated lengths / NUL-termination.
    unsafe {
        assert_eq!(decode_panic_bytes(ptr::null(), 5), "runtime error");
        assert_eq!(decode_panic_bytes(valid.as_ptr(), 0), "runtime error");
        assert_eq!(
            decode_panic_bytes(valid.as_ptr(), valid.len() as u64),
            "bad index"
        );
        assert_eq!(
            decode_panic_bytes(lossy.as_ptr(), lossy.len() as u64),
            "a\u{FFFD}b"
        );

        assert_eq!(decode_panic_cstr(ptr::null()), "runtime error");
        assert_eq!(decode_panic_cstr(c"cstr boom".as_ptr()), "cstr boom");
        assert_eq!(
            decode_panic_cstr(lossy_cstr.as_ptr().cast::<c_char>()),
            "x\u{FFFD}y"
        );
    }
}

#[test]
fn validation_helpers_accept_valid_inputs() {
    require(true, "should not panic");
    assert_eq!(checked_inc_rc(41, "overflow"), 42);
    let mut val: i64 = 7;
    // SAFETY: `val` is a valid aligned local.
    unsafe {
        assert_eq!(*require_ref(&raw const val, "null"), 7);
        *require_mut(&raw mut val, "null") = 9;
    }
    assert_eq!(val, 9);
}

#[test]
#[should_panic(expected = "bad invariant")]
fn require_panics_when_false() {
    require(false, "bad invariant");
}

#[test]
#[should_panic(expected = "null const ptr")]
fn require_ref_panics_on_null() {
    // SAFETY: verifying null-pointer panic path.
    unsafe {
        let _ = require_ref::<i64>(ptr::null(), "null const ptr");
    }
}

#[test]
#[should_panic(expected = "null mut ptr")]
fn require_mut_panics_on_null() {
    // SAFETY: verifying null-pointer panic path.
    unsafe {
        let _ = require_mut::<i64>(ptr::null_mut(), "null mut ptr");
    }
}

#[test]
#[should_panic(expected = "rc overflow")]
fn checked_inc_rc_panics_on_u64_max() {
    let _ = checked_inc_rc(u64::MAX, "rc overflow");
}
