//! Reference-counted Copy-on-Write (`CoW`) dynamic arrays (`SpArray`) and
//! `sp_string_split` for the Sapphire native runtime.
//!
//! Each `SpArray` holds an inline `SpArrayHeader` plus a contiguous element
//! buffer whose element semantics (size, alignment, retain, release, equality,
//! ordering, formatting) are driven by an `SpTypeDesc`. Copying an array handle
//! is O(1) (`sp_array_retain`); mutating operations call `sp_array_ensure_unique`
//! to clone the backing buffer lazily when `refcount > 1`.

use std::alloc::{alloc, dealloc, handle_alloc_error, realloc, Layout};
use std::cell::Cell;
use std::ptr;

use crate::panic::{panic_with_str, require};
use crate::type_desc::{u64_to_usize, usize_to_i64, usize_to_u64, AlignedStagingBuf, SpTypeDesc};

pub use crate::array_ops::{
    sp_array_eq, sp_array_format, sp_array_join, sp_array_reverse, sp_array_sort,
    sp_raw_array_contains, sp_raw_array_format, sp_raw_array_join, sp_raw_array_slice,
    sp_raw_array_swap, sp_string_split,
};

/// Reference-counted dynamic array header.
#[repr(C)]
pub struct SpArrayHeader {
    /// Non-atomic strong reference count (always >= 1 while alive).
    pub(crate) refcount: Cell<u64>,
    pub(crate) len: u64,
    pub(crate) cap: u64,
    pub(crate) data: *mut u8,
    pub(crate) desc: *const SpTypeDesc,
}

const fn header_layout() -> Layout {
    Layout::new::<SpArrayHeader>()
}

pub(crate) fn buffer_layout(desc: &SpTypeDesc, cap: usize) -> Option<Layout> {
    let stride = desc.stride();
    if cap == 0 || stride == 0 {
        return None;
    }
    let bytes = stride
        .checked_mul(cap)
        .unwrap_or_else(|| panic_with_str("Array allocation size overflow"));
    Some(
        Layout::from_size_align(bytes, desc.align())
            .unwrap_or_else(|_| panic_with_str("Array allocation layout exceeds address space")),
    )
}

pub(crate) fn alloc_buffer(desc: &SpTypeDesc, cap: usize) -> *mut u8 {
    let Some(layout) = buffer_layout(desc, cap) else {
        return crate::type_desc::dangling_aligned(desc.align());
    };
    // SAFETY: `layout` has non-zero size and power-of-two alignment.
    let buf = unsafe { alloc(layout) };
    if buf.is_null() {
        handle_alloc_error(layout);
    }
    buf
}

pub(crate) unsafe fn elem_ptr_const(hdr: &SpArrayHeader, index: usize) -> *const u8 {
    // SAFETY: `desc` is valid for the lifetime of `hdr`; `index <= hdr.cap`.
    let desc = unsafe { &*hdr.desc };
    let stride = desc.stride();
    if stride == 0 {
        return crate::type_desc::dangling_aligned(desc.align());
    }
    // SAFETY: `index * stride` is within the allocated buffer.
    unsafe { hdr.data.add(index * stride) }
}

pub(crate) unsafe fn elem_ptr_mut(hdr: &SpArrayHeader, index: usize) -> *mut u8 {
    // SAFETY: `desc` is valid for the lifetime of `hdr`; `index <= hdr.cap`.
    let desc = unsafe { &*hdr.desc };
    let stride = desc.stride();
    if stride == 0 {
        return crate::type_desc::dangling_aligned(desc.align());
    }
    // SAFETY: `index * stride` is within the allocated buffer.
    unsafe { hdr.data.add(index * stride) }
}

pub(crate) unsafe fn copy_and_retain(desc: &SpTypeDesc, src: *const u8, dst: *mut u8) {
    let stride = desc.stride();
    if stride > 0 {
        // SAFETY: caller guarantees non-overlapping `src` and `dst` of `stride` bytes.
        unsafe { ptr::copy_nonoverlapping(src, dst, stride) };
    }
    // SAFETY: `dst` now holds a bitwise copy needing RC retain if applicable.
    unsafe { desc.retain_elem(dst) };
}

unsafe fn reserve_capacity(hdr: &mut SpArrayHeader, min_cap: usize) {
    let cur_cap = u64_to_usize(hdr.cap);
    if min_cap <= cur_cap {
        return;
    }
    let next_cap = cur_cap.saturating_mul(2).max(4).max(min_cap);
    // SAFETY: `hdr.desc` is always non-null and valid.
    let desc = unsafe { &*hdr.desc };
    if desc.stride() == 0 {
        hdr.cap = usize_to_u64(next_cap);
        return;
    }
    let Some(new_layout) = buffer_layout(desc, next_cap) else {
        panic_with_str("Array capacity overflow");
    };
    let new_data = if let Some(old_layout) = buffer_layout(desc, cur_cap) {
        // SAFETY: `hdr.data` was allocated with `old_layout`.
        unsafe { realloc(hdr.data, old_layout, new_layout.size()) }
    } else {
        // SAFETY: `new_layout` has non-zero size.
        unsafe { alloc(new_layout) }
    };
    if new_data.is_null() {
        handle_alloc_error(new_layout);
    }
    hdr.data = new_data;
    hdr.cap = usize_to_u64(next_cap);
}

/// Normalizes a possibly negative Sapphire index (`-1` -> `len - 1`) without clamping.
pub(crate) fn normalize_negative_index(index: i64, len: usize) -> i64 {
    if index < 0 {
        usize_to_i64(len).saturating_add(index)
    } else {
        index
    }
}

/// Converts a non-negative in-bounds `i64` index to `usize`, returning `None` if OOB.
pub(crate) fn checked_index(index: i64, len: usize) -> Option<usize> {
    if index < 0 {
        return None;
    }
    let idx = usize::try_from(index).ok()?;
    (idx < len).then_some(idx)
}

/// Validates an array index or formats the canonical Sapphire OOB panic message.
pub(crate) fn checked_index_or_err(index: i64, len: usize) -> Result<usize, String> {
    checked_index(index, len)
        .ok_or_else(|| format!("Array index out of bounds: {index} (size {len})"))
}

/// Validates a non-null `SpTypeDesc` pointer at an FFI boundary.
///
/// # Safety
/// If non-null, `desc` must point to a valid static `SpTypeDesc`.
pub(crate) unsafe fn require_type_desc<'a>(
    desc: *const SpTypeDesc,
    context: &str,
) -> &'a SpTypeDesc {
    // SAFETY: Caller guarantees `desc` points to a valid static `SpTypeDesc` when non-null.
    unsafe { desc.as_ref() }.unwrap_or_else(|| panic_with_str(&format!("{context}: null desc")))
}

/// Validates a non-null `SpArrayHeader` pointer at an FFI boundary.
///
/// # Safety
/// If non-null, `arr` must point to a live `SpArrayHeader`.
pub(crate) unsafe fn require_array_ref<'a>(
    arr: *const SpArrayHeader,
    context: &str,
) -> &'a SpArrayHeader {
    // SAFETY: Caller guarantees `arr` points to a live `SpArrayHeader` when non-null.
    unsafe { arr.as_ref() }.unwrap_or_else(|| panic_with_str(&format!("{context}: null array")))
}

/// Rust-ABI helper for [`sp_array_new`] so unit tests can assert null-descriptor panics.
///
/// # Safety
/// Same preconditions as [`sp_array_new`].
pub(crate) unsafe fn array_new_checked(
    desc: *const SpTypeDesc,
    initial_cap: u64,
) -> *mut SpArrayHeader {
    // SAFETY: `desc` validity is required by caller.
    let desc_ref = unsafe { require_type_desc(desc, "sp_array_new") };
    let cap = u64_to_usize(initial_cap);
    let data = alloc_buffer(desc_ref, cap);
    let layout = header_layout();
    // SAFETY: `layout` has non-zero size and alignment matching `SpArrayHeader`.
    let raw = unsafe { alloc(layout) };
    if raw.is_null() {
        handle_alloc_error(layout);
    }
    #[allow(clippy::cast_ptr_alignment)]
    let hdr_ptr = raw.cast::<SpArrayHeader>();
    // SAFETY: `hdr_ptr` is newly allocated and aligned for `SpArrayHeader`.
    unsafe {
        hdr_ptr.write(SpArrayHeader {
            refcount: Cell::new(1),
            len: 0,
            cap: initial_cap,
            data,
            desc,
        });
    }
    hdr_ptr
}

/// Allocates an empty `SpArray` with `initial_cap` pre-reserved element slots.
///
/// # Safety
/// `desc` must be a valid non-null pointer to a static `SpTypeDesc`.
#[no_mangle]
pub unsafe extern "C" fn sp_array_new(
    desc: *const SpTypeDesc,
    initial_cap: u64,
) -> *mut SpArrayHeader {
    // SAFETY: Delegated to `array_new_checked` with identical preconditions.
    unsafe { array_new_checked(desc, initial_cap) }
}

/// Creates a new `SpArray` by copying `count` contiguous elements from `elems`.
///
/// # Safety
/// `desc` must be a valid `SpTypeDesc`. When `count > 0`, `elems` must point to
/// `count` initialized elements matching `desc`.
#[no_mangle]
pub unsafe extern "C" fn sp_array_from_raw(
    desc: *const SpTypeDesc,
    elems: *const u8,
    count: u64,
    retain_elems: bool,
) -> *mut SpArrayHeader {
    // SAFETY: `desc` validity is required by caller.
    let arr = unsafe { sp_array_new(desc, count) };
    let len = u64_to_usize(count);
    if len == 0 {
        return arr;
    }
    // SAFETY: `arr` was just allocated with capacity `count` and valid `desc`.
    unsafe {
        let hdr = &mut *arr;
        let desc_ref = &*hdr.desc;
        let stride = desc_ref.stride();
        if stride > 0 {
            ptr::copy_nonoverlapping(elems, hdr.data, len * stride);
        }
        if retain_elems {
            for idx in 0..len {
                desc_ref.retain_elem(elem_ptr_const(hdr, idx));
            }
        }
        hdr.len = count;
    }
    arr
}

/// Increments the reference count of `arr` and returns `arr`.
///
/// # Safety
/// If non-null, `arr` must point to a live `SpArrayHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_array_retain(arr: *mut SpArrayHeader) -> *mut SpArrayHeader {
    if arr.is_null() {
        return arr;
    }
    // SAFETY: `arr` is a live `SpArrayHeader`.
    let rc = unsafe { &(*arr).refcount };
    let next = rc
        .get()
        .checked_add(1)
        .unwrap_or_else(|| panic_with_str("SpArray refcount overflow"));
    rc.set(next);
    arr
}

/// Decrements the reference count of `arr`, releasing elements and freeing at 0.
///
/// # Safety
/// If non-null, `arr` must point to a live `SpArrayHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_array_release(arr: *mut SpArrayHeader) {
    if arr.is_null() {
        return;
    }
    // SAFETY: `arr` is a live `SpArrayHeader`.
    let rc = unsafe { &(*arr).refcount };
    let current = rc.get();
    require(
        current > 0,
        "sp_array_release: double-free on zero refcount",
    );
    if current > 1 {
        rc.set(current - 1);
        return;
    }
    rc.set(0);
    // SAFETY: `current == 1`; we hold the final reference.
    unsafe {
        let hdr = &*arr;
        let desc = &*hdr.desc;
        let len = u64_to_usize(hdr.len);
        for idx in (0..len).rev() {
            desc.release_elem(elem_ptr_mut(hdr, idx));
        }
        if let Some(buf_layout) = buffer_layout(desc, u64_to_usize(hdr.cap)) {
            dealloc(hdr.data, buf_layout);
        }
        dealloc(arr.cast::<u8>(), header_layout());
    }
}

/// Rust-ABI helper for [`sp_array_ensure_unique`] so unit tests can assert null-slot/array panics.
///
/// # Safety
/// Same preconditions as [`sp_array_ensure_unique`].
pub(crate) unsafe fn ensure_unique_checked(arr_slot: *mut *mut SpArrayHeader) {
    // SAFETY: Caller guarantees `arr_slot` points to a valid `*mut SpArrayHeader` when non-null.
    let slot = unsafe { arr_slot.as_mut() }
        .unwrap_or_else(|| panic_with_str("sp_array_ensure_unique: null slot"));
    let old = *slot;
    // SAFETY: Caller guarantees `*arr_slot` points to a live `SpArrayHeader` when non-null.
    let old_hdr = unsafe { require_array_ref(old, "sp_array_ensure_unique") };
    if old_hdr.refcount.get() <= 1 {
        return;
    }
    // SAFETY: `old_hdr` holds `old_hdr.len` valid elements.
    let cloned = unsafe { sp_array_from_raw(old_hdr.desc, old_hdr.data, old_hdr.len, true) };
    // Install the new handle BEFORE releasing `old` so any re-entrant
    // destructor observes the new unique buffer rather than the dying one.
    *slot = cloned;
    // SAFETY: `old` is a live `SpArrayHeader` with `refcount >= 2`.
    unsafe { sp_array_release(old) };
}

/// Ensures `*arr_slot` has `refcount == 1`, cloning the array lazily if shared.
///
/// # Safety
/// `arr_slot` must point to a valid writable `*mut SpArrayHeader` holding a live array.
#[no_mangle]
pub unsafe extern "C" fn sp_array_ensure_unique(arr_slot: *mut *mut SpArrayHeader) {
    // SAFETY: Delegated to `ensure_unique_checked` with identical preconditions.
    unsafe { ensure_unique_checked(arr_slot) };
}

/// Returns the element count of `arr`.
///
/// # Safety
/// If non-null, `arr` must point to a live `SpArrayHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_array_size(arr: *const SpArrayHeader) -> i64 {
    if arr.is_null() {
        return 0;
    }
    // SAFETY: `arr` is a live `SpArrayHeader`.
    let len = unsafe { (*arr).len };
    i64::try_from(len).unwrap_or_else(|_| panic_with_str("Array size exceeds i64"))
}

/// Returns `true` when `arr` contains zero elements.
///
/// # Safety
/// If non-null, `arr` must point to a live `SpArrayHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_array_empty(arr: *const SpArrayHeader) -> bool {
    // SAFETY: caller guarantees `arr` validity.
    unsafe { sp_array_size(arr) == 0 }
}

/// Appends ownership of `elem_in` to `*arr_slot`. If `out_ret` is non-null,
/// copies and retains the appended value into `out_ret`.
///
/// # Safety
/// `arr_slot` must point to a live array handle; `elem_in` must point to an
/// initialized element; `out_ret`, if non-null, must be writable for one element.
#[no_mangle]
pub unsafe extern "C" fn sp_array_push(
    arr_slot: *mut *mut SpArrayHeader,
    elem_in: *const u8,
    out_ret: *mut u8,
) {
    // SAFETY: caller guarantees `arr_slot` validity.
    unsafe { sp_array_ensure_unique(arr_slot) };
    // SAFETY: `*arr_slot` is uniquely owned and valid.
    unsafe {
        let hdr = &mut **arr_slot;
        let desc = &*hdr.desc;
        let stride = desc.stride();
        let len = u64_to_usize(hdr.len);
        let new_len = len
            .checked_add(1)
            .unwrap_or_else(|| panic_with_str("Array length overflow"));
        // Stage `elem_in` if reallocation might move the buffer containing it.
        let mut staged = Vec::new();
        let src_ptr = if stride > 0 && new_len > u64_to_usize(hdr.cap) {
            staged.resize(stride, 0_u8);
            ptr::copy_nonoverlapping(elem_in, staged.as_mut_ptr(), stride);
            staged.as_ptr()
        } else {
            elem_in
        };
        reserve_capacity(hdr, new_len);
        let dst = elem_ptr_mut(hdr, len);
        if stride > 0 {
            ptr::copy_nonoverlapping(src_ptr, dst, stride);
        }
        hdr.len = usize_to_u64(new_len);
        if !out_ret.is_null() {
            copy_and_retain(desc, dst, out_ret);
        }
    }
}

/// Removes and moves the last element into `out_elem`, returning `true` if present.
///
/// # Safety
/// `arr_slot` must point to a live array handle; `out_elem`, if non-null, must
/// be writable for one element.
#[no_mangle]
pub unsafe extern "C" fn sp_array_pop(
    arr_slot: *mut *mut SpArrayHeader,
    out_elem: *mut u8,
) -> bool {
    // SAFETY: caller guarantees `arr_slot` validity.
    unsafe { sp_array_ensure_unique(arr_slot) };
    // SAFETY: `*arr_slot` is uniquely owned and valid.
    unsafe {
        let raw_hdr = *arr_slot;
        if (*raw_hdr).len == 0 {
            return false;
        }
        let last_idx = u64_to_usize((*raw_hdr).len - 1);
        let desc = &*(*raw_hdr).desc;
        let stride = desc.stride();
        let last_ptr = elem_ptr_mut(&*raw_hdr, last_idx);
        (*raw_hdr).len -= 1;
        if out_elem.is_null() {
            // Stage popped element into an aligned buffer BEFORE running
            // `release_elem` so re-entrant `__del__` mutations cannot
            // overwrite or reallocate the backing slot mid-destructor.
            let old_buf = AlignedStagingBuf::new(stride, desc.align());
            if stride > 0 {
                ptr::copy_nonoverlapping(last_ptr, old_buf.as_mut_ptr(), stride);
            }
            desc.release_elem(old_buf.as_mut_ptr());
        } else if stride > 0 {
            ptr::copy_nonoverlapping(last_ptr, out_elem, stride);
        }
        true
    }
}

/// Bounds-checked index read (`arr[index]`). Panics on out-of-bounds index.
///
/// # Safety
/// `arr` must point to a live `SpArrayHeader`; `out_elem` must be writable.
#[no_mangle]
pub unsafe extern "C" fn sp_array_get_checked(
    arr: *const SpArrayHeader,
    index: i64,
    out_elem: *mut u8,
) {
    // SAFETY: Caller guarantees `arr` is a live `SpArrayHeader` when non-null.
    let hdr = unsafe { require_array_ref(arr, "sp_array_get_checked") };
    let len = u64_to_usize(hdr.len);
    let pos = checked_index_or_err(index, len).unwrap_or_else(|msg| panic_with_str(&msg));
    // SAFETY: `pos` is in bounds and `out_elem` is writable.
    unsafe {
        copy_and_retain(&*hdr.desc, elem_ptr_const(hdr, pos), out_elem);
    }
}

/// Safe optional lookup (`arr.get(index)`). Negative indices return `false`.
///
/// # Safety
/// If non-null, `arr` must point to a live `SpArrayHeader`; `out_elem` must be writable.
#[no_mangle]
pub unsafe extern "C" fn sp_array_get_opt(
    arr: *const SpArrayHeader,
    index: i64,
    out_elem: *mut u8,
) -> bool {
    if arr.is_null() {
        return false;
    }
    // SAFETY: `arr` is a live `SpArrayHeader`.
    let hdr = unsafe { &*arr };
    let len = u64_to_usize(hdr.len);
    let Some(pos) = checked_index(index, len) else {
        return false;
    };
    // SAFETY: `pos` is in bounds and `out_elem` is writable.
    unsafe {
        copy_and_retain(&*hdr.desc, elem_ptr_const(hdr, pos), out_elem);
    }
    true
}

/// Returns the first element (`arr.first()`) into `out_elem`, or `false` if empty.
///
/// # Safety
/// Same preconditions as [`sp_array_get_opt`].
#[no_mangle]
pub unsafe extern "C" fn sp_array_first(arr: *const SpArrayHeader, out_elem: *mut u8) -> bool {
    // SAFETY: delegated to `sp_array_get_opt`.
    unsafe { sp_array_get_opt(arr, 0, out_elem) }
}

/// Returns the last element (`arr.last()`) into `out_elem`, or `false` if empty.
///
/// # Safety
/// Same preconditions as [`sp_array_get_opt`].
#[no_mangle]
pub unsafe extern "C" fn sp_array_last(arr: *const SpArrayHeader, out_elem: *mut u8) -> bool {
    // SAFETY: caller guarantees `arr` validity.
    let size = unsafe { sp_array_size(arr) };
    if size == 0 {
        return false;
    }
    // SAFETY: `size - 1` is non-negative and in bounds.
    unsafe { sp_array_get_opt(arr, size - 1, out_elem) }
}

/// Bounds-checked index overwrite (`arr[index] = val`), taking ownership of `elem_in`.
///
/// # Safety
/// `arr_slot` must point to a live array handle; `elem_in` must be an initialized element.
#[no_mangle]
pub unsafe extern "C" fn sp_array_set_checked(
    arr_slot: *mut *mut SpArrayHeader,
    index: i64,
    elem_in: *const u8,
) {
    // SAFETY: caller guarantees `arr_slot` validity.
    unsafe { sp_array_ensure_unique(arr_slot) };
    // SAFETY: `*arr_slot` is uniquely owned and valid.
    unsafe {
        let raw_hdr = *arr_slot;
        let len = u64_to_usize((*raw_hdr).len);
        let pos = checked_index_or_err(index, len).unwrap_or_else(|msg| panic_with_str(&msg));
        let desc = &*(*raw_hdr).desc;
        let slot = elem_ptr_mut(&*raw_hdr, pos);
        let stride = desc.stride();
        if stride > 0 && ptr::eq(elem_in, slot) {
            return;
        }
        // Stage old element out into an aligned buffer and install `elem_in`
        // BEFORE releasing the old element so self-overwrite, re-entrant
        // `__del__`, and aligned callback loads are all sound.
        let old_buf = AlignedStagingBuf::new(stride, desc.align());
        if stride > 0 {
            ptr::copy_nonoverlapping(slot, old_buf.as_mut_ptr(), stride);
            ptr::copy_nonoverlapping(elem_in, slot, stride);
        }
        desc.release_elem(old_buf.as_mut_ptr());
    }
}

/// Bounds-checks `index` (panicking if OOB) and returns a read-only pointer to
/// element `index` without triggering `CoW` cloning or copying the element.
///
/// # Safety
/// `arr` must point to a live `SpArrayHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_array_elem_ptr_const(
    arr: *const SpArrayHeader,
    index: i64,
) -> *const u8 {
    // SAFETY: Caller guarantees `arr` is a live `SpArrayHeader` when non-null.
    let hdr = unsafe { require_array_ref(arr, "sp_array_elem_ptr_const") };
    let len = u64_to_usize(hdr.len);
    let pos = checked_index_or_err(index, len).unwrap_or_else(|msg| panic_with_str(&msg));
    // SAFETY: `pos` is in bounds for `hdr`.
    unsafe { elem_ptr_const(hdr, pos) }
}

/// Ensures `*arr_slot` is unique, bounds-checks `index` (panicking if OOB),
/// and returns a mutable pointer to element `index` for in-place mutation.
///
/// # Safety
/// `arr_slot` must point to a live array handle.
#[no_mangle]
pub unsafe extern "C" fn sp_array_elem_ptr_mut(
    arr_slot: *mut *mut SpArrayHeader,
    index: i64,
) -> *mut u8 {
    // SAFETY: caller guarantees `arr_slot` validity.
    unsafe { sp_array_ensure_unique(arr_slot) };
    // SAFETY: `*arr_slot` is uniquely owned and valid.
    unsafe {
        let hdr = &**arr_slot;
        let len = u64_to_usize(hdr.len);
        let pos = checked_index_or_err(index, len).unwrap_or_else(|msg| panic_with_str(&msg));
        elem_ptr_mut(hdr, pos)
    }
}

/// Ensures `*arr_slot` is unique and returns a mutable pointer to element `index`,
/// or `null` if `index` is out of bounds (`if var elem ?= arr.get(i)`).
///
/// # Safety
/// `arr_slot` must point to a live array handle.
#[no_mangle]
pub unsafe extern "C" fn sp_array_get_ptr_mut(
    arr_slot: *mut *mut SpArrayHeader,
    index: i64,
) -> *mut u8 {
    // SAFETY: caller guarantees `arr_slot` validity.
    unsafe { sp_array_ensure_unique(arr_slot) };
    // SAFETY: `*arr_slot` is uniquely owned and valid.
    unsafe {
        let hdr = &**arr_slot;
        let len = u64_to_usize(hdr.len);
        let Some(pos) = checked_index(index, len) else {
            return ptr::null_mut();
        };
        elem_ptr_mut(hdr, pos)
    }
}

/// Inserts `elem_in` at `index` (supporting negative indices, clamped to `[0, len]`).
///
/// # Safety
/// `arr_slot` must point to a live array handle; `elem_in` must be an initialized
/// element; `out_ret`, if non-null, must be writable for one element.
#[no_mangle]
pub unsafe extern "C" fn sp_array_insert(
    arr_slot: *mut *mut SpArrayHeader,
    index: i64,
    elem_in: *const u8,
    out_ret: *mut u8,
) {
    // SAFETY: caller guarantees `arr_slot` validity.
    unsafe { sp_array_ensure_unique(arr_slot) };
    // SAFETY: `*arr_slot` is uniquely owned and valid.
    unsafe {
        let hdr = &mut **arr_slot;
        let desc = &*hdr.desc;
        let stride = desc.stride();
        let len = u64_to_usize(hdr.len);
        let new_len = len
            .checked_add(1)
            .unwrap_or_else(|| panic_with_str("Array length overflow"));
        let clamped = normalize_negative_index(index, len).clamp(0, usize_to_i64(len));
        let pos = usize::try_from(clamped).unwrap_or(len);
        // Stage `elem_in` before shifting or reallocating so buffer-internal
        // aliases (`arr.insert(0, arr[0])`) never read overwritten/freed memory.
        let mut staged = vec![0_u8; stride];
        if stride > 0 {
            ptr::copy_nonoverlapping(elem_in, staged.as_mut_ptr(), stride);
        }
        reserve_capacity(hdr, new_len);
        let slot = elem_ptr_mut(hdr, pos);
        if stride > 0 {
            if pos < len {
                ptr::copy(slot, elem_ptr_mut(hdr, pos + 1), (len - pos) * stride);
            }
            ptr::copy_nonoverlapping(staged.as_ptr(), slot, stride);
        }
        hdr.len = usize_to_u64(new_len);
        if !out_ret.is_null() {
            copy_and_retain(desc, slot, out_ret);
        }
    }
}

/// Removes and moves element at `index` (negative supported) into `out_elem`.
///
/// # Safety
/// `arr_slot` must point to a live array handle; `out_elem`, if non-null, must
/// be writable for one element.
#[no_mangle]
pub unsafe extern "C" fn sp_array_remove(
    arr_slot: *mut *mut SpArrayHeader,
    index: i64,
    out_elem: *mut u8,
) -> bool {
    // SAFETY: caller guarantees `arr_slot` validity.
    unsafe { sp_array_ensure_unique(arr_slot) };
    // SAFETY: `*arr_slot` is uniquely owned and valid.
    unsafe {
        let raw_hdr = *arr_slot;
        let len = u64_to_usize((*raw_hdr).len);
        let raw_idx = normalize_negative_index(index, len);
        let Some(pos) = checked_index(raw_idx, len) else {
            return false;
        };
        let desc = &*(*raw_hdr).desc;
        let stride = desc.stride();
        let slot = elem_ptr_mut(&*raw_hdr, pos);
        let removed_buf =
            AlignedStagingBuf::new(if out_elem.is_null() { stride } else { 0 }, desc.align());
        if stride > 0 {
            if out_elem.is_null() {
                ptr::copy_nonoverlapping(slot, removed_buf.as_mut_ptr(), stride);
            } else {
                ptr::copy_nonoverlapping(slot, out_elem, stride);
            }
            if pos + 1 < len {
                ptr::copy(
                    elem_ptr_const(&*raw_hdr, pos + 1),
                    slot,
                    (len - pos - 1) * stride,
                );
            }
        }
        (*raw_hdr).len = usize_to_u64(len - 1);
        if out_elem.is_null() {
            desc.release_elem(removed_buf.as_mut_ptr());
        }
        true
    }
}

/// Releases all elements in `*arr_slot` and sets its length to 0.
///
/// # Safety
/// `arr_slot` must point to a live array handle.
#[no_mangle]
pub unsafe extern "C" fn sp_array_clear(arr_slot: *mut *mut SpArrayHeader) {
    // SAFETY: caller guarantees `arr_slot` validity.
    unsafe { sp_array_ensure_unique(arr_slot) };
    // SAFETY: `*arr_slot` is uniquely owned and valid.
    unsafe {
        let raw_hdr = *arr_slot;
        let desc = &*(*raw_hdr).desc;
        let len = u64_to_usize((*raw_hdr).len);
        if len == 0 {
            return;
        }
        // Detach the backing buffer and reset length/cap BEFORE invoking any
        // element destructors so re-entrant `__del__` observes an empty array.
        let old_data = (*raw_hdr).data;
        let old_cap = u64_to_usize((*raw_hdr).cap);
        let stride = desc.stride();
        (*raw_hdr).data = crate::type_desc::dangling_aligned(desc.align());
        (*raw_hdr).cap = 0;
        (*raw_hdr).len = 0;
        for idx in (0..len).rev() {
            let elem_ptr = if stride == 0 {
                crate::type_desc::dangling_aligned(desc.align())
            } else {
                old_data.add(idx * stride)
            };
            desc.release_elem(elem_ptr);
        }
        if let Some(buf_layout) = buffer_layout(desc, old_cap) {
            dealloc(old_data, buf_layout);
        }
    }
}

/// Returns `true` if `arr` contains an element equal to `elem`.
///
/// # Safety
/// If non-null, `arr` must point to a live `SpArrayHeader`; `elem` must be initialized.
#[no_mangle]
pub unsafe extern "C" fn sp_array_contains(arr: *const SpArrayHeader, elem: *const u8) -> bool {
    if arr.is_null() {
        return false;
    }
    // SAFETY: `arr` is a live `SpArrayHeader` with a valid `desc`.
    unsafe {
        let hdr = &*arr;
        let desc = &*hdr.desc;
        for idx in 0..u64_to_usize(hdr.len) {
            if desc.eq_elem(elem_ptr_const(hdr, idx), elem) {
                return true;
            }
        }
        false
    }
}

/// Swaps elements at `i` and `j` (negative indices supported; OOB is a no-op).
///
/// # Safety
/// `arr_slot` must point to a live array handle.
#[no_mangle]
pub unsafe extern "C" fn sp_array_swap(arr_slot: *mut *mut SpArrayHeader, i: i64, j: i64) {
    // SAFETY: caller guarantees `arr_slot` validity.
    unsafe { sp_array_ensure_unique(arr_slot) };
    // SAFETY: `*arr_slot` is uniquely owned and valid.
    unsafe {
        let hdr = &mut **arr_slot;
        let len = u64_to_usize(hdr.len);
        let Some(pos_i) = checked_index(normalize_negative_index(i, len), len) else {
            return;
        };
        let Some(pos_j) = checked_index(normalize_negative_index(j, len), len) else {
            return;
        };
        if pos_i == pos_j {
            return;
        }
        let stride = (*hdr.desc).stride();
        if stride > 0 {
            ptr::swap_nonoverlapping(elem_ptr_mut(hdr, pos_i), elem_ptr_mut(hdr, pos_j), stride);
        }
    }
}

/// Returns a new array containing `[start..end)` (negative indices clamped).
///
/// # Safety
/// `arr` must point to a live `SpArrayHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_array_slice(
    arr: *const SpArrayHeader,
    start: i64,
    has_end: bool,
    end: i64,
) -> *mut SpArrayHeader {
    // SAFETY: Caller guarantees `arr` is a live `SpArrayHeader` when non-null.
    let hdr = unsafe { require_array_ref(arr, "sp_array_slice") };
    let len = u64_to_usize(hdr.len);
    let len_i64 = usize_to_i64(len);
    let start_pos =
        usize::try_from(normalize_negative_index(start, len).clamp(0, len_i64)).unwrap_or(len);
    let end_pos = if has_end {
        usize::try_from(normalize_negative_index(end, len).clamp(0, len_i64)).unwrap_or(len)
    } else {
        len
    };
    if start_pos >= end_pos {
        // SAFETY: `hdr.desc` is valid.
        return unsafe { sp_array_new(hdr.desc, 0) };
    }
    let slice_len = usize_to_u64(end_pos - start_pos);
    // SAFETY: `start_pos < len` and `end_pos <= len`.
    unsafe {
        let start_ptr = elem_ptr_const(hdr, start_pos);
        sp_array_from_raw(hdr.desc, start_ptr, slice_len, true)
    }
}

#[cfg(test)]
#[path = "array_test.rs"]
mod tests;
