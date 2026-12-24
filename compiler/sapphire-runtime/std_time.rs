//! Native `std.time` runtime entry points matching Python and Lua 5.1 parity.

use std::thread;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use crate::panic::panic_with_str;

/// Returns wall-clock seconds since the Unix epoch as an IEEE-754 double.
#[no_mangle]
pub extern "C" fn sp_time_now() -> f64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or(Duration::ZERO)
        .as_secs_f64()
}

/// Suspends the current thread for `seconds`, panicking on non-finite durations.
#[no_mangle]
pub extern "C" fn sp_time_sleep(seconds: f64) {
    if !seconds.is_finite() {
        panic_with_str("time.sleep: duration must be a finite number");
    }
    if seconds > 0.0 {
        let Ok(duration) = Duration::try_from_secs_f64(seconds) else {
            panic_with_str("time.sleep: duration out of range");
        };
        thread::sleep(duration);
    }
}
