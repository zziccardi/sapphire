//! Native `std.testing` runtime entry points for fatal assertions and
//! non-fatal `expect_*` failure accumulation.

use std::ffi::{c_char, CStr};
use std::sync::Mutex;

use crate::panic::panic_with_str;
use crate::string::{sp_string_as_str, SpStringHeader};

static EXPECT_FAILURES: Mutex<Vec<String>> = Mutex::new(Vec::new());

/// Terminates execution immediately with a canonical Sapphire panic message.
///
/// # Safety
/// `msg` must be null or a valid `*const SpStringHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_testing_fail(msg: *const SpStringHeader) -> ! {
    if msg.is_null() {
        panic_with_str("test failed");
    }
    // SAFETY: Non-null `msg` is guaranteed by the caller to be a valid `SpStringHeader`.
    let text = unsafe { sp_string_as_str(msg) };
    if text.is_empty() {
        panic_with_str("test failed");
    }
    panic_with_str(text);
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
    let text = if msg.is_null() {
        "expectation failed"
    } else {
        // SAFETY: Non-null `msg` is guaranteed by the caller to be a valid `SpStringHeader`.
        let s = unsafe { sp_string_as_str(msg) };
        if s.is_empty() {
            "expectation failed"
        } else {
            s
        }
    };
    eprintln!("  expectation failed: {text}");
    if let Ok(mut guard) = EXPECT_FAILURES.lock() {
        guard.push(text.to_string());
    }
}

/// Checks whether any non-fatal `expect_*` failures were recorded during the
/// current `@test`, panicking with a summary if so.
///
/// # Safety
/// `test_name` must be null or a valid NUL-terminated UTF-8 C string.
#[no_mangle]
pub unsafe extern "C" fn sp_testing_check_failures(test_name: *const c_char) {
    let failures = match EXPECT_FAILURES.lock() {
        Ok(mut guard) => std::mem::take(&mut *guard),
        Err(_) => Vec::new(),
    };
    if failures.is_empty() {
        return;
    }
    let name = if test_name.is_null() {
        "<test>"
    } else {
        // SAFETY: Non-null `test_name` is a static NUL-terminated C string from the harness.
        unsafe { CStr::from_ptr(test_name) }
            .to_str()
            .unwrap_or("<test>")
    };
    let summary = format!(
        "test '{name}' recorded {} failed expectation(s): {}",
        failures.len(),
        failures.join("; ")
    );
    panic_with_str(&summary);
}
