//! Fail-fast runtime panic formatting and termination (`sp_runtime_panic`).

use std::ffi::CStr;
use std::io::Write;
use std::os::raw::c_char;

/// Formats a Sapphire runtime panic message with the canonical prefix.
#[must_use]
pub fn format_panic_message(message: &str) -> String {
    format!("Sapphire panic: {message}\n")
}

/// Writes the canonical Sapphire panic line to `writer` without intermediate `format!` allocation.
pub(crate) fn write_panic_message(writer: &mut impl Write, message: &str) {
    // Write directly without `format!` so out-of-memory panics do not trigger
    // a recursive allocation failure before printing diagnostics.
    let _ = writer.write_all(b"Sapphire panic: ");
    let _ = writer.write_all(message.as_bytes());
    let _ = writer.write_all(b"\n");
    let _ = writer.flush();
}

/// Decodes a `(data, len)` UTF-8 byte slice into a panic message, defaulting to `"runtime error"`.
///
/// # Safety
/// When `len > 0` and `data` is non-null, `data` must point to at least `len` readable bytes.
pub(crate) unsafe fn decode_panic_bytes(data: *const u8, len: u64) -> String {
    if data.is_null() || len == 0 {
        return "runtime error".to_string();
    }
    let Ok(byte_len) = usize::try_from(len) else {
        return "panic message too long".to_string();
    };
    // SAFETY: Caller guarantees `data` is valid for `byte_len` readable bytes.
    let bytes = unsafe { std::slice::from_raw_parts(data, byte_len) };
    String::from_utf8_lossy(bytes).into_owned()
}

/// Decodes a nullable NUL-terminated C string into a panic message, defaulting to `"runtime error"`.
///
/// # Safety
/// When non-null, `message` must point to a valid NUL-terminated C string.
pub(crate) unsafe fn decode_panic_cstr(message: *const c_char) -> String {
    if message.is_null() {
        return "runtime error".to_string();
    }
    // SAFETY: Caller guarantees `message` is a valid NUL-terminated C string.
    let cstr = unsafe { CStr::from_ptr(message) };
    cstr.to_string_lossy().into_owned()
}

/// Prints a formatted panic message to stderr and terminates with exit code 1.
///
/// Under `#[cfg(test)]`, unwinds with `panic!("{message}")` so `#[should_panic]`
/// unit tests on Rust-ABI helpers can verify defensive checks without exiting
/// the test process. In production builds, prints the canonical Sapphire panic
/// line and exits with status 1 so failures never unwind across `extern "C"`.
pub fn panic_with_str(message: &str) -> ! {
    #[cfg(test)]
    {
        panic!("{message}");
    }
    #[cfg(not(test))]
    {
        let mut stderr = std::io::stderr();
        write_panic_message(&mut stderr, message);
        std::process::exit(1)
    }
}

/// Asserts a runtime invariant, terminating via [`panic_with_str`] on failure.
#[inline]
pub(crate) fn require(cond: bool, message: &str) {
    if !cond {
        panic_with_str(message);
    }
}

/// Validates a non-null `*const T` pointer at an FFI boundary.
///
/// # Safety
/// When non-null, `ptr` must be valid for reads of `T` for lifetime `'a`.
#[inline]
#[must_use]
pub(crate) unsafe fn require_ref<'a, T>(ptr: *const T, message: &str) -> &'a T {
    // SAFETY: Caller guarantees `ptr` is valid for reads of `T` when non-null.
    unsafe { ptr.as_ref() }.unwrap_or_else(|| panic_with_str(message))
}

/// Validates a non-null `*mut T` pointer at an FFI boundary.
///
/// # Safety
/// When non-null, `ptr` must be valid for mutable access to `T` for lifetime `'a`.
#[inline]
#[must_use]
pub(crate) unsafe fn require_mut<'a, T>(ptr: *mut T, message: &str) -> &'a mut T {
    // SAFETY: Caller guarantees `ptr` is valid for mutable access to `T` when non-null.
    unsafe { ptr.as_mut() }.unwrap_or_else(|| panic_with_str(message))
}

/// Increments a reference count, terminating via [`panic_with_str`] on overflow.
#[inline]
#[must_use]
pub(crate) fn checked_inc_rc(count: u64, message: &str) -> u64 {
    count
        .checked_add(1)
        .unwrap_or_else(|| panic_with_str(message))
}

/// C-ABI panic entry point taking a UTF-8 byte slice `(data, len)`.
///
/// # Safety
/// When `len > 0`, `data` must point to at least `len` readable bytes.
#[no_mangle]
pub unsafe extern "C" fn sp_runtime_panic(data: *const u8, len: u64) -> ! {
    // SAFETY: Caller guarantees `data` is readable for `len` bytes when non-null.
    let message = unsafe { decode_panic_bytes(data, len) };
    panic_with_str(&message)
}

/// C-ABI panic entry point taking a NUL-terminated C string.
///
/// # Safety
/// If non-null, `message` must point to a valid NUL-terminated C string.
#[no_mangle]
pub unsafe extern "C" fn sp_runtime_panic_cstr(message: *const c_char) -> ! {
    // SAFETY: Caller guarantees `message` is a valid NUL-terminated C string when non-null.
    let text = unsafe { decode_panic_cstr(message) };
    panic_with_str(&text)
}

#[cfg(test)]
#[path = "panic_test.rs"]
mod tests;
