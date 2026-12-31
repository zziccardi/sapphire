//! Reference-counted immutable UTF-8 string (`SpString`) and C-ABI helpers.
//!
//! Memory layout (64-bit C-ABI):
//! ```text
//! offset 0..8   : refcount (u64; 0 == immortal static literal, >= 1 == heap)
//! offset 8..16  : len (u64; UTF-8 byte length excluding trailing NUL)
//! offset 16..   : inline UTF-8 bytes followed by a single trailing `\0` byte
//! ```
//!
//! Static string literals emitted by LLVM IR use `{ i64 0, i64 <len>, [N x i8] }`
//! in read-only memory (`refcount == 0`), so retain/release are zero-cost no-ops
//! and never write to `.rodata`.

use std::alloc::{alloc, dealloc, Layout};
use std::cell::Cell;
use std::cmp::Ordering;
use std::ffi::CStr;
use std::os::raw::{c_char, c_int};
use std::ptr;

use crate::panic::panic_with_str;

/// Header shared by heap-allocated and immortal static `SpString` values.
#[repr(C)]
pub struct SpStringHeader {
    /// Non-atomic reference count (`0` marks an immortal static literal).
    pub refcount: Cell<u64>,
    /// UTF-8 byte length (excluding the trailing NUL terminator).
    pub len: u64,
}

const HEADER_SIZE: usize = std::mem::size_of::<SpStringHeader>();
const HEADER_ALIGN: usize = std::mem::align_of::<SpStringHeader>();

extern "C" {
    fn printf(fmt: *const c_char, ...) -> c_int;
}

fn string_alloc_layout(byte_len: usize) -> Layout {
    let total = HEADER_SIZE
        .checked_add(byte_len)
        .and_then(|size| size.checked_add(1))
        .unwrap_or_else(|| panic_with_str("string allocation size overflow"));
    Layout::from_size_align(total, HEADER_ALIGN)
        .unwrap_or_else(|_| panic_with_str("invalid string allocation layout"))
}

/// Allocates a new heap `SpString` initialized from `bytes` with `refcount = 1`.
#[must_use]
pub fn sp_string_new_from_bytes(bytes: &[u8]) -> *mut SpStringHeader {
    let layout = string_alloc_layout(bytes.len());
    // SAFETY: `layout` has non-zero size (`HEADER_SIZE + bytes.len() + 1 >= 17`).
    let raw = unsafe { alloc(layout) };
    if raw.is_null() {
        panic_with_str("out of memory allocating String");
    }
    #[allow(clippy::cast_ptr_alignment)]
    // `alloc(layout)` guarantees alignment to `HEADER_ALIGN`.
    let header_ptr = raw.cast::<SpStringHeader>();
    let byte_len_u64 =
        u64::try_from(bytes.len()).unwrap_or_else(|_| panic_with_str("string length exceeds u64"));
    // SAFETY: `raw` is aligned to `HEADER_ALIGN` and large enough for header + bytes + NUL.
    unsafe {
        header_ptr.write(SpStringHeader {
            refcount: Cell::new(1),
            len: byte_len_u64,
        });
        let data_ptr = raw.add(HEADER_SIZE);
        if !bytes.is_empty() {
            ptr::copy_nonoverlapping(bytes.as_ptr(), data_ptr, bytes.len());
        }
        data_ptr.add(bytes.len()).write(0);
    }
    header_ptr
}

/// Allocates a new heap `SpString` from a Rust `&str`.
#[must_use]
pub fn sp_string_new_from_str(text: &str) -> *mut SpStringHeader {
    sp_string_new_from_bytes(text.as_bytes())
}

/// Views the UTF-8 bytes of a valid `SpString` pointer (or `""` if null).
///
/// # Safety
/// If non-null, `string_ptr` must point to a live `SpStringHeader` followed
/// by `len` UTF-8 bytes within the same allocation (heap or static constant).
pub(crate) unsafe fn sp_string_as_str<'a>(string_ptr: *const SpStringHeader) -> &'a str {
    if string_ptr.is_null() {
        return "";
    }
    // SAFETY: Derive the trailing byte pointer directly from `string_ptr` (never
    // from a `&SpStringHeader` reference) to preserve full allocation provenance.
    let byte_len = unsafe {
        let len_u64 = ptr::addr_of!((*string_ptr).len).read();
        usize::try_from(len_u64).unwrap_or_else(|_| panic_with_str("String length exceeds usize"))
    };
    if byte_len == 0 {
        return "";
    }
    // SAFETY: Trailing UTF-8 payload immediately follows `HEADER_SIZE` within the allocation.
    let data_ptr = unsafe { string_ptr.cast::<u8>().add(HEADER_SIZE) };
    // SAFETY: `data_ptr` is readable for `byte_len` bytes as recorded in `(*string_ptr).len`.
    let slice = unsafe { std::slice::from_raw_parts(data_ptr, byte_len) };
    std::str::from_utf8(slice).unwrap_or("")
}

/// C-ABI constructor allocating a new `SpString` from `(data, len)`.
///
/// # Safety
/// When `len > 0`, `data` must point to at least `len` readable UTF-8 bytes.
#[no_mangle]
pub unsafe extern "C" fn sp_string_from_bytes(data: *const u8, len: u64) -> *mut SpStringHeader {
    if data.is_null() || len == 0 {
        return sp_string_new_from_bytes(&[]);
    }
    let byte_len =
        usize::try_from(len).unwrap_or_else(|_| panic_with_str("String length exceeds usize"));
    // SAFETY: Caller guarantees `data` is readable for `byte_len` bytes.
    let bytes = unsafe { std::slice::from_raw_parts(data, byte_len) };
    if let Ok(valid) = std::str::from_utf8(bytes) {
        sp_string_new_from_bytes(valid.as_bytes())
    } else {
        let lossy = String::from_utf8_lossy(bytes);
        sp_string_new_from_bytes(lossy.as_bytes())
    }
}

/// Increments the reference count of a heap `SpString` and returns it.
///
/// Immortal static literals (`refcount == 0`) and null pointers are no-ops.
///
/// # Safety
/// If non-null, `string_ptr` must point to a valid `SpStringHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_string_retain(string_ptr: *mut SpStringHeader) -> *mut SpStringHeader {
    if string_ptr.is_null() {
        return string_ptr;
    }
    // SAFETY: Caller guarantees `string_ptr` points to a valid header.
    let rc_ptr = unsafe { ptr::addr_of!((*string_ptr).refcount) };
    // SAFETY: `rc_ptr` points to `refcount` inside the live single-threaded header.
    let current = unsafe { (*rc_ptr).get() };
    if current > 0 {
        let next = current
            .checked_add(1)
            .unwrap_or_else(|| panic_with_str("String reference count overflow"));
        // SAFETY: `rc_ptr` points to `refcount` inside the live single-threaded header.
        unsafe { (*rc_ptr).set(next) };
    }
    string_ptr
}

/// Decrements the reference count of a heap `SpString`, freeing it at zero.
///
/// Immortal static literals (`refcount == 0`) and null pointers are no-ops.
///
/// # Safety
/// If non-null, `string_ptr` must point to a live `SpStringHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_string_release(string_ptr: *mut SpStringHeader) {
    if string_ptr.is_null() {
        return;
    }
    // SAFETY: Caller guarantees `string_ptr` points to a valid live header.
    let rc_ptr = unsafe { ptr::addr_of!((*string_ptr).refcount) };
    // SAFETY: `rc_ptr` points to `refcount` inside the live single-threaded header.
    let current = unsafe { (*rc_ptr).get() };
    if current == 0 {
        return;
    }
    if current > 1 {
        // SAFETY: `rc_ptr` points to `refcount` inside the live single-threaded header.
        unsafe { (*rc_ptr).set(current - 1) };
        return;
    }
    // SAFETY: `string_ptr` is uniquely owned (`current == 1`) and readable for `len`.
    let byte_len = unsafe {
        let len_u64 = ptr::addr_of!((*string_ptr).len).read();
        usize::try_from(len_u64).unwrap_or_else(|_| panic_with_str("String length exceeds usize"))
    };
    let layout = string_alloc_layout(byte_len);
    // SAFETY: `refcount` reached 0 so no aliases remain; layout matches `sp_string_new_from_bytes`.
    unsafe { dealloc(string_ptr.cast::<u8>(), layout) };
}

/// Concatenates two `SpString` values into a newly allocated `SpString`.
///
/// # Safety
/// Both pointers must be null or valid `SpStringHeader` pointers.
#[no_mangle]
pub unsafe extern "C" fn sp_string_concat(
    lhs: *const SpStringHeader,
    rhs: *const SpStringHeader,
) -> *mut SpStringHeader {
    // SAFETY: Pointers are validated by caller contract.
    let left_str = unsafe { sp_string_as_str(lhs) };
    let right_str = unsafe { sp_string_as_str(rhs) };
    let total = left_str
        .len()
        .checked_add(right_str.len())
        .unwrap_or_else(|| panic_with_str("String concatenation length overflow"));
    let mut combined = Vec::with_capacity(total);
    combined.extend_from_slice(left_str.as_bytes());
    combined.extend_from_slice(right_str.as_bytes());
    sp_string_new_from_bytes(&combined)
}

/// Returns `true` when two `SpString` values have identical UTF-8 content.
///
/// # Safety
/// Both pointers must be null or valid `SpStringHeader` pointers.
#[no_mangle]
pub unsafe extern "C" fn sp_string_eq(
    lhs: *const SpStringHeader,
    rhs: *const SpStringHeader,
) -> bool {
    if ptr::eq(lhs, rhs) {
        return true;
    }
    // SAFETY: Pointers are validated by caller contract.
    unsafe { sp_string_as_str(lhs) == sp_string_as_str(rhs) }
}

/// Lexicographically compares two `SpString` values (`-1`, `0`, or `1`).
///
/// # Safety
/// Both pointers must be null or valid `SpStringHeader` pointers.
#[no_mangle]
pub unsafe extern "C" fn sp_string_cmp(
    lhs: *const SpStringHeader,
    rhs: *const SpStringHeader,
) -> i64 {
    if ptr::eq(lhs, rhs) {
        return 0;
    }
    // SAFETY: Pointers are validated by caller contract.
    match unsafe { sp_string_as_str(lhs).cmp(sp_string_as_str(rhs)) } {
        Ordering::Less => -1,
        Ordering::Equal => 0,
        Ordering::Greater => 1,
    }
}

/// Returns the number of Unicode scalar values (`chars`) in `string_ptr`.
///
/// # Safety
/// `string_ptr` must be null or a valid `SpStringHeader` pointer.
#[no_mangle]
pub unsafe extern "C" fn sp_string_size(string_ptr: *const SpStringHeader) -> i64 {
    // SAFETY: Caller guarantees pointer validity.
    let text = unsafe { sp_string_as_str(string_ptr) };
    let count = if text.is_ascii() {
        text.len()
    } else {
        text.chars().count()
    };
    i64::try_from(count).unwrap_or(i64::MAX)
}

/// Returns `true` when `string_ptr` is empty.
///
/// # Safety
/// `string_ptr` must be null or a valid `SpStringHeader` pointer.
#[no_mangle]
pub unsafe extern "C" fn sp_string_empty(string_ptr: *const SpStringHeader) -> bool {
    // SAFETY: Caller guarantees pointer validity.
    unsafe { sp_string_as_str(string_ptr).is_empty() }
}

/// Returns `true` when `haystack` contains `needle`.
///
/// # Safety
/// Both pointers must be null or valid `SpStringHeader` pointers.
#[no_mangle]
pub unsafe extern "C" fn sp_string_contains(
    haystack: *const SpStringHeader,
    needle: *const SpStringHeader,
) -> bool {
    // SAFETY: Caller guarantees pointer validity.
    unsafe { sp_string_as_str(haystack).contains(sp_string_as_str(needle)) }
}

/// Returns `true` when `text` starts with `prefix`.
///
/// # Safety
/// Both pointers must be null or valid `SpStringHeader` pointers.
#[no_mangle]
pub unsafe extern "C" fn sp_string_starts_with(
    text: *const SpStringHeader,
    prefix: *const SpStringHeader,
) -> bool {
    // SAFETY: Caller guarantees pointer validity.
    unsafe { sp_string_as_str(text).starts_with(sp_string_as_str(prefix)) }
}

/// Returns `true` when `text` ends with `suffix`.
///
/// # Safety
/// Both pointers must be null or valid `SpStringHeader` pointers.
#[no_mangle]
pub unsafe extern "C" fn sp_string_ends_with(
    text: *const SpStringHeader,
    suffix: *const SpStringHeader,
) -> bool {
    // SAFETY: Caller guarantees pointer validity.
    unsafe { sp_string_as_str(text).ends_with(sp_string_as_str(suffix)) }
}

/// Returns an uppercase copy of `text`.
///
/// # Safety
/// `text` must be null or a valid `SpStringHeader` pointer.
#[no_mangle]
pub unsafe extern "C" fn sp_string_upper(text: *const SpStringHeader) -> *mut SpStringHeader {
    // SAFETY: Caller guarantees pointer validity.
    let upper = unsafe { sp_string_as_str(text) }.to_uppercase();
    sp_string_new_from_str(&upper)
}

/// Returns a lowercase copy of `text`.
///
/// # Safety
/// `text` must be null or a valid `SpStringHeader` pointer.
#[no_mangle]
pub unsafe extern "C" fn sp_string_lower(text: *const SpStringHeader) -> *mut SpStringHeader {
    // SAFETY: Caller guarantees pointer validity.
    let lower = unsafe { sp_string_as_str(text) }.to_lowercase();
    sp_string_new_from_str(&lower)
}

/// Strips leading/trailing whitespace (when `!has_chars`) or characters in `chars`.
///
/// # Safety
/// `text` (and `chars` when `has_chars` is true) must be null or valid `SpStringHeader` pointers.
#[no_mangle]
pub unsafe extern "C" fn sp_string_strip(
    text: *const SpStringHeader,
    has_chars: bool,
    chars: *const SpStringHeader,
) -> *mut SpStringHeader {
    // SAFETY: Caller guarantees pointer validity.
    let source = unsafe { sp_string_as_str(text) };
    let trimmed = if !has_chars || chars.is_null() {
        source.trim()
    } else {
        let strip_set = unsafe { sp_string_as_str(chars) };
        source.trim_matches(|ch| strip_set.contains(ch))
    };
    sp_string_new_from_str(trimmed)
}

/// Clamps a signed codepoint index into `[0, cp_len]`, resolving negative indices.
fn clamp_codepoint_index(index: i64, cp_len: usize) -> usize {
    let cp_len_i64 = i64::try_from(cp_len).unwrap_or(i64::MAX);
    let resolved = if index < 0 {
        cp_len_i64.saturating_add(index)
    } else {
        index
    };
    if resolved <= 0 {
        0
    } else if resolved >= cp_len_i64 {
        cp_len
    } else {
        usize::try_from(resolved).unwrap_or(cp_len)
    }
}

/// Returns the UTF-8 byte offset for codepoint index `cp_index` (or `text.len()`).
fn codepoint_to_byte_offset(text: &str, cp_index: usize) -> usize {
    if text.is_ascii() {
        return cp_index.min(text.len());
    }
    text.char_indices()
        .nth(cp_index)
        .map_or(text.len(), |(byte_idx, _)| byte_idx)
}

/// Slices `text` over codepoint range `[start, end)` supporting negative indices.
///
/// # Safety
/// `text` must be null or a valid `SpStringHeader` pointer.
#[no_mangle]
pub unsafe extern "C" fn sp_string_slice(
    text: *const SpStringHeader,
    start: i64,
    has_end: bool,
    end: i64,
) -> *mut SpStringHeader {
    // SAFETY: Caller guarantees pointer validity.
    let source = unsafe { sp_string_as_str(text) };
    let cp_len = if source.is_ascii() {
        source.len()
    } else {
        source.chars().count()
    };
    let start_cp = clamp_codepoint_index(start, cp_len);
    let end_cp = if has_end {
        clamp_codepoint_index(end, cp_len)
    } else {
        cp_len
    };
    if end_cp <= start_cp {
        return sp_string_new_from_bytes(&[]);
    }
    let start_byte = codepoint_to_byte_offset(source, start_cp);
    let end_byte = codepoint_to_byte_offset(source, end_cp);
    sp_string_new_from_str(&source[start_byte..end_byte])
}

/// Pure-Rust implementation of `String.find(sub, start, reverse)`.
pub(crate) fn find_substring_codepoint(
    source: &str,
    needle: &str,
    start: i64,
    reverse: bool,
) -> Option<i64> {
    let cp_len = if source.is_ascii() {
        source.len()
    } else {
        source.chars().count()
    };
    let cp_len_i64 = i64::try_from(cp_len).unwrap_or(i64::MAX);
    let mut start_cp_i64 = if start < 0 {
        cp_len_i64.saturating_add(start)
    } else {
        start
    };
    if start_cp_i64 < 0 {
        start_cp_i64 = 0;
    }
    if needle.is_empty() {
        if start_cp_i64 > cp_len_i64 {
            return None;
        }
        return Some(if reverse { cp_len_i64 } else { start_cp_i64 });
    }
    if start_cp_i64 >= cp_len_i64 {
        return None;
    }
    let start_cp = usize::try_from(start_cp_i64).ok()?;
    let start_byte = codepoint_to_byte_offset(source, start_cp);
    let tail = &source[start_byte..];
    let rel_byte = if reverse {
        tail.rfind(needle)?
    } else {
        tail.find(needle)?
    };
    let match_byte = start_byte + rel_byte;
    let match_cp = if source.is_ascii() {
        match_byte
    } else {
        source[..match_byte].chars().count()
    };
    i64::try_from(match_cp).ok()
}

/// Writes `1` or `0` to `out_ok` (when non-null) and returns the value or default.
///
/// # Safety
/// If non-null, `out_ok` must be valid for a single-byte write.
const unsafe fn write_optional_out<T: Copy>(
    result: Option<T>,
    default_value: T,
    out_ok: *mut u8,
) -> T {
    if let Some(value) = result {
        if !out_ok.is_null() {
            // SAFETY: Caller guarantees `out_ok` is writable.
            unsafe { out_ok.write(1) };
        }
        value
    } else {
        if !out_ok.is_null() {
            // SAFETY: Caller guarantees `out_ok` is writable.
            unsafe { out_ok.write(0) };
        }
        default_value
    }
}

/// Searches for `needle` in `text` starting at codepoint `start`.
///
/// Writes `1` to `*out_found` and returns the codepoint index on match,
/// or writes `0` and returns `0` when not found.
///
/// # Safety
/// `text`/`needle` must be null or valid `SpStringHeader`s; `out_found` must be writable.
#[no_mangle]
pub unsafe extern "C" fn sp_string_find(
    text: *const SpStringHeader,
    needle: *const SpStringHeader,
    start: i64,
    reverse: bool,
    out_found: *mut u8,
) -> i64 {
    // SAFETY: Caller guarantees valid string pointers and writable `out_found`.
    let source = unsafe { sp_string_as_str(text) };
    let sub = unsafe { sp_string_as_str(needle) };
    unsafe {
        write_optional_out(
            find_substring_codepoint(source, sub, start, reverse),
            0,
            out_found,
        )
    }
}

/// Parses an integer matching Sapphire's strict `String.to_int(radix)` rules.
pub(crate) fn parse_sapphire_int(source: &str, radix: i64) -> Option<i64> {
    if !(2..=36).contains(&radix) || source.contains('_') {
        return None;
    }
    let clean = source.trim();
    if clean.is_empty() {
        return None;
    }
    let (negative, rest) = if let Some(stripped) = clean.strip_prefix('-') {
        (true, stripped)
    } else if let Some(stripped) = clean.strip_prefix('+') {
        (false, stripped)
    } else {
        (false, clean)
    };
    let body = match radix {
        16 => rest
            .strip_prefix("0x")
            .or_else(|| rest.strip_prefix("0X"))
            .unwrap_or(rest),
        2 => rest
            .strip_prefix("0b")
            .or_else(|| rest.strip_prefix("0B"))
            .unwrap_or(rest),
        8 => rest
            .strip_prefix("0o")
            .or_else(|| rest.strip_prefix("0O"))
            .unwrap_or(rest),
        _ => rest,
    };
    if body.is_empty() || !body.bytes().all(|byte| byte.is_ascii_alphanumeric()) {
        return None;
    }
    let radix_u32 = u32::try_from(radix).ok()?;
    let magnitude = u64::from_str_radix(body, radix_u32).ok()?;
    if negative {
        let min_mag = i64::MIN.unsigned_abs();
        if magnitude > min_mag {
            return None;
        }
        if magnitude == min_mag {
            Some(i64::MIN)
        } else {
            i64::try_from(magnitude).ok().map(|val| -val)
        }
    } else {
        i64::try_from(magnitude).ok()
    }
}

/// Parses `text` as a 64-bit signed integer in `radix`, writing status to `*out_ok`.
///
/// # Safety
/// `text` must be null or a valid `SpStringHeader`; `out_ok` must be writable if non-null.
#[no_mangle]
pub unsafe extern "C" fn sp_string_to_int(
    text: *const SpStringHeader,
    radix: i64,
    out_ok: *mut u8,
) -> i64 {
    // SAFETY: Caller guarantees valid string pointer and writable `out_ok`.
    let source = unsafe { sp_string_as_str(text) };
    unsafe { write_optional_out(parse_sapphire_int(source, radix), 0, out_ok) }
}

/// Parses a float matching Sapphire's strict `String.to_float()` rules.
pub(crate) fn parse_sapphire_float(source: &str) -> Option<f64> {
    if source.contains('_') {
        return None;
    }
    let clean = source.trim();
    if clean.is_empty() {
        return None;
    }
    let unsigned = clean
        .strip_prefix('-')
        .or_else(|| clean.strip_prefix('+'))
        .unwrap_or(clean);
    if unsigned.starts_with("0x") || unsigned.starts_with("0X") {
        return None;
    }
    match clean.to_ascii_lowercase().as_str() {
        "inf" | "+inf" | "infinity" | "+infinity" => Some(f64::INFINITY),
        "-inf" | "-infinity" => Some(f64::NEG_INFINITY),
        "nan" | "+nan" | "-nan" => Some(f64::NAN),
        _ => clean.parse::<f64>().ok(),
    }
}

/// Parses `text` as a 64-bit float, writing status to `*out_ok`.
///
/// # Safety
/// `text` must be null or a valid `SpStringHeader`; `out_ok` must be writable if non-null.
#[no_mangle]
pub unsafe extern "C" fn sp_string_to_float(text: *const SpStringHeader, out_ok: *mut u8) -> f64 {
    // SAFETY: Caller guarantees valid string pointer and writable `out_ok`.
    let source = unsafe { sp_string_as_str(text) };
    unsafe { write_optional_out(parse_sapphire_float(source), 0.0, out_ok) }
}

/// Parses `text` as a boolean (`"true"`/`"false"`, case-insensitive, trimmed).
///
/// # Safety
/// `text` must be null or a valid `SpStringHeader`; `out_ok` must be writable if non-null.
#[no_mangle]
pub unsafe extern "C" fn sp_string_to_bool(text: *const SpStringHeader, out_ok: *mut u8) -> u8 {
    // SAFETY: Caller guarantees valid string pointer and writable `out_ok`.
    let source = unsafe { sp_string_as_str(text) };
    let parsed = match source.trim().to_ascii_lowercase().as_str() {
        "true" => Some(1_u8),
        "false" => Some(0_u8),
        _ => None,
    };
    // SAFETY: Caller guarantees `out_ok` is null or writable for 1 byte.
    unsafe { write_optional_out(parsed, 0, out_ok) }
}

/// Formats a signed 64-bit integer as an owned `SpString`.
#[no_mangle]
pub extern "C" fn sp_string_from_int(value: i64) -> *mut SpStringHeader {
    sp_string_new_from_str(&value.to_string())
}

/// Formats an IEEE-754 float matching Python/Sapphire string formatting.
#[must_use]
pub(crate) fn format_sapphire_float(value: f64) -> String {
    if value.is_nan() {
        return "nan".to_string();
    }
    if value.is_infinite() {
        return if value.is_sign_negative() {
            "-inf".to_string()
        } else {
            "inf".to_string()
        };
    }
    let mut rendered = format!("{value}");
    if !rendered.contains('.') && !rendered.contains('e') && !rendered.contains('E') {
        rendered.push_str(".0");
    }
    rendered
}

/// Formats a 64-bit float as an owned `SpString`.
#[no_mangle]
pub extern "C" fn sp_string_from_float(value: f64) -> *mut SpStringHeader {
    sp_string_new_from_str(&format_sapphire_float(value))
}

/// Formats a boolean (`"true"` or `"false"`) as an owned `SpString`.
#[no_mangle]
pub extern "C" fn sp_string_from_bool(value: bool) -> *mut SpStringHeader {
    sp_string_new_from_str(if value { "true" } else { "false" })
}

/// Prints a `SpString` followed by a newline to `stdout`, preserving embedded NULs.
///
/// # Safety
/// `text` must be null or a valid `SpStringHeader` pointer.
#[no_mangle]
pub unsafe extern "C" fn sp_print_string(text: *const SpStringHeader) {
    use std::io::Write;

    // SAFETY: Caller guarantees pointer validity.
    let source = unsafe { sp_string_as_str(text) };
    let mut stdout = std::io::stdout().lock();
    let _ = stdout.write_all(source.as_bytes());
    let _ = stdout.write_all(b"\n");
    let _ = stdout.flush();
}

/// JSON-escapes `source` into a NUL-terminated byte buffer for test harness output.
pub(crate) fn json_escape_bytes(source: &str) -> Vec<u8> {
    let mut out = Vec::with_capacity(source.len() + 8);
    for ch in source.chars() {
        match ch {
            '"' => out.extend_from_slice(br#"\""#),
            '\\' => out.extend_from_slice(br"\\"),
            '\n' => out.extend_from_slice(br"\n"),
            '\r' => out.extend_from_slice(br"\r"),
            '\t' => out.extend_from_slice(br"\t"),
            '\x08' => out.extend_from_slice(br"\b"),
            '\x0C' => out.extend_from_slice(br"\f"),
            control if (control as u32) < 0x20 => {
                let code = control as u32;
                out.extend_from_slice(format!("\\u{code:04x}").as_bytes());
            }
            other => {
                let mut utf8_buf = [0_u8; 4];
                out.extend_from_slice(other.encode_utf8(&mut utf8_buf).as_bytes());
            }
        }
    }
    out.push(0);
    out
}

/// Escapes a nullable C string for JSON test output.
///
/// # Safety
/// If non-null, `name_cstr` must point to a valid NUL-terminated C string.
pub(crate) unsafe fn escape_cstr_name(name_cstr: *const c_char) -> Vec<u8> {
    if name_cstr.is_null() {
        vec![0_u8]
    } else {
        // SAFETY: caller guarantees `name_cstr` is a valid NUL-terminated C string.
        let raw_name = unsafe { CStr::from_ptr(name_cstr) }.to_string_lossy();
        json_escape_bytes(&raw_name)
    }
}

#[must_use]
pub(crate) fn format_json_float_value(val: f64) -> String {
    if val.is_nan() {
        "NaN".to_string()
    } else if val.is_infinite() {
        if val.is_sign_negative() {
            "-Infinity".to_string()
        } else {
            "Infinity".to_string()
        }
    } else {
        format!("{val}")
    }
}

/// Prints `"\"<name>\": \"<json-escaped>\""` to C `stdout` and releases `value`.
///
/// Using C `printf` keeps output synchronized with the LLVM test harness's
/// `{`, `, `, and `}\n` writes even when stdout is redirected to a pipe.
///
/// # Safety
/// `name_cstr` must be a valid NUL-terminated C string; `value` must be null or
/// a valid owned `SpStringHeader` pointer.
#[no_mangle]
pub unsafe extern "C" fn sp_test_print_json_string(
    name_cstr: *const c_char,
    value: *mut SpStringHeader,
) {
    // SAFETY: Caller guarantees valid NUL-terminated `name_cstr` and valid `value`.
    let escaped_name = unsafe { escape_cstr_name(name_cstr) };
    let escaped = {
        let source = unsafe { sp_string_as_str(value) };
        json_escape_bytes(source)
    };
    // SAFETY: Both `escaped_name` and `escaped` are valid NUL-terminated C strings.
    unsafe {
        printf(
            c"\"%s\": \"%s\"".as_ptr(),
            escaped_name.as_ptr().cast::<c_char>(),
            escaped.as_ptr().cast::<c_char>(),
        );
        sp_string_release(value);
    }
}

/// Prints `"<escaped_name>": <json_float>` to stdout for `@test` float results.
///
/// Emits `NaN`, `Infinity`, or `-Infinity` for non-finite values so Python's
/// `json.loads` parses them as matching `float` values rather than failing on
/// libc's lowercase `nan`/`inf`.
///
/// # Safety
/// `name_cstr` must be a valid NUL-terminated UTF-8 C string.
#[no_mangle]
pub unsafe extern "C" fn sp_test_print_json_float(name_cstr: *const c_char, val: f64) {
    // SAFETY: caller guarantees `name_cstr` is a valid NUL-terminated C string when non-null.
    let escaped_name = unsafe { escape_cstr_name(name_cstr) };
    let rendered = format_json_float_value(val);
    let rendered_c = std::ffi::CString::new(rendered).unwrap_or_default();
    // SAFETY: Both `escaped_name` and `rendered_c` are valid NUL-terminated C strings.
    unsafe {
        printf(
            c"\"%s\": %s".as_ptr(),
            escaped_name.as_ptr().cast::<c_char>(),
            rendered_c.as_ptr(),
        );
    }
}

#[cfg(test)]
#[path = "string_test.rs"]
mod tests;
