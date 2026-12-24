use std::ffi::CString;

use crate::array::{sp_array_get_checked, sp_array_release, sp_array_size};
use crate::std_fs::{sp_fs_exists, sp_fs_read_file, sp_fs_remove_file, sp_fs_write_file};
use crate::std_math::{
    sp_math_abs_float, sp_math_abs_int, sp_math_ceil, sp_math_floor, sp_math_log,
    sp_math_max_float, sp_math_max_int, sp_math_min_float, sp_math_min_int, sp_math_pow,
    sp_math_safe_div_float, sp_math_safe_div_int, sp_math_sqrt,
};
use crate::std_os::{sp_os_args, sp_os_get_env, sp_os_set_args, sp_os_set_env};
use crate::std_time::{sp_time_now, sp_time_sleep};
use crate::std_utf8::{sp_utf8_offset, sp_utf8_size, sp_utf8_sub};
use crate::string::{sp_string_as_str, sp_string_new_from_str, sp_string_release, SpStringHeader};

#[test]
fn std_math_scalar_operations_match_sapphire_semantics() {
    assert_eq!(sp_math_abs_int(-42), 42);
    assert!(sp_math_abs_float(-0.0).is_sign_positive());
    assert_eq!(sp_math_min_int(10, 20), 10);
    assert_eq!(sp_math_max_int(10, 20), 20);
    assert!(sp_math_min_float(f64::NAN, 1.0).is_nan());
    assert!(sp_math_min_float(1.0, f64::NAN).is_nan());
    assert!(sp_math_max_float(f64::NAN, 1.0).is_nan());
    assert!(sp_math_max_float(1.0, f64::NAN).is_nan());
    assert!((sp_math_pow(2.0, 3.0) - 8.0).abs() < 1e-12);
    assert!((sp_math_pow(1.0, f64::NAN) - 1.0).abs() < 1e-12);
    assert_eq!(sp_math_ceil(3.25), 4);
    assert_eq!(sp_math_ceil(-0.5), 0);
    assert_eq!(sp_math_floor(3.89), 3);
    assert_eq!(sp_math_floor(-0.5), -1);
}

#[test]
fn std_math_optional_operations_match_sapphire_semantics() {
    let mut out_f = 0.0_f64;
    let mut out_i = 0_i64;
    // SAFETY: Stack out-pointers are valid and aligned.
    unsafe {
        assert!(sp_math_sqrt(16.0, &raw mut out_f));
        assert!((out_f - 4.0).abs() < 1e-12);
        assert!(!sp_math_sqrt(-1.0, &raw mut out_f));

        assert!(sp_math_safe_div_int(-7, 2, &raw mut out_i));
        assert_eq!(out_i, -3);
        assert!(!sp_math_safe_div_int(10, 0, &raw mut out_i));
        assert!(!sp_math_safe_div_int(i64::MIN, -1, &raw mut out_i));

        assert!(sp_math_safe_div_float(7.0, 2.0, &raw mut out_f));
        assert!((out_f - 3.5).abs() < 1e-12);
        assert!(!sp_math_safe_div_float(7.0, 0.0, &raw mut out_f));

        assert!(sp_math_log(100.0, true, 10.0, &raw mut out_f));
        assert!((out_f - 2.0).abs() < 1e-12);
        assert!(!sp_math_log(10.0, true, 1.0, &raw mut out_f));
        assert!(!sp_math_log(-5.0, false, 0.0, &raw mut out_f));
    }
}

#[test]
fn std_utf8_size_offset_and_sub_match_python_and_lua() {
    let text = sp_string_new_from_str("a💡b");
    let mut out = 0_i64;
    // SAFETY: `text` is a valid heap SpString and `out` is writable.
    unsafe {
        assert!(sp_utf8_size(text, &raw mut out));
        assert_eq!(out, 3);

        assert!(sp_utf8_offset(text, 1, false, 0, &raw mut out));
        assert_eq!(out, 1);
        assert!(sp_utf8_offset(text, 2, false, 0, &raw mut out));
        assert_eq!(out, 2);
        assert!(sp_utf8_offset(text, 3, false, 0, &raw mut out));
        assert_eq!(out, 6);
        assert!(sp_utf8_offset(text, -1, false, 0, &raw mut out));
        assert_eq!(out, 6);
        assert!(sp_utf8_offset(text, 0, true, 4, &raw mut out));
        assert_eq!(out, 2);
        assert!(!sp_utf8_offset(text, 1, true, 4, &raw mut out));
        assert!(!sp_utf8_offset(text, i64::MIN, false, 0, &raw mut out));

        let sliced = sp_utf8_sub(text, 1, true, 3);
        assert_eq!(sp_string_as_str(sliced), "💡b");
        sp_string_release(sliced);
        sp_string_release(text);
    }
}

#[test]
fn std_fs_os_and_time_roundtrip_cleanly() {
    let path_str = format!(
        "{}/sapphire_rt_fs_test_{}.txt",
        std::env::temp_dir().display(),
        std::process::id()
    );
    let path = sp_string_new_from_str(&path_str);
    let payload = sp_string_new_from_str("line1\r\nline2\n");

    let key = sp_string_new_from_str("SAPPHIRE_RT_STD_TEST_VAR");
    let val = sp_string_new_from_str("ok_123");
    let c_arg0 = CString::new("prog").unwrap();
    let c_arg1 = CString::new("--flag").unwrap();
    let argv = [c_arg0.as_ptr(), c_arg1.as_ptr()];

    let t1 = sp_time_now();
    assert!(t1 > 0.0);
    sp_time_sleep(0.001);
    assert!(sp_time_now() >= t1);

    // SAFETY: All `SpString` and `argv` pointers are valid for the duration of the test.
    unsafe {
        assert!(sp_fs_write_file(path, payload));
        assert!(sp_fs_exists(path));
        let read_back = sp_fs_read_file(path);
        assert!(!read_back.is_null());
        assert_eq!(sp_string_as_str(read_back), "line1\r\nline2\n");
        sp_string_release(read_back);
        assert!(sp_fs_remove_file(path));
        assert!(!sp_fs_exists(path));

        sp_os_set_env(key, val);
        let got = sp_os_get_env(key);
        assert!(!got.is_null());
        assert_eq!(sp_string_as_str(got), "ok_123");
        sp_string_release(got);

        sp_os_set_args(2, argv.as_ptr());
        let cli_args = sp_os_args();
        assert_eq!(sp_array_size(cli_args), 2);
        let mut first: *mut SpStringHeader = std::ptr::null_mut();
        sp_array_get_checked(cli_args, 1, (&raw mut first).cast::<u8>());
        assert_eq!(sp_string_as_str(first), "--flag");
        sp_string_release(first);
        sp_array_release(cli_args);

        sp_string_release(path);
        sp_string_release(payload);
        sp_string_release(key);
        sp_string_release(val);
    }
}
