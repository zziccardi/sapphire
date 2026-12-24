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
    pub refcount: u64,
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

#[allow(clippy::cast_ptr_alignment)]
unsafe fn closure_env_alloc_checked(
    desc: *const SpTypeDesc,
    init_data: *const u8,
) -> *mut SpClosureEnvHeader {
    // SAFETY: caller guarantees `desc` is either null or points to a valid static `SpTypeDesc`.
    let Some(desc_ref) = (unsafe { desc.as_ref() }) else {
        panic!("sp_closure_env_alloc: null desc");
    };
    let payload_size = u64_to_usize(desc_ref.elem_size);
    // Only skip allocating an environment when both size is 0 AND there is no
    // destructor; a zero-sized capture with a custom `__del__` still needs drop.
    if payload_size == 0 && desc_ref.release_fn.is_none() {
        return ptr::null_mut();
    }
    if payload_size > 0 {
        assert!(!init_data.is_null(), "sp_closure_env_alloc: null init_data");
    }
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
        if payload_size > 0 {
            ptr::copy_nonoverlapping(init_data, raw.add(payload_offset), payload_size);
        }
    }
    header_ptr
}

/// Allocates an RC closure environment initialized by moving `init_data` in.
///
/// Returns null when `desc.elem_size == 0` and `desc.release_fn.is_none()` (captureless closure).
///
/// # Safety
/// `desc` must be a valid static `SpTypeDesc`; when `elem_size > 0`, `init_data`
/// must point to an initialized value of size `desc.elem_size` whose ownership
/// moves into the allocated environment.
#[no_mangle]
pub unsafe extern "C" fn sp_closure_env_alloc(
    desc: *const SpTypeDesc,
    init_data: *const u8,
) -> *mut SpClosureEnvHeader {
    // SAFETY: forwards caller's preconditions directly to `closure_env_alloc_checked`.
    unsafe { closure_env_alloc_checked(desc, init_data) }
}

/// Returns the payload data pointer inside a closure environment, or null.
///
/// # Safety
/// If non-null, `env` must point to a live `SpClosureEnvHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_closure_env_data(env: *mut SpClosureEnvHeader) -> *mut u8 {
    // SAFETY: caller guarantees `env` is either null or points to a live `SpClosureEnvHeader`.
    let Some(hdr) = (unsafe { env.as_ref() }) else {
        return ptr::null_mut();
    };
    // SAFETY: `hdr.desc` points to a valid static `SpTypeDesc`.
    let Some(desc_ref) = (unsafe { hdr.desc.as_ref() }) else {
        panic!("sp_closure_env_data: null type descriptor");
    };
    let (_, payload_offset) = env_block_layout(desc_ref);
    // SAFETY: `payload_offset` lies within the allocated `[SpClosureEnvHeader | payload]` block.
    unsafe { env.cast::<u8>().add(payload_offset) }
}

/// Increments the reference count of a heap closure environment (no-op on null).
///
/// # Safety
/// If non-null, `env` must point to a live `SpClosureEnvHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_closure_env_retain(env: *mut SpClosureEnvHeader) {
    // SAFETY: caller guarantees `env` is either null or points to a live single-threaded RC header.
    let Some(hdr) = (unsafe { env.as_mut() }) else {
        return;
    };
    assert!(hdr.refcount > 0, "sp_closure_env_retain: dead environment");
    let Some(next) = hdr.refcount.checked_add(1) else {
        panic!("closure environment refcount overflow");
    };
    hdr.refcount = next;
}

/// Decrements the reference count of a closure environment and drops it at 0.
///
/// # Safety
/// If non-null, `env` must point to a live `SpClosureEnvHeader` owned by the caller.
#[no_mangle]
pub unsafe extern "C" fn sp_closure_env_release(env: *mut SpClosureEnvHeader) {
    // SAFETY: caller guarantees `env` is either null or a live `SpClosureEnvHeader`.
    let Some(hdr) = (unsafe { env.as_mut() }) else {
        return;
    };
    assert!(
        hdr.refcount > 0,
        "sp_closure_env_release: double-free on zero refcount"
    );
    if hdr.refcount > 1 {
        hdr.refcount -= 1;
        return;
    }
    hdr.refcount = 0;
    let desc = hdr.desc;
    // SAFETY: `desc` points to a valid static `SpTypeDesc` and `env` has refcount 1.
    unsafe {
        let Some(desc_ref) = desc.as_ref() else {
            panic!("sp_closure_env_release: null type descriptor");
        };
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
pub unsafe extern "C" fn sp_td_closure_retain(ptr: *const u8) {
    if ptr.is_null() {
        return;
    }
    // SAFETY: `ptr` is non-null and points to a valid `SpClosureValue`.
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
    if ptr.is_null() {
        return;
    }
    // SAFETY: `ptr` is non-null and points to a valid `SpClosureValue`.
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
