//! Heap-allocated smart references (`Ref<T>`, `SharedRef<T>`, `WeakRef<T>`).
//!
//! - `SpRefHeader`: unique heap box (`Ref<T>`) with deterministic teardown on
//!   drop and deep-independence cloning on explicit `copy`.
//! - `SpSharedBlock`: single-threaded non-atomic control block (`SharedRef<T>`
//!   and `WeakRef<T>`). Uses the standard `+1` implicit weak count held
//!   collectively by all live strong references so `T` drops deterministically
//!   when `strong == 0`, while the control block remains alive until `weak == 0`
//!   so remaining `WeakRef<T>` handles observe expiry (`upgrade() -> none`).

use std::alloc::{alloc, dealloc, handle_alloc_error, Layout};
use std::ptr;

use crate::string::{sp_string_new_from_str, SpStringHeader};
use crate::type_desc::{u64_to_usize, SpTypeDesc};

/// C-ABI header for a unique heap-allocated `Ref<T>`.
#[repr(C)]
pub struct SpRefHeader {
    pub desc: *const SpTypeDesc,
}

/// C-ABI control block for non-atomic `SharedRef<T>` and `WeakRef<T>`.
#[repr(C)]
pub struct SpSharedBlock {
    pub strong: u32,
    pub weak: u32,
    pub desc: *const SpTypeDesc,
}

fn block_layout<H>(desc: &SpTypeDesc) -> (Layout, usize) {
    let header_layout = Layout::new::<H>();
    let payload_size = u64_to_usize(desc.elem_size);
    let payload_align = u64_to_usize(desc.elem_align).max(1);
    let Ok(payload_layout) = Layout::from_size_align(payload_size, payload_align) else {
        panic!("invalid smart-ref payload layout");
    };
    let Ok((combined, offset)) = header_layout.extend(payload_layout) else {
        panic!("smart-ref block layout overflow");
    };
    (combined.pad_to_align(), offset)
}

/// Allocates a unique `Ref<T>` box by moving `init_data` into heap storage.
///
/// # Safety
/// `desc` must point to a valid static `SpTypeDesc`; when `desc.elem_size > 0`,
/// `init_data` must point to an initialized value of size `desc.elem_size`
/// whose ownership transfers into the returned `SpRefHeader`.
#[no_mangle]
#[allow(clippy::cast_ptr_alignment)]
pub unsafe extern "C" fn sp_ref_init(
    desc: *const SpTypeDesc,
    init_data: *const u8,
) -> *mut SpRefHeader {
    assert!(!desc.is_null(), "sp_ref_init: null desc");
    // SAFETY: `desc` points to a valid static `SpTypeDesc`.
    let desc_ref = unsafe { &*desc };
    let payload_size = u64_to_usize(desc_ref.elem_size);
    let (layout, payload_offset) = block_layout::<SpRefHeader>(desc_ref);
    // SAFETY: `layout.size() > 0` because `SpRefHeader` is non-empty.
    let raw = unsafe { alloc(layout) };
    if raw.is_null() {
        handle_alloc_error(layout);
    }
    let hdr_ptr = raw.cast::<SpRefHeader>();
    // SAFETY: `hdr_ptr` and `raw.add(payload_offset)` are freshly allocated and aligned.
    unsafe {
        hdr_ptr.write(SpRefHeader { desc });
        if payload_size > 0 {
            assert!(!init_data.is_null(), "sp_ref_init: null init_data");
            ptr::copy_nonoverlapping(init_data, raw.add(payload_offset), payload_size);
        }
    }
    hdr_ptr
}

/// Returns the mutable payload pointer stored inside a `Ref<T>`.
///
/// # Safety
/// `ptr` must point to a live `SpRefHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_ref_data(ptr: *mut SpRefHeader) -> *mut u8 {
    assert!(!ptr.is_null(), "sp_ref_data: null ref");
    // SAFETY: `ptr` and `(*ptr).desc` are valid while the `Ref` is live.
    unsafe {
        let desc_ref = &*(*ptr).desc;
        let (_, payload_offset) = block_layout::<SpRefHeader>(desc_ref);
        ptr.cast::<u8>().add(payload_offset)
    }
}

/// Deep-copies a `Ref<T>` into an independent heap box, retaining RC fields.
///
/// # Safety
/// `ptr` must point to a live `SpRefHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_ref_copy(ptr: *const SpRefHeader) -> *mut SpRefHeader {
    assert!(!ptr.is_null(), "sp_ref_copy: null ref");
    // SAFETY: `ptr` and its `SpTypeDesc` are valid.
    unsafe {
        let desc = (*ptr).desc;
        let desc_ref = &*desc;
        let (_, payload_offset) = block_layout::<SpRefHeader>(desc_ref);
        let src_payload = ptr.cast::<u8>().add(payload_offset);
        let new_hdr = sp_ref_init(desc, src_payload);
        let dst_payload = new_hdr.cast::<u8>().add(payload_offset);
        desc_ref.retain_elem(dst_payload);
        new_hdr
    }
}

/// Drops the payload of a unique `Ref<T>` and frees its heap allocation.
///
/// # Safety
/// If non-null, `ptr` must point to a live `SpRefHeader` owned by the caller.
#[no_mangle]
pub unsafe extern "C" fn sp_ref_drop(ptr: *mut SpRefHeader) {
    if ptr.is_null() {
        return;
    }
    // SAFETY: `ptr` is uniquely owned and has a valid static `SpTypeDesc`.
    unsafe {
        let desc_ref = &*(*ptr).desc;
        let (layout, payload_offset) = block_layout::<SpRefHeader>(desc_ref);
        let payload_ptr = ptr.cast::<u8>().add(payload_offset);
        desc_ref.release_elem(payload_ptr);
        dealloc(ptr.cast::<u8>(), layout);
    }
}

/// Formats the payload stored inside a `Ref<T>` using its `SpTypeDesc`.
///
/// # Safety
/// `ptr` must point to a live `SpRefHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_ref_format(ptr: *const SpRefHeader) -> *mut SpStringHeader {
    assert!(!ptr.is_null(), "sp_ref_format: null ref");
    // SAFETY: `ptr` and its `SpTypeDesc` are valid.
    unsafe {
        let desc_ref = &*(*ptr).desc;
        let (_, payload_offset) = block_layout::<SpRefHeader>(desc_ref);
        let payload_ptr = ptr.cast::<u8>().add(payload_offset);
        if let Some(fmt_fn) = desc_ref.fmt_str_fn {
            fmt_fn(payload_ptr)
        } else {
            sp_string_new_from_str("<ref>")
        }
    }
}

/// Allocates a `SharedRef<T>` control block (`strong = 1`, `weak = 1`).
///
/// # Safety
/// `desc` must point to a valid static `SpTypeDesc`; when `desc.elem_size > 0`,
/// `init_data` must point to an initialized value whose ownership moves in.
#[no_mangle]
#[allow(clippy::cast_ptr_alignment)]
pub unsafe extern "C" fn sp_shared_init(
    desc: *const SpTypeDesc,
    init_data: *const u8,
) -> *mut SpSharedBlock {
    assert!(!desc.is_null(), "sp_shared_init: null desc");
    // SAFETY: `desc` points to a valid static `SpTypeDesc`.
    let desc_ref = unsafe { &*desc };
    let payload_size = u64_to_usize(desc_ref.elem_size);
    let (layout, payload_offset) = block_layout::<SpSharedBlock>(desc_ref);
    // SAFETY: `layout.size() > 0` because `SpSharedBlock` is non-empty.
    let raw = unsafe { alloc(layout) };
    if raw.is_null() {
        handle_alloc_error(layout);
    }
    let block_ptr = raw.cast::<SpSharedBlock>();
    // SAFETY: `block_ptr` and `raw.add(payload_offset)` are freshly allocated and aligned.
    unsafe {
        block_ptr.write(SpSharedBlock {
            strong: 1,
            weak: 1,
            desc,
        });
        if payload_size > 0 {
            assert!(!init_data.is_null(), "sp_shared_init: null init_data");
            ptr::copy_nonoverlapping(init_data, raw.add(payload_offset), payload_size);
        }
    }
    block_ptr
}

/// Promotes a unique `Ref<T>` into a `SharedRef<T>` by moving its payload.
///
/// Frees the old `SpRefHeader` allocation without running the payload's
/// destructor because payload ownership moves into the new `SpSharedBlock`.
///
/// # Safety
/// `unique_ref` must point to a live `SpRefHeader` owned by the caller.
#[no_mangle]
pub unsafe extern "C" fn sp_shared_from_ref(unique_ref: *mut SpRefHeader) -> *mut SpSharedBlock {
    assert!(!unique_ref.is_null(), "sp_shared_from_ref: null ref");
    // SAFETY: `unique_ref` is uniquely owned; payload bytes move into `SpSharedBlock`.
    unsafe {
        let desc = (*unique_ref).desc;
        let desc_ref = &*desc;
        let (ref_layout, ref_offset) = block_layout::<SpRefHeader>(desc_ref);
        let src_payload = unique_ref.cast::<u8>().add(ref_offset);
        let shared = sp_shared_init(desc, src_payload);
        dealloc(unique_ref.cast::<u8>(), ref_layout);
        shared
    }
}

/// Returns the payload pointer inside a live `SharedRef<T>` control block.
///
/// # Safety
/// `block` must point to a live `SpSharedBlock` with `strong > 0`.
#[no_mangle]
pub unsafe extern "C" fn sp_shared_data(block: *mut SpSharedBlock) -> *mut u8 {
    assert!(!block.is_null(), "sp_shared_data: null shared ref");
    // SAFETY: `block` and `(*block).desc` are valid while `strong > 0`.
    unsafe {
        let desc_ref = &*(*block).desc;
        let (_, payload_offset) = block_layout::<SpSharedBlock>(desc_ref);
        block.cast::<u8>().add(payload_offset)
    }
}

/// Increments the strong reference count of a `SharedRef<T>`.
///
/// # Safety
/// If non-null, `block` must point to a live `SpSharedBlock` with `strong > 0`.
#[no_mangle]
pub unsafe extern "C" fn sp_shared_retain(block: *mut SpSharedBlock) -> *mut SpSharedBlock {
    if block.is_null() {
        return ptr::null_mut();
    }
    // SAFETY: `block` points to a live single-threaded control block.
    unsafe {
        let blk = &mut *block;
        let Some(next) = blk.strong.checked_add(1) else {
            panic!("SharedRef strong refcount overflow");
        };
        blk.strong = next;
    }
    block
}

/// Decrements the strong count; destroys payload at 0 and frees block when weak hits 0.
///
/// # Safety
/// If non-null, `block` must point to a live `SpSharedBlock` owned by the caller.
#[no_mangle]
pub unsafe extern "C" fn sp_shared_release(block: *mut SpSharedBlock) {
    if block.is_null() {
        return;
    }
    // SAFETY: `block` is a valid control block with `strong >= 1` and `weak >= 1`.
    unsafe {
        let blk = &mut *block;
        if blk.strong > 1 {
            blk.strong -= 1;
            return;
        }
        // Set `strong = 0` before running `release_elem` so any `WeakRef::upgrade`
        // invoked from inside `T.__del__()` observes expiry, while the collective
        // `weak` count keeps the control block allocation alive until teardown finishes.
        blk.strong = 0;
        let desc_ref = &*blk.desc;
        let (_, payload_offset) = block_layout::<SpSharedBlock>(desc_ref);
        let payload_ptr = block.cast::<u8>().add(payload_offset);
        desc_ref.release_elem(payload_ptr);
        sp_weak_release(block);
    }
}

/// Creates a `WeakRef<T>` handle from a live `SharedRef<T>` (`weak += 1`).
///
/// # Safety
/// If non-null, `block` must point to a live `SpSharedBlock`.
#[no_mangle]
pub unsafe extern "C" fn sp_shared_downgrade(block: *mut SpSharedBlock) -> *mut SpSharedBlock {
    // SAFETY: forwarding to `sp_weak_retain` which checks null and increments `weak`.
    unsafe { sp_weak_retain(block) }
}

/// Increments the weak reference count of a `WeakRef<T>`.
///
/// # Safety
/// If non-null, `block` must point to a live `SpSharedBlock` with `weak > 0`.
#[no_mangle]
pub unsafe extern "C" fn sp_weak_retain(block: *mut SpSharedBlock) -> *mut SpSharedBlock {
    if block.is_null() {
        return ptr::null_mut();
    }
    // SAFETY: `block` points to a live single-threaded control block.
    unsafe {
        let blk = &mut *block;
        let Some(next) = blk.weak.checked_add(1) else {
            panic!("WeakRef refcount overflow");
        };
        blk.weak = next;
    }
    block
}

/// Decrements the weak reference count and frees the control block when it hits 0.
///
/// # Safety
/// If non-null, `block` must point to a live `SpSharedBlock` with `weak >= 1`.
#[no_mangle]
pub unsafe extern "C" fn sp_weak_release(block: *mut SpSharedBlock) {
    if block.is_null() {
        return;
    }
    // SAFETY: `block` is a live control block with a valid static `SpTypeDesc`.
    unsafe {
        let blk = &mut *block;
        if blk.weak > 1 {
            blk.weak -= 1;
            return;
        }
        let desc_ref = &*blk.desc;
        let (layout, _) = block_layout::<SpSharedBlock>(desc_ref);
        dealloc(block.cast::<u8>(), layout);
    }
}

/// Upgrades a `WeakRef<T>` to a strong `SharedRef<T>` if `strong > 0`, else null.
///
/// # Safety
/// If non-null, `block` must point to a live `SpSharedBlock` with `weak > 0`.
#[no_mangle]
pub unsafe extern "C" fn sp_weak_upgrade(block: *mut SpSharedBlock) -> *mut SpSharedBlock {
    if block.is_null() {
        return ptr::null_mut();
    }
    // SAFETY: `block` is alive while any `WeakRef` exists (`weak > 0`).
    unsafe {
        let blk = &mut *block;
        if blk.strong == 0 {
            return ptr::null_mut();
        }
        let Some(next) = blk.strong.checked_add(1) else {
            panic!("SharedRef strong refcount overflow");
        };
        blk.strong = next;
        block
    }
}

/// Formats the payload stored inside a live `SharedRef<T>`.
///
/// # Safety
/// `block` must point to a live `SpSharedBlock` with `strong > 0`.
#[no_mangle]
pub unsafe extern "C" fn sp_shared_format(block: *const SpSharedBlock) -> *mut SpStringHeader {
    assert!(!block.is_null(), "sp_shared_format: null shared ref");
    // SAFETY: `block` and its `SpTypeDesc` are valid while `strong > 0`.
    unsafe {
        let desc_ref = &*(*block).desc;
        let (_, payload_offset) = block_layout::<SpSharedBlock>(desc_ref);
        let payload_ptr = block.cast::<u8>().add(payload_offset);
        if let Some(fmt_fn) = desc_ref.fmt_str_fn {
            fmt_fn(payload_ptr)
        } else {
            sp_string_new_from_str("<shared_ref>")
        }
    }
}

/// Formats a `WeakRef<T>` handle.
///
/// # Safety
/// `_block` may be any pointer (not dereferenced).
#[no_mangle]
pub unsafe extern "C" fn sp_weak_format(_block: *const SpSharedBlock) -> *mut SpStringHeader {
    sp_string_new_from_str("<weak_ref>")
}

/// `SpTypeDesc` release callback for `Ref<T>` elements stored in containers.
///
/// # Safety
/// `slot` must point to a valid `*mut SpRefHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_td_ref_release(slot: *mut u8) {
    // SAFETY: `slot` holds a `*mut SpRefHeader`.
    unsafe {
        sp_ref_drop(slot.cast::<*mut SpRefHeader>().read_unaligned());
    }
}

/// `SpTypeDesc` format callback for `Ref<T>` elements stored in containers.
///
/// # Safety
/// `slot` must point to a valid `*const SpRefHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_td_ref_fmt(slot: *const u8) -> *mut SpStringHeader {
    // SAFETY: `slot` holds a `*const SpRefHeader`.
    unsafe { sp_ref_format(slot.cast::<*const SpRefHeader>().read_unaligned()) }
}

/// `SpTypeDesc` retain callback for `SharedRef<T>` elements stored in containers.
///
/// # Safety
/// `slot` must point to a valid `*mut SpSharedBlock`.
#[no_mangle]
pub unsafe extern "C" fn sp_td_shared_retain(slot: *mut u8) {
    // SAFETY: `slot` holds a `*mut SpSharedBlock`.
    unsafe {
        let _ = sp_shared_retain(slot.cast::<*mut SpSharedBlock>().read_unaligned());
    }
}

/// `SpTypeDesc` release callback for `SharedRef<T>` elements stored in containers.
///
/// # Safety
/// `slot` must point to a valid `*mut SpSharedBlock`.
#[no_mangle]
pub unsafe extern "C" fn sp_td_shared_release(slot: *mut u8) {
    // SAFETY: `slot` holds a `*mut SpSharedBlock`.
    unsafe {
        sp_shared_release(slot.cast::<*mut SpSharedBlock>().read_unaligned());
    }
}

/// `SpTypeDesc` format callback for `SharedRef<T>` elements stored in containers.
///
/// # Safety
/// `slot` must point to a valid `*const SpSharedBlock`.
#[no_mangle]
pub unsafe extern "C" fn sp_td_shared_fmt(slot: *const u8) -> *mut SpStringHeader {
    // SAFETY: `slot` holds a `*const SpSharedBlock`.
    unsafe { sp_shared_format(slot.cast::<*const SpSharedBlock>().read_unaligned()) }
}

/// `SpTypeDesc` retain callback for `WeakRef<T>` elements stored in containers.
///
/// # Safety
/// `slot` must point to a valid `*mut SpSharedBlock`.
#[no_mangle]
pub unsafe extern "C" fn sp_td_weak_retain(slot: *mut u8) {
    // SAFETY: `slot` holds a `*mut SpSharedBlock`.
    unsafe {
        let _ = sp_weak_retain(slot.cast::<*mut SpSharedBlock>().read_unaligned());
    }
}

/// `SpTypeDesc` release callback for `WeakRef<T>` elements stored in containers.
///
/// # Safety
/// `slot` must point to a valid `*mut SpSharedBlock`.
#[no_mangle]
pub unsafe extern "C" fn sp_td_weak_release(slot: *mut u8) {
    // SAFETY: `slot` holds a `*mut SpSharedBlock`.
    unsafe {
        sp_weak_release(slot.cast::<*mut SpSharedBlock>().read_unaligned());
    }
}

/// `SpTypeDesc` format callback for `WeakRef<T>` elements stored in containers.
///
/// # Safety
/// `slot` may be any pointer (not dereferenced).
#[no_mangle]
pub unsafe extern "C" fn sp_td_weak_fmt(_slot: *const u8) -> *mut SpStringHeader {
    sp_string_new_from_str("<weak_ref>")
}

#[cfg(test)]
#[path = "refs_test.rs"]
mod tests;
