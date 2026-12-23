//! Native `std.fs` runtime entry points preserving raw UTF-8/CRLF bytes.

use std::fs;
use std::path::Path;
use std::ptr;

use crate::string::{sp_string_as_str, sp_string_new_from_str, SpStringHeader};

/// Reads a UTF-8 file verbatim (preserving `\r\n`), returning null on error.
///
/// # Safety
/// `path` must be a valid non-null `*const SpStringHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_fs_read_file(path: *const SpStringHeader) -> *mut SpStringHeader {
    // SAFETY: Caller guarantees `path` is a valid `SpStringHeader`.
    let path_str = unsafe { sp_string_as_str(path) };
    if path_str.contains('\0') {
        return ptr::null_mut();
    }
    match fs::read_to_string(path_str) {
        Ok(content) => sp_string_new_from_str(&content),
        Err(_) => ptr::null_mut(),
    }
}

/// Writes UTF-8 bytes verbatim to `path`, returning `true` on success.
///
/// # Safety
/// `path` and `content` must be valid non-null `*const SpStringHeader` pointers.
#[no_mangle]
pub unsafe extern "C" fn sp_fs_write_file(
    path: *const SpStringHeader,
    content: *const SpStringHeader,
) -> bool {
    // SAFETY: Caller guarantees both pointers are valid `SpStringHeader` instances.
    let (path_str, content_str) = unsafe { (sp_string_as_str(path), sp_string_as_str(content)) };
    if path_str.contains('\0') {
        return false;
    }
    fs::write(path_str, content_str.as_bytes()).is_ok()
}

/// Removes the file at `path`, returning `true` on success.
///
/// # Safety
/// `path` must be a valid non-null `*const SpStringHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_fs_remove_file(path: *const SpStringHeader) -> bool {
    // SAFETY: Caller guarantees `path` is a valid `SpStringHeader`.
    let path_str = unsafe { sp_string_as_str(path) };
    if path_str.contains('\0') {
        return false;
    }
    fs::remove_file(path_str).is_ok()
}

/// Returns `true` if the path exists on the filesystem.
///
/// # Safety
/// `path` must be a valid non-null `*const SpStringHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_fs_exists(path: *const SpStringHeader) -> bool {
    // SAFETY: Caller guarantees `path` is a valid `SpStringHeader`.
    let path_str = unsafe { sp_string_as_str(path) };
    if path_str.contains('\0') {
        return false;
    }
    Path::new(path_str).exists()
}
