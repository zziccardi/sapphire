//! Native `std.testing` runtime entry points for assertion failures.

use crate::panic::panic_with_str;
use crate::string::{sp_string_as_str, SpStringHeader};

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
