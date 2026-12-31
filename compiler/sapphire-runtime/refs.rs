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

use crate::panic::panic_with_str;
use crate::string::{sp_string_new_from_str, SpStringHeader};
use crate::type_desc::{header_payload_layout, u64_to_usize, SpTypeDesc};

/// C-ABI header for a unique heap-allocated `Ref<T>`.
#[repr(C)]
pub struct SpRefHeader {
    pub desc: *const SpTypeDesc,
}

/// C-ABI control block for non-atomic `SharedRef<T>` and `WeakRef<T>`.
#[repr(C)]
pub struct SpSharedBlock {
    pub strong: u64,
    pub weak: u64,
    pub desc: *const SpTypeDesc,
}

fn block_layout<H>(desc: &SpTypeDesc) -> (Layout, usize) {
    header_payload_layout::<H>(desc.elem_size, desc.elem_align, "smart-ref")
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
    // SAFETY: caller guarantees `desc` is either null or points to a valid static `SpTypeDesc`.
    let Some(desc_ref) = (unsafe { desc.as_ref() }) else {
        panic_with_str("sp_ref_init: null desc");
    };
    let payload_size = u64_to_usize(desc_ref.elem_size);
    if payload_size > 0 && init_data.is_null() {
        panic_with_str("sp_ref_init: null init_data");
    }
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
    // SAFETY: caller guarantees `ptr` is either null or points to a live `SpRefHeader`.
    let Some(hdr) = (unsafe { ptr.as_ref() }) else {
        panic_with_str("sp_ref_data: null ref");
    };
    // SAFETY: `hdr.desc` points to a valid static `SpTypeDesc`.
    let Some(desc_ref) = (unsafe { hdr.desc.as_ref() }) else {
        panic_with_str("sp_ref_data: null type descriptor");
    };
    let (_, payload_offset) = block_layout::<SpRefHeader>(desc_ref);
    // SAFETY: `payload_offset` lies within the allocated `[SpRefHeader | payload]` block.
    unsafe { ptr.cast::<u8>().add(payload_offset) }
}

/// Deep-copies a `Ref<T>` into an independent heap box, retaining RC fields.
///
/// # Safety
/// `ptr` must point to a live `SpRefHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_ref_copy(ptr: *const SpRefHeader) -> *mut SpRefHeader {
    // SAFETY: caller guarantees `ptr` is either null or points to a live `SpRefHeader`.
    let Some(hdr) = (unsafe { ptr.as_ref() }) else {
        panic_with_str("sp_ref_copy: null ref");
    };
    let desc = hdr.desc;
    // SAFETY: `desc` points to a valid static `SpTypeDesc`.
    let Some(desc_ref) = (unsafe { desc.as_ref() }) else {
        panic_with_str("sp_ref_copy: null type descriptor");
    };
    let (_, payload_offset) = block_layout::<SpRefHeader>(desc_ref);
    // SAFETY: `src_payload` and `dst_payload` point to initialized payloads of `desc_ref`.
    unsafe {
        let src_payload = ptr.cast::<u8>().add(payload_offset);
        let new_hdr = sp_ref_init(desc, src_payload);
        let dst_payload = new_hdr.cast::<u8>().add(payload_offset);
        desc_ref.retain_elem(dst_payload);
        new_hdr
    }
}

/// Deep-copies a unique `Ref<T>` using a compiler-generated element copy thunk
/// so nested `Ref<U>` fields and custom `__copy__()` hooks are cloned deeply.
///
/// # Safety
/// `ptr` must point to a live `SpRefHeader`; when `copy_fn` is `Some`, it must
/// initialize `dst` from `src` for `(*ptr).desc`.
#[no_mangle]
#[allow(clippy::cast_ptr_alignment)]
pub unsafe extern "C" fn sp_ref_deep_copy(
    ptr: *const SpRefHeader,
    copy_fn: Option<unsafe extern "C" fn(*const u8, *mut u8)>,
) -> *mut SpRefHeader {
    let Some(copy_elem) = copy_fn else {
        // SAFETY: delegated to `sp_ref_copy` with identical precondition.
        return unsafe { sp_ref_copy(ptr) };
    };
    // SAFETY: caller guarantees `ptr` points to a live `SpRefHeader`.
    let Some(hdr) = (unsafe { ptr.as_ref() }) else {
        panic_with_str("sp_ref_deep_copy: null ref");
    };
    let desc = hdr.desc;
    // SAFETY: `desc` points to a valid static `SpTypeDesc`.
    let Some(desc_ref) = (unsafe { desc.as_ref() }) else {
        panic_with_str("sp_ref_deep_copy: null type descriptor");
    };
    let (layout, payload_offset) = block_layout::<SpRefHeader>(desc_ref);
    // SAFETY: `layout` has non-zero size (`SpRefHeader` holds a pointer).
    let raw = unsafe { alloc(layout) };
    if raw.is_null() {
        handle_alloc_error(layout);
    }
    let new_hdr = raw.cast::<SpRefHeader>();
    // SAFETY: `new_hdr` is freshly allocated and `payload_offset` is in bounds.
    unsafe {
        (*new_hdr).desc = desc;
        let src_payload = ptr.cast::<u8>().add(payload_offset);
        let dst_payload = raw.add(payload_offset);
        copy_elem(src_payload, dst_payload);
    }
    new_hdr
}

/// Drops the payload of a unique `Ref<T>` and frees its heap allocation.
///
/// # Safety
/// If non-null, `ptr` must point to a live `SpRefHeader` owned by the caller.
#[no_mangle]
pub unsafe extern "C" fn sp_ref_drop(ptr: *mut SpRefHeader) {
    // SAFETY: caller guarantees `ptr` is either null or uniquely owned.
    let Some(hdr) = (unsafe { ptr.as_ref() }) else {
        return;
    };
    let desc = hdr.desc;
    // SAFETY: `desc` points to a valid static `SpTypeDesc`.
    unsafe {
        let Some(desc_ref) = desc.as_ref() else {
            panic_with_str("sp_ref_drop: null type descriptor");
        };
        let (layout, payload_offset) = block_layout::<SpRefHeader>(desc_ref);
        let payload_ptr = ptr.cast::<u8>().add(payload_offset);
        desc_ref.release_elem(payload_ptr);
        dealloc(ptr.cast::<u8>(), layout);
    }
}

/// Rust-ABI helper for [`sp_ref_format`] so unit tests can assert null checks.
///
/// # Safety
/// Same preconditions as [`sp_ref_format`].
unsafe fn ref_format_checked(ptr: *const SpRefHeader) -> *mut SpStringHeader {
    // SAFETY: caller guarantees `ptr` is either null or points to a live `SpRefHeader`.
    let Some(hdr) = (unsafe { ptr.as_ref() }) else {
        panic_with_str("sp_ref_format: null ref");
    };
    // SAFETY: `hdr.desc` points to a valid static `SpTypeDesc`.
    let Some(desc_ref) = (unsafe { hdr.desc.as_ref() }) else {
        panic_with_str("sp_ref_format: null type descriptor");
    };
    let (_, payload_offset) = block_layout::<SpRefHeader>(desc_ref);
    // SAFETY: `payload_ptr` points to the initialized payload inside `ptr`.
    unsafe {
        let payload_ptr = ptr.cast::<u8>().add(payload_offset);
        if let Some(fmt_fn) = desc_ref.fmt_str_fn {
            fmt_fn(payload_ptr)
        } else {
            sp_string_new_from_str("<ref>")
        }
    }
}

/// Formats the payload stored inside a `Ref<T>` using its `SpTypeDesc`.
///
/// # Safety
/// `ptr` must point to a live `SpRefHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_ref_format(ptr: *const SpRefHeader) -> *mut SpStringHeader {
    // SAFETY: forwards caller's preconditions directly to `ref_format_checked`.
    unsafe { ref_format_checked(ptr) }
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
    // SAFETY: caller guarantees `desc` is either null or points to a valid static `SpTypeDesc`.
    let Some(desc_ref) = (unsafe { desc.as_ref() }) else {
        panic_with_str("sp_shared_init: null desc");
    };
    let payload_size = u64_to_usize(desc_ref.elem_size);
    if payload_size > 0 && init_data.is_null() {
        panic_with_str("sp_shared_init: null init_data");
    }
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
    // SAFETY: caller guarantees `unique_ref` is either null or uniquely owned.
    let Some(hdr) = (unsafe { unique_ref.as_ref() }) else {
        panic_with_str("sp_shared_from_ref: null ref");
    };
    let desc = hdr.desc;
    // SAFETY: `desc` points to a valid static `SpTypeDesc`.
    unsafe {
        let Some(desc_ref) = desc.as_ref() else {
            panic_with_str("sp_shared_from_ref: null type descriptor");
        };
        let (ref_layout, ref_offset) = block_layout::<SpRefHeader>(desc_ref);
        let src_payload = unique_ref.cast::<u8>().add(ref_offset);
        let shared = sp_shared_init(desc, src_payload);
        dealloc(unique_ref.cast::<u8>(), ref_layout);
        shared
    }
}

/// Rust-ABI helper for [`sp_shared_data`] so unit tests can assert null/expiry checks.
///
/// # Safety
/// Same preconditions as [`sp_shared_data`].
unsafe fn shared_data_checked(block: *mut SpSharedBlock) -> *mut u8 {
    // SAFETY: caller guarantees `block` is either null or points to a live `SpSharedBlock`.
    let Some(blk) = (unsafe { block.as_ref() }) else {
        panic_with_str("sp_shared_data: null shared ref");
    };
    if blk.strong == 0 {
        panic_with_str("sp_shared_data: expired shared ref");
    }
    // SAFETY: `blk.desc` points to a valid static `SpTypeDesc`.
    let Some(desc_ref) = (unsafe { blk.desc.as_ref() }) else {
        panic_with_str("sp_shared_data: null type descriptor");
    };
    let (_, payload_offset) = block_layout::<SpSharedBlock>(desc_ref);
    // SAFETY: `payload_offset` lies within the allocated `[SpSharedBlock | payload]` block.
    unsafe { block.cast::<u8>().add(payload_offset) }
}

/// Returns the payload pointer inside a live `SharedRef<T>` control block.
///
/// # Safety
/// `block` must point to a live `SpSharedBlock` with `strong > 0`.
#[no_mangle]
pub unsafe extern "C" fn sp_shared_data(block: *mut SpSharedBlock) -> *mut u8 {
    // SAFETY: forwards caller's preconditions directly to `shared_data_checked`.
    unsafe { shared_data_checked(block) }
}

/// Increments the strong reference count of a `SharedRef<T>`.
///
/// # Safety
/// If non-null, `block` must point to a live `SpSharedBlock` with `strong > 0`.
#[no_mangle]
pub unsafe extern "C" fn sp_shared_retain(block: *mut SpSharedBlock) -> *mut SpSharedBlock {
    // SAFETY: caller guarantees `block` is either null or a live single-threaded control block.
    let Some(blk) = (unsafe { block.as_mut() }) else {
        return ptr::null_mut();
    };
    if blk.strong == 0 {
        panic_with_str("sp_shared_retain: cannot retain expired SharedRef");
    }
    let Some(next) = blk.strong.checked_add(1) else {
        panic_with_str("SharedRef strong refcount overflow");
    };
    blk.strong = next;
    block
}

/// Decrements the strong count; destroys payload at 0 and frees block when weak hits 0.
///
/// # Safety
/// If non-null, `block` must point to a live `SpSharedBlock` owned by the caller.
#[no_mangle]
pub unsafe extern "C" fn sp_shared_release(block: *mut SpSharedBlock) {
    // SAFETY: caller guarantees `block` is either null or a valid control block with `strong >= 1`.
    let Some(blk) = (unsafe { block.as_mut() }) else {
        return;
    };
    if blk.strong == 0 {
        panic_with_str("sp_shared_release: double-free on zero strong count");
    }
    if blk.strong > 1 {
        blk.strong -= 1;
        return;
    }
    // Set `strong = 0` before running `release_elem` so any `WeakRef::upgrade`
    // invoked from inside `T.__del__()` observes expiry, while the collective
    // `weak` count keeps the control block allocation alive until teardown finishes.
    blk.strong = 0;
    let desc = blk.desc;
    // SAFETY: `desc` points to a valid static `SpTypeDesc` and `weak >= 1`.
    unsafe {
        let Some(desc_ref) = desc.as_ref() else {
            panic_with_str("sp_shared_release: null type descriptor");
        };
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
    // SAFETY: caller guarantees `block` is either null or a live single-threaded control block.
    let Some(blk) = (unsafe { block.as_mut() }) else {
        return ptr::null_mut();
    };
    if blk.weak == 0 {
        panic_with_str("sp_weak_retain: dead control block");
    }
    let Some(next) = blk.weak.checked_add(1) else {
        panic_with_str("WeakRef refcount overflow");
    };
    blk.weak = next;
    block
}

/// Decrements the weak reference count and frees the control block when it hits 0.
///
/// # Safety
/// If non-null, `block` must point to a live `SpSharedBlock` with `weak >= 1`.
#[no_mangle]
pub unsafe extern "C" fn sp_weak_release(block: *mut SpSharedBlock) {
    // SAFETY: caller guarantees `block` is either null or a live control block.
    let Some(blk) = (unsafe { block.as_mut() }) else {
        return;
    };
    if blk.weak == 0 {
        panic_with_str("sp_weak_release: double-free on zero weak count");
    }
    if blk.weak > 1 {
        blk.weak -= 1;
        return;
    }
    blk.weak = 0;
    let desc = blk.desc;
    // SAFETY: `desc` points to a valid static `SpTypeDesc` and `weak == 1`.
    unsafe {
        let Some(desc_ref) = desc.as_ref() else {
            panic_with_str("sp_weak_release: null type descriptor");
        };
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
    // SAFETY: `block` is alive while any `WeakRef` exists (`weak > 0`).
    let Some(blk) = (unsafe { block.as_mut() }) else {
        return ptr::null_mut();
    };
    if blk.strong == 0 {
        return ptr::null_mut();
    }
    let Some(next) = blk.strong.checked_add(1) else {
        panic_with_str("SharedRef strong refcount overflow");
    };
    blk.strong = next;
    block
}

/// Rust-ABI helper for [`sp_shared_format`] so unit tests can assert null/expiry checks.
///
/// # Safety
/// Same preconditions as [`sp_shared_format`].
unsafe fn shared_format_checked(block: *const SpSharedBlock) -> *mut SpStringHeader {
    // SAFETY: caller guarantees `block` is either null or points to a live `SpSharedBlock`.
    let Some(blk) = (unsafe { block.as_ref() }) else {
        panic_with_str("sp_shared_format: null shared ref");
    };
    if blk.strong == 0 {
        panic_with_str("sp_shared_format: expired shared ref");
    }
    // SAFETY: `blk.desc` points to a valid static `SpTypeDesc`.
    let Some(desc_ref) = (unsafe { blk.desc.as_ref() }) else {
        panic_with_str("sp_shared_format: null type descriptor");
    };
    let (_, payload_offset) = block_layout::<SpSharedBlock>(desc_ref);
    // SAFETY: `payload_ptr` points to the live payload while `blk.strong > 0`.
    unsafe {
        let payload_ptr = block.cast::<u8>().add(payload_offset);
        if let Some(fmt_fn) = desc_ref.fmt_str_fn {
            fmt_fn(payload_ptr)
        } else {
            sp_string_new_from_str("<shared_ref>")
        }
    }
}

/// Formats the payload stored inside a live `SharedRef<T>`.
///
/// # Safety
/// `block` must point to a live `SpSharedBlock` with `strong > 0`.
#[no_mangle]
pub unsafe extern "C" fn sp_shared_format(block: *const SpSharedBlock) -> *mut SpStringHeader {
    // SAFETY: forwards caller's preconditions directly to `shared_format_checked`.
    unsafe { shared_format_checked(block) }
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
    if slot.is_null() {
        return;
    }
    // SAFETY: `slot` is non-null and holds a `*mut SpRefHeader`.
    unsafe {
        sp_ref_drop(slot.cast::<*mut SpRefHeader>().read_unaligned());
    }
}

/// Rust-ABI helper for [`sp_td_ref_fmt`] so unit tests can assert null checks.
///
/// # Safety
/// Same preconditions as [`sp_td_ref_fmt`].
unsafe fn td_ref_fmt_checked(slot: *const u8) -> *mut SpStringHeader {
    let Some(slot_nn) = ptr::NonNull::new(slot.cast_mut()) else {
        panic_with_str("sp_td_ref_fmt: null slot");
    };
    // SAFETY: `slot_nn` is non-null and holds a `*const SpRefHeader`.
    unsafe { sp_ref_format(slot_nn.cast::<*const SpRefHeader>().read_unaligned()) }
}

/// `SpTypeDesc` format callback for `Ref<T>` elements stored in containers.
///
/// # Safety
/// `slot` must point to a valid `*const SpRefHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_td_ref_fmt(slot: *const u8) -> *mut SpStringHeader {
    // SAFETY: Delegated to `td_ref_fmt_checked` with identical preconditions.
    unsafe { td_ref_fmt_checked(slot) }
}

/// `SpTypeDesc` retain callback for `SharedRef<T>` elements stored in containers.
///
/// # Safety
/// `slot` must point to a valid `*mut SpSharedBlock`.
#[no_mangle]
pub unsafe extern "C" fn sp_td_shared_retain(slot: *const u8) {
    if slot.is_null() {
        return;
    }
    // SAFETY: `slot` is non-null and holds a `*mut SpSharedBlock`.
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
    if slot.is_null() {
        return;
    }
    // SAFETY: `slot` is non-null and holds a `*mut SpSharedBlock`.
    unsafe {
        sp_shared_release(slot.cast::<*mut SpSharedBlock>().read_unaligned());
    }
}

/// Rust-ABI helper for [`sp_td_shared_fmt`] so unit tests can assert null checks.
///
/// # Safety
/// Same preconditions as [`sp_td_shared_fmt`].
unsafe fn td_shared_fmt_checked(slot: *const u8) -> *mut SpStringHeader {
    let Some(slot_nn) = ptr::NonNull::new(slot.cast_mut()) else {
        panic_with_str("sp_td_shared_fmt: null slot");
    };
    // SAFETY: `slot_nn` is non-null and holds a `*const SpSharedBlock`.
    unsafe { sp_shared_format(slot_nn.cast::<*const SpSharedBlock>().read_unaligned()) }
}

/// `SpTypeDesc` format callback for `SharedRef<T>` elements stored in containers.
///
/// # Safety
/// `slot` must point to a valid `*const SpSharedBlock`.
#[no_mangle]
pub unsafe extern "C" fn sp_td_shared_fmt(slot: *const u8) -> *mut SpStringHeader {
    // SAFETY: Delegated to `td_shared_fmt_checked` with identical preconditions.
    unsafe { td_shared_fmt_checked(slot) }
}

/// `SpTypeDesc` retain callback for `WeakRef<T>` elements stored in containers.
///
/// # Safety
/// `slot` must point to a valid `*mut SpSharedBlock`.
#[no_mangle]
pub unsafe extern "C" fn sp_td_weak_retain(slot: *const u8) {
    if slot.is_null() {
        return;
    }
    // SAFETY: `slot` is non-null and holds a `*mut SpSharedBlock`.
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
    if slot.is_null() {
        return;
    }
    // SAFETY: `slot` is non-null and holds a `*mut SpSharedBlock`.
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
