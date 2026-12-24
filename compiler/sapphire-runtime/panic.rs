//! Fail-fast runtime panic formatting and termination (`sp_runtime_panic`).

use std::ffi::CStr;
use std::io::Write;
use std::os::raw::c_char;

/// Formats a Sapphire runtime panic message with the canonical prefix.
#[must_use]
pub fn format_panic_message(message: &str) -> String {
    format!("Sapphire panic: {message}\n")
}

/// Prints a formatted panic message to stderr and aborts with exit code 1.
pub fn panic_with_str(message: &str) -> ! {
    // Write directly without `format!` so out-of-memory panics do not trigger
    // a recursive allocation failure before printing diagnostics.
    let mut stderr = std::io::stderr();
    let _ = stderr.write_all(b"Sapphire panic: ");
    let _ = stderr.write_all(message.as_bytes());
    let _ = stderr.write_all(b"\n");
    let _ = stderr.flush();
    std::process::exit(1)
}

/// C-ABI panic entry point taking a UTF-8 byte slice `(data, len)`.
///
/// # Safety
/// When `len > 0`, `data` must point to at least `len` readable bytes.
#[no_mangle]
pub unsafe extern "C" fn sp_runtime_panic(data: *const u8, len: u64) -> ! {
    if data.is_null() || len == 0 {
        panic_with_str("runtime error");
    }
    let byte_len =
        usize::try_from(len).unwrap_or_else(|_| panic_with_str("panic message too long"));
    // SAFETY: Caller guarantees `data` is valid for `byte_len` readable bytes.
    let bytes = unsafe { std::slice::from_raw_parts(data, byte_len) };
    let message = String::from_utf8_lossy(bytes);
    panic_with_str(&message)
}

/// C-ABI panic entry point taking a NUL-terminated C string.
///
/// # Safety
/// If non-null, `message` must point to a valid NUL-terminated C string.
#[no_mangle]
pub unsafe extern "C" fn sp_runtime_panic_cstr(message: *const c_char) -> ! {
    if message.is_null() {
        panic_with_str("runtime error");
    }
    // SAFETY: Caller guarantees `message` is a valid NUL-terminated C string.
    let cstr = unsafe { CStr::from_ptr(message) };
    let text = cstr.to_string_lossy();
    panic_with_str(&text)
}

#[cfg(test)]
#[path = "panic_test.rs"]
mod tests;
