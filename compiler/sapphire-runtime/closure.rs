//! Reference-counted heap environments for Sapphire fat closures `{ fn_ptr, env_ptr }`.
//!
//! Captureless closures use a null `env_ptr` with zero heap allocation.
//! Capturing closures allocate a single contiguous `[SpClosureEnvHeader | payload]`
//! block whose `SpTypeDesc` automatically releases captured RC values (`String`,
//! `[T]`, `[K: V]`, nested closures, `SharedRef<T>`) when the final reference drops.

use std::alloc::{alloc, dealloc, handle_alloc_error, Layout};
use std::ptr;

use crate::string::{sp_string_new_from_str, SpStringHeader};
use crate::type_desc::{u64_to_usize, SpTypeDesc};

/// C-ABI header preceding a heap-allocated closure capture environment.
#[repr(C)]
pub struct SpClosureEnvHeader {
    pub refcount: u32,
    pub desc: *const SpTypeDesc,
}

/// Fat closure value layout `{ fn_ptr, env_ptr }` matching LLVM `{ ptr, ptr }`.
#[repr(C)]
#[derive(Clone, Copy)]
pub struct SpClosureValue {
    pub fn_ptr: *const u8,
    pub env_ptr: *mut SpClosureEnvHeader,
}

fn env_block_layout(desc: &SpTypeDesc) -> (Layout, usize) {
    let header_layout = Layout::new::<SpClosureEnvHeader>();
    let payload_size = u64_to_usize(desc.elem_size);
    let payload_align = u64_to_usize(desc.elem_align).max(1);
    let Ok(payload_layout) = Layout::from_size_align(payload_size, payload_align) else {
        panic!("invalid closure env layout");
    };
    let Ok((combined, offset)) = header_layout.extend(payload_layout) else {
        panic!("closure env layout overflow");
    };
    (combined.pad_to_align(), offset)
}

/// Allocates an RC closure environment initialized by moving `init_data` in.
///
/// Returns null when `desc.elem_size == 0` (captureless closure).
///
/// # Safety
/// `desc` must be a valid static `SpTypeDesc`; when `elem_size > 0`, `init_data`
/// must point to an initialized value of size `desc.elem_size` whose ownership
/// moves into the allocated environment.
#[no_mangle]
#[allow(clippy::cast_ptr_alignment)]
pub unsafe extern "C" fn sp_closure_env_alloc(
    desc: *const SpTypeDesc,
    init_data: *const u8,
) -> *mut SpClosureEnvHeader {
    assert!(!desc.is_null(), "sp_closure_env_alloc: null desc");
    // SAFETY: `desc` points to a valid static `SpTypeDesc`.
    let desc_ref = unsafe { &*desc };
    let payload_size = u64_to_usize(desc_ref.elem_size);
    if payload_size == 0 {
        return ptr::null_mut();
    }
    assert!(!init_data.is_null(), "sp_closure_env_alloc: null init_data");
    let (layout, payload_offset) = env_block_layout(desc_ref);
    // SAFETY: `layout.size() > 0` because `SpClosureEnvHeader` is non-empty.
    let raw = unsafe { alloc(layout) };
    if raw.is_null() {
        handle_alloc_error(layout);
    }
    let header_ptr = raw.cast::<SpClosureEnvHeader>();
    // SAFETY: `header_ptr` is aligned and writable for `SpClosureEnvHeader`,
    // and `raw.add(payload_offset)` is writable for `payload_size` bytes.
    unsafe {
        header_ptr.write(SpClosureEnvHeader { refcount: 1, desc });
        ptr::copy_nonoverlapping(init_data, raw.add(payload_offset), payload_size);
    }
    header_ptr
}

/// Returns the payload data pointer inside a closure environment, or null.
///
/// # Safety
/// If non-null, `env` must point to a live `SpClosureEnvHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_closure_env_data(env: *mut SpClosureEnvHeader) -> *mut u8 {
    if env.is_null() {
        return ptr::null_mut();
    }
    // SAFETY: `env` and `(*env).desc` are valid while the closure is live.
    unsafe {
        let desc_ref = &*(*env).desc;
        let (_, payload_offset) = env_block_layout(desc_ref);
        env.cast::<u8>().add(payload_offset)
    }
}

/// Increments the reference count of a heap closure environment (no-op on null).
///
/// # Safety
/// If non-null, `env` must point to a live `SpClosureEnvHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_closure_env_retain(env: *mut SpClosureEnvHeader) {
    if env.is_null() {
        return;
    }
    // SAFETY: `env` points to a live single-threaded RC header.
    unsafe {
        let hdr = &mut *env;
        let Some(next) = hdr.refcount.checked_add(1) else {
            panic!("closure environment refcount overflow");
        };
        hdr.refcount = next;
    }
}

/// Decrements the reference count of a closure environment and drops it at 0.
///
/// # Safety
/// If non-null, `env` must point to a live `SpClosureEnvHeader` owned by the caller.
#[no_mangle]
pub unsafe extern "C" fn sp_closure_env_release(env: *mut SpClosureEnvHeader) {
    if env.is_null() {
        return;
    }
    // SAFETY: `env` is a live `SpClosureEnvHeader` with a valid static `desc`.
    unsafe {
        let hdr = &mut *env;
        if hdr.refcount > 1 {
            hdr.refcount -= 1;
            return;
        }
        let desc_ref = &*hdr.desc;
        let (layout, payload_offset) = env_block_layout(desc_ref);
        let payload_ptr = env.cast::<u8>().add(payload_offset);
        desc_ref.release_elem(payload_ptr);
        dealloc(env.cast::<u8>(), layout);
    }
}

/// `SpTypeDesc` retain callback for fat closure values `{ fn_ptr, env_ptr }`.
///
/// # Safety
/// `ptr` must point to a valid initialized `SpClosureValue`.
#[no_mangle]
pub unsafe extern "C" fn sp_td_closure_retain(ptr: *mut u8) {
    // SAFETY: `ptr` points to a valid `SpClosureValue`.
    unsafe {
        let closure = ptr.cast::<SpClosureValue>().read_unaligned();
        sp_closure_env_retain(closure.env_ptr);
    }
}

/// `SpTypeDesc` release callback for fat closure values `{ fn_ptr, env_ptr }`.
///
/// # Safety
/// `ptr` must point to a valid initialized `SpClosureValue`.
#[no_mangle]
pub unsafe extern "C" fn sp_td_closure_release(ptr: *mut u8) {
    // SAFETY: `ptr` points to a valid `SpClosureValue`.
    unsafe {
        let closure = ptr.cast::<SpClosureValue>().read_unaligned();
        sp_closure_env_release(closure.env_ptr);
    }
}

/// `SpTypeDesc` formatting callback for closure values.
///
/// # Safety
/// `ptr` may be any pointer (not dereferenced).
#[no_mangle]
pub unsafe extern "C" fn sp_td_closure_fmt(_ptr: *const u8) -> *mut SpStringHeader {
    sp_string_new_from_str("<closure>")
}

#[cfg(test)]
#[path = "closure_test.rs"]
mod tests;
