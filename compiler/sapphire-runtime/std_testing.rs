//! Native `std.testing` runtime entry points for fatal assertions and
//! non-fatal `expect_*` failure accumulation.

use std::ffi::{c_char, CStr};
use std::sync::Mutex;

use crate::panic::panic_with_str;
use crate::string::{sp_string_as_str, SpStringHeader};

static EXPECT_FAILURES: Mutex<Vec<String>> = Mutex::new(Vec::new());

/// Normalizes a nullable `SpStringHeader` failure message, falling back to `default_msg`.
///
/// # Safety
/// If non-null, `msg` must point to a valid `SpStringHeader`.
pub(crate) unsafe fn normalize_fail_message(
    msg: *const SpStringHeader,
    default_msg: &str,
) -> String {
    if msg.is_null() {
        return default_msg.to_string();
    }
    // SAFETY: Non-null `msg` is guaranteed by the caller to be a valid `SpStringHeader`.
    let text = unsafe { sp_string_as_str(msg) };
    if text.is_empty() {
        default_msg.to_string()
    } else {
        text.to_string()
    }
}

/// Formats the summary panic message for one or more accumulated `expect_*` failures.
#[must_use]
pub(crate) fn format_failure_summary(test_name: &str, failures: &[String]) -> String {
    format!(
        "test '{test_name}' recorded {} failed expectation(s): {}",
        failures.len(),
        failures.join("; ")
    )
}

/// Drains and returns all recorded `expect_*` failures for the current test.
#[must_use]
pub(crate) fn take_recorded_failures() -> Vec<String> {
    match EXPECT_FAILURES.lock() {
        Ok(mut guard) => std::mem::take(&mut *guard),
        Err(_) => Vec::new(),
    }
}

/// Decodes a nullable NUL-terminated UTF-8 test name C string, defaulting to `"<test>"`.
///
/// # Safety
/// If non-null, `test_name` must point to a valid NUL-terminated C string.
pub(crate) unsafe fn resolve_test_name(test_name: *const c_char) -> String {
    if test_name.is_null() {
        return "<test>".to_string();
    }
    // SAFETY: Non-null `test_name` is a static NUL-terminated C string from the harness.
    unsafe { CStr::from_ptr(test_name) }
        .to_str()
        .unwrap_or("<test>")
        .to_string()
}

/// Terminates execution immediately with a canonical Sapphire panic message.
///
/// # Safety
/// `msg` must be null or a valid `*const SpStringHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_testing_fail(msg: *const SpStringHeader) -> ! {
    // SAFETY: Caller guarantees `msg` is null or a valid `SpStringHeader`.
    let text = unsafe { normalize_fail_message(msg, "test failed") };
    panic_with_str(&text);
}

/// Clears accumulated `expect_*` failures before running a `@test` function.
#[no_mangle]
pub extern "C" fn sp_testing_reset() {
    if let Ok(mut guard) = EXPECT_FAILURES.lock() {
        guard.clear();
    }
}

/// Records a non-fatal `expect_*` failure so the rest of the `@test` continues.
///
/// # Safety
/// `msg` must be null or a valid `*const SpStringHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_testing_record_failure(msg: *const SpStringHeader) {
    // SAFETY: Caller guarantees `msg` is null or a valid `SpStringHeader`.
    let text = unsafe { normalize_fail_message(msg, "expectation failed") };
    eprintln!("  expectation failed: {text}");
    if let Ok(mut guard) = EXPECT_FAILURES.lock() {
        guard.push(text);
    }
}

/// Checks whether any non-fatal `expect_*` failures were recorded during the
/// current `@test`, panicking with a summary if so.
///
/// # Safety
/// `test_name` must be null or a valid NUL-terminated UTF-8 C string.
#[no_mangle]
pub unsafe extern "C" fn sp_testing_check_failures(test_name: *const c_char) {
    let failures = take_recorded_failures();
    if failures.is_empty() {
        return;
    }
    // SAFETY: Caller guarantees `test_name` is null or a valid NUL-terminated C string.
    let name = unsafe { resolve_test_name(test_name) };
    let summary = format_failure_summary(&name, &failures);
    panic_with_str(&summary);
}

#[cfg(test)]
#[path = "std_testing_test.rs"]
mod tests;
