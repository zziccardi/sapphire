//! Native `std.math` runtime entry points matching Python and Lua 5.1 parity.

use crate::panic::panic_with_str;

const I64_MIN_FLOAT: f64 = -9_223_372_036_854_775_808.0;
const I64_MAX_EXCL_FLOAT: f64 = 9_223_372_036_854_775_808.0;

fn checked_float_to_i64(value: f64, fn_name: &str) -> i64 {
    if !value.is_finite() {
        panic_with_str(&format!(
            "math.{fn_name}: cannot convert non-finite float (NaN or Inf) to int"
        ));
    }
    if !(I64_MIN_FLOAT..I64_MAX_EXCL_FLOAT).contains(&value) {
        panic_with_str(&format!(
            "math.{fn_name}: float out of signed 64-bit int range"
        ));
    }
    #[allow(clippy::cast_possible_truncation)]
    let converted = value as i64;
    converted
}

/// Returns `|x|` for 64-bit signed integers, panicking on `i64::MIN` overflow.
#[no_mangle]
pub extern "C" fn sp_math_abs_int(x: i64) -> i64 {
    x.checked_abs()
        .unwrap_or_else(|| panic_with_str("math.abs: signed 64-bit integer overflow on i64::MIN"))
}

/// Returns `|x|` for IEEE-754 doubles, normalizing `-0.0` to `+0.0`.
#[no_mangle]
pub extern "C" fn sp_math_abs_float(x: f64) -> f64 {
    if x == 0.0 {
        0.0
    } else {
        x.abs()
    }
}

/// Returns `min(a, b)` for `int`.
#[no_mangle]
pub const extern "C" fn sp_math_min_int(a: i64, b: i64) -> i64 {
    if a < b {
        a
    } else {
        b
    }
}

/// Returns `min(a, b)` for `float`, propagating `NaN` symmetrically.
#[no_mangle]
pub extern "C" fn sp_math_min_float(a: f64, b: f64) -> f64 {
    if a.is_nan() || b.is_nan() {
        return f64::NAN;
    }
    if a < b {
        a
    } else {
        b
    }
}

/// Returns `max(a, b)` for `int`.
#[no_mangle]
pub const extern "C" fn sp_math_max_int(a: i64, b: i64) -> i64 {
    if a > b {
        a
    } else {
        b
    }
}

/// Returns `max(a, b)` for `float`, propagating `NaN` symmetrically.
#[no_mangle]
pub extern "C" fn sp_math_max_float(a: f64, b: f64) -> f64 {
    if a.is_nan() || b.is_nan() {
        return f64::NAN;
    }
    if a > b {
        a
    } else {
        b
    }
}

/// Computes `sqrt(x)`, writing to `*out_val` and returning `true` when `x >= 0`.
///
/// # Safety
/// `out_val` must be a valid, aligned writable pointer to an `f64`.
#[no_mangle]
pub unsafe extern "C" fn sp_math_sqrt(x: f64, out_val: *mut f64) -> bool {
    if x < 0.0 {
        return false;
    }
    // SAFETY: Caller guarantees `out_val` is valid for writes.
    unsafe {
        *out_val = x.sqrt();
    }
    true
}

/// Computes truncating `a / b`, returning `false` on division by zero or `i64::MIN / -1` overflow.
///
/// # Safety
/// `out_val` must be a valid, aligned writable pointer to an `i64`.
#[no_mangle]
pub unsafe extern "C" fn sp_math_safe_div_int(a: i64, b: i64, out_val: *mut i64) -> bool {
    let Some(quot) = a.checked_div(b) else {
        return false;
    };
    // SAFETY: Caller guarantees `out_val` is valid for writes.
    unsafe {
        *out_val = quot;
    }
    true
}

/// Computes `a / b` for floats, returning `false` when `b == 0.0`.
///
/// # Safety
/// `out_val` must be a valid, aligned writable pointer to an `f64`.
#[no_mangle]
pub unsafe extern "C" fn sp_math_safe_div_float(a: f64, b: f64, out_val: *mut f64) -> bool {
    if b == 0.0 {
        return false;
    }
    // SAFETY: Caller guarantees `out_val` is valid for writes.
    unsafe {
        *out_val = a / b;
    }
    true
}

/// Computes `ln(x)` or `log_base(x)`, returning `false` on domain errors.
///
/// # Safety
/// `out_val` must be a valid, aligned writable pointer to an `f64`.
#[no_mangle]
pub unsafe extern "C" fn sp_math_log(x: f64, has_base: bool, base: f64, out_val: *mut f64) -> bool {
    if x <= 0.0 {
        return false;
    }
    let result = if has_base {
        if base <= 0.0 || (base - 1.0).abs() == 0.0 {
            return false;
        }
        x.ln() / base.ln()
    } else {
        x.ln()
    };
    // SAFETY: Caller guarantees `out_val` is valid for writes.
    unsafe {
        *out_val = result;
    }
    true
}

/// Computes IEEE-754 `base ** exp` matching Sapphire's Python and Lua rules.
#[no_mangle]
pub extern "C" fn sp_math_pow(base: f64, exp: f64) -> f64 {
    if exp == 0.0 || (base - 1.0).abs() == 0.0 {
        return 1.0;
    }
    if base.is_nan() || exp.is_nan() {
        return f64::NAN;
    }
    base.powf(exp)
}

/// Computes `ceil(x)` as `i64`, panicking on non-finite or out-of-range inputs.
#[no_mangle]
pub extern "C" fn sp_math_ceil(x: f64) -> i64 {
    checked_float_to_i64(x.ceil(), "ceil")
}

/// Computes `floor(x)` as `i64`, panicking on non-finite or out-of-range inputs.
#[no_mangle]
pub extern "C" fn sp_math_floor(x: f64) -> i64 {
    checked_float_to_i64(x.floor(), "floor")
}
