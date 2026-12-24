//! Native `std.os` runtime entry points (process args, environment, exit).

use std::ffi::{c_char, c_int, CStr};
use std::ptr;
use std::sync::Mutex;

use crate::array::{sp_array_from_raw, SpArrayHeader};
use crate::panic::panic_with_str;
use crate::string::{sp_string_as_str, sp_string_new_from_str, SpStringHeader};
use crate::type_desc::{usize_to_u64, SP_STRING_TYPE_DESC};

static PROCESS_ARGS: Mutex<Option<Vec<String>>> = Mutex::new(None);

/// Captures `argc`/`argv` from C `main` so `std.os.args()` returns them.
///
/// # Safety
/// When `arg_count > 0`, `arg_values` must point to at least `arg_count` valid
/// NUL-terminated C string pointers.
#[no_mangle]
pub unsafe extern "C" fn sp_os_set_args(arg_count: c_int, arg_values: *const *const c_char) {
    let mut collected = Vec::new();
    if arg_count > 0 && !arg_values.is_null() {
        let count = usize::try_from(arg_count).unwrap_or(0);
        for index in 0..count {
            // SAFETY: Caller guarantees `arg_values` has `arg_count` valid entries.
            let arg_ptr = unsafe { *arg_values.add(index) };
            if arg_ptr.is_null() {
                collected.push(String::new());
            } else {
                // SAFETY: Each non-null entry is a NUL-terminated C string.
                let text = unsafe { CStr::from_ptr(arg_ptr) }
                    .to_string_lossy()
                    .into_owned();
                collected.push(text);
            }
        }
    }
    if let Ok(mut guard) = PROCESS_ARGS.lock() {
        *guard = Some(collected);
    }
}

/// Returns a freshly allocated `Array<String>` of command-line arguments.
#[no_mangle]
pub extern "C" fn sp_os_args() -> *mut SpArrayHeader {
    let raw_args = PROCESS_ARGS
        .lock()
        .ok()
        .and_then(|guard| guard.clone())
        .unwrap_or_else(|| {
            std::env::args_os()
                .map(|arg| arg.to_string_lossy().into_owned())
                .collect()
        });
    let mut handles: Vec<*mut SpStringHeader> = raw_args
        .iter()
        .map(|arg| sp_string_new_from_str(arg))
        .collect();
    let count = usize_to_u64(handles.len());
    // SAFETY: `handles` holds `count` freshly owned `*mut SpStringHeader` pointers
    // matching `SP_STRING_TYPE_DESC`; ownership transfers (`retain_elements=false`).
    unsafe {
        sp_array_from_raw(
            &raw const SP_STRING_TYPE_DESC,
            handles.as_mut_ptr().cast::<u8>(),
            count,
            false,
        )
    }
}

/// Looks up environment variable `name`, returning null when unset or invalid.
///
/// # Safety
/// `name` must be a valid non-null `*const SpStringHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_os_get_env(name: *const SpStringHeader) -> *mut SpStringHeader {
    // SAFETY: Caller guarantees `name` is a valid `SpStringHeader`.
    let key = unsafe { sp_string_as_str(name) };
    if key.is_empty() || key.contains('=') || key.contains('\0') {
        return ptr::null_mut();
    }
    match std::env::var_os(key) {
        Some(value) => sp_string_new_from_str(&value.to_string_lossy()),
        None => ptr::null_mut(),
    }
}

/// Sets environment variable `name = value`, panicking on invalid keys/NULs.
///
/// # Safety
/// `name` and `value` must be valid non-null `*const SpStringHeader` pointers.
/// Sapphire native binaries are single-threaded; callers must not invoke this
/// concurrently with other environment reads or writes.
#[no_mangle]
pub unsafe extern "C" fn sp_os_set_env(name: *const SpStringHeader, value: *const SpStringHeader) {
    // SAFETY: Caller guarantees both pointers are valid `SpStringHeader` instances.
    let (key, val) = unsafe { (sp_string_as_str(name), sp_string_as_str(value)) };
    if key.is_empty() || key.contains('=') || key.contains('\0') {
        panic_with_str("os.set_env: invalid environment variable name");
    }
    if val.contains('\0') {
        panic_with_str("os.set_env: environment variable value must not contain NUL");
    }
    std::env::set_var(key, val);
}

/// Exits the process immediately with `code`.
#[no_mangle]
pub extern "C" fn sp_os_exit(code: i64) -> ! {
    // Clamp to `i32` range so non-zero 64-bit exit codes (e.g. `1 << 32`)
    // never truncate to 0 and falsely signal success.
    #[allow(clippy::cast_possible_truncation)]
    let exit_code = code.clamp(i64::from(i32::MIN), i64::from(i32::MAX)) as i32;
    std::process::exit(exit_code);
}
