//! Native `std.utf8` runtime entry points matching Python and Lua 5.1 parity.

use crate::string::{sp_string_as_str, sp_string_slice, SpStringHeader};
use crate::type_desc::usize_to_i64;

const fn is_utf8_continuation(byte: u8) -> bool {
    byte >= 0x80 && byte <= 0xBF
}

/// Writes the UTF-8 codepoint length of `text` into `*out_len` and returns `true`.
///
/// # Safety
/// `text` must be a valid `*const SpStringHeader` and `out_len` must be writable.
#[no_mangle]
pub unsafe extern "C" fn sp_utf8_size(text: *const SpStringHeader, out_len: *mut i64) -> bool {
    // SAFETY: Caller guarantees `text` is a valid `SpStringHeader` and `out_len` is writable.
    let s = unsafe { sp_string_as_str(text) };
    // SAFETY: `out_len` is a valid aligned writable pointer.
    unsafe {
        *out_len = usize_to_i64(s.chars().count());
    }
    true
}

/// Computes the 1-based byte offset of the `n`-th UTF-8 character from byte `i`.
///
/// Mirrors `sapphire/lib/std/utf8.py::offset` and Lua 5.3's `utf8.offset`.
///
/// # Safety
/// `text` must be a valid `*const SpStringHeader` and `out_pos` must be writable.
#[no_mangle]
pub unsafe extern "C" fn sp_utf8_offset(
    text: *const SpStringHeader,
    n: i64,
    has_i: bool,
    i_val: i64,
    out_pos: *mut i64,
) -> bool {
    // SAFETY: Caller guarantees `text` is a valid `SpStringHeader`.
    let raw = unsafe { sp_string_as_str(text) }.as_bytes();
    let slen = usize_to_i64(raw.len());
    let mut pos = if !has_i {
        if n >= 0 {
            1
        } else {
            slen + 1
        }
    } else if i_val < 0 {
        slen + 1 + i_val
    } else {
        i_val
    };
    if pos < 1 || pos > slen + 1 {
        return false;
    }
    let byte_at =
        |one_based: i64| -> u8 { usize::try_from(one_based - 1).map_or(0, |idx| raw[idx]) };
    if n == 0 {
        while pos > 1 && pos <= slen && is_utf8_continuation(byte_at(pos)) {
            pos -= 1;
        }
        // SAFETY: Caller guarantees `out_pos` is valid for writes.
        unsafe {
            *out_pos = pos;
        }
        return true;
    }
    if pos <= slen && is_utf8_continuation(byte_at(pos)) {
        return false;
    }
    if n > 0 {
        let mut rem = n - 1;
        while rem > 0 {
            if pos > slen {
                return false;
            }
            pos += 1;
            while pos <= slen && is_utf8_continuation(byte_at(pos)) {
                pos += 1;
            }
            rem -= 1;
        }
    } else {
        let mut rem = n.unsigned_abs();
        while rem > 0 {
            if pos <= 1 {
                return false;
            }
            pos -= 1;
            while pos > 1 && is_utf8_continuation(byte_at(pos)) {
                pos -= 1;
            }
            rem -= 1;
        }
    }
    // SAFETY: Caller guarantees `out_pos` is valid for writes.
    unsafe {
        *out_pos = pos;
    }
    true
}

/// Slices `text` by 0-based UTF-8 codepoint indices `[start_char, end_char)`.
///
/// # Safety
/// `text` must be a valid non-null `*const SpStringHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_utf8_sub(
    text: *const SpStringHeader,
    start_char: i64,
    has_end: bool,
    end_char: i64,
) -> *mut SpStringHeader {
    // SAFETY: Delegates to `sp_string_slice`, which uses identical codepoint semantics.
    unsafe { sp_string_slice(text, start_char, has_end, end_char) }
}
