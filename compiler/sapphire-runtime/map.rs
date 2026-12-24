//! Reference-counted Copy-on-Write (`CoW`), insertion-ordered hash maps (`SpMap`).
//!
//! Uses a compact PEP 468 layout: an open-addressing index table (`buckets`)
//! pointing into a dense entry arena (`entries_*`) so lookup, insert, and
//! remove are O(1) amortized while iteration (`for k, v in m`, `.keys()`,
//! `.values()`, and `FormatValue`) strictly preserves insertion order.

use std::alloc::{alloc, dealloc, handle_alloc_error, Layout};
use std::cell::Cell;
use std::ptr;

use crate::panic::panic_with_str;
use crate::string::{sp_string_as_str, sp_string_release};
use crate::type_desc::{align_up, u64_to_usize, usize_to_i64, usize_to_u64, SpTypeDesc};

pub use crate::map_ops::{
    sp_map_entry_key, sp_map_entry_val, sp_map_entry_val_ptr_const, sp_map_entry_val_ptr_mut,
    sp_map_eq, sp_map_format, sp_map_iter_next_index, sp_map_keys, sp_map_values,
};

const BUCKET_EMPTY: i64 = -1;
const BUCKET_TOMBSTONE: i64 = -2;

/// Reference-counted insertion-ordered dynamic map header.
#[repr(C)]
pub struct SpMapHeader {
    /// Non-atomic strong reference count (always >= 1 while alive).
    refcount: Cell<u64>,
    pub(crate) live_len: u64,
    pub(crate) entries_used: u64,
    entries_cap: u64,
    bucket_cap: u64,
    buckets: *mut i64,
    pub(crate) entries_alive: *mut u8,
    pub(crate) entries_hash: *mut u64,
    entries_buf: *mut u8,
    pub(crate) key_desc: *const SpTypeDesc,
    pub(crate) val_desc: *const SpTypeDesc,
    val_offset: u64,
    entry_stride: u64,
    entry_align: u64,
}

const fn header_layout() -> Layout {
    Layout::new::<SpMapHeader>()
}

fn alloc_array<T>(count: usize) -> *mut T {
    if count == 0 || std::mem::size_of::<T>() == 0 {
        return ptr::NonNull::<T>::dangling().as_ptr();
    }
    let Ok(layout) = Layout::array::<T>(count) else {
        panic_with_str("Map allocation overflow");
    };
    // SAFETY: `layout` has non-zero size and alignment for `T`.
    let raw = unsafe { alloc(layout) };
    if raw.is_null() {
        handle_alloc_error(layout);
    }
    #[allow(clippy::cast_ptr_alignment)]
    raw.cast::<T>()
}

unsafe fn dealloc_array<T>(ptr_val: *mut T, count: usize) {
    if count == 0 || std::mem::size_of::<T>() == 0 {
        return;
    }
    if let Ok(layout) = Layout::array::<T>(count) {
        // SAFETY: `ptr_val` was allocated via `alloc_array::<T>(count)`.
        unsafe { dealloc(ptr_val.cast::<u8>(), layout) };
    }
}

fn entries_buf_layout(stride: usize, align: usize, cap: usize) -> Option<Layout> {
    if cap == 0 || stride == 0 {
        return None;
    }
    let bytes = stride
        .checked_mul(cap)
        .unwrap_or_else(|| panic_with_str("Map allocation size overflow"));
    Some(
        Layout::from_size_align(bytes, align.max(1))
            .unwrap_or_else(|_| panic_with_str("Map allocation layout exceeds address space")),
    )
}

fn alloc_entries_buf(stride: usize, align: usize, cap: usize) -> *mut u8 {
    let Some(layout) = entries_buf_layout(stride, align, cap) else {
        return crate::type_desc::dangling_aligned(align);
    };
    // SAFETY: `layout` has non-zero size and valid power-of-two alignment.
    let buf = unsafe { alloc(layout) };
    if buf.is_null() {
        handle_alloc_error(layout);
    }
    buf
}

pub(crate) unsafe fn entry_key_const(hdr: &SpMapHeader, idx: usize) -> *const u8 {
    let stride = u64_to_usize(hdr.entry_stride);
    if stride == 0 {
        return crate::type_desc::dangling_aligned(u64_to_usize(hdr.entry_align));
    }
    // SAFETY: `idx < hdr.entries_cap`.
    unsafe { hdr.entries_buf.add(idx * stride) }
}

unsafe fn entry_key_mut(hdr: &SpMapHeader, idx: usize) -> *mut u8 {
    let stride = u64_to_usize(hdr.entry_stride);
    if stride == 0 {
        return crate::type_desc::dangling_aligned(u64_to_usize(hdr.entry_align));
    }
    // SAFETY: `idx < hdr.entries_cap`.
    unsafe { hdr.entries_buf.add(idx * stride) }
}

pub(crate) unsafe fn entry_val_const(hdr: &SpMapHeader, idx: usize) -> *const u8 {
    let stride = u64_to_usize(hdr.entry_stride);
    if stride == 0 {
        return crate::type_desc::dangling_aligned(u64_to_usize(hdr.entry_align));
    }
    // SAFETY: `idx < hdr.entries_cap` and `val_offset <= entry_stride`.
    unsafe {
        hdr.entries_buf
            .add(idx * stride + u64_to_usize(hdr.val_offset))
    }
}

pub(crate) unsafe fn entry_val_mut(hdr: &SpMapHeader, idx: usize) -> *mut u8 {
    let stride = u64_to_usize(hdr.entry_stride);
    if stride == 0 {
        return crate::type_desc::dangling_aligned(u64_to_usize(hdr.entry_align));
    }
    // SAFETY: `idx < hdr.entries_cap` and `val_offset <= entry_stride`.
    unsafe {
        hdr.entries_buf
            .add(idx * stride + u64_to_usize(hdr.val_offset))
    }
}

fn bucket_index(hash: u64, mask: usize) -> usize {
    u64_to_usize(hash & usize_to_u64(mask))
}

/// Probes `hdr.buckets` for `(hash, key)`.
pub(crate) unsafe fn find_slot(
    hdr: &SpMapHeader,
    hash: u64,
    key: *const u8,
) -> (Option<usize>, usize) {
    let bcap = u64_to_usize(hdr.bucket_cap);
    if bcap == 0 {
        return (None, 0);
    }
    let mask = bcap - 1;
    let mut slot = bucket_index(hash, mask);
    let mut first_tombstone: Option<usize> = None;
    // SAFETY: `hdr.key_desc` is valid for the lifetime of `hdr`.
    let key_desc = unsafe { &*hdr.key_desc };

    for _ in 0..bcap {
        // SAFETY: `slot < bcap`.
        let entry_idx = unsafe { *hdr.buckets.add(slot) };
        if entry_idx == BUCKET_EMPTY {
            return (None, first_tombstone.unwrap_or(slot));
        }
        if entry_idx == BUCKET_TOMBSTONE {
            if first_tombstone.is_none() {
                first_tombstone = Some(slot);
            }
        } else if let Ok(idx) = usize::try_from(entry_idx) {
            // SAFETY: `idx < hdr.entries_used` and bucket only points to live entries.
            let stored_hash = unsafe { *hdr.entries_hash.add(idx) };
            if stored_hash == hash && unsafe { key_desc.eq_elem(entry_key_const(hdr, idx), key) } {
                return (Some(idx), slot);
            }
        }
        slot = (slot + 1) & mask;
    }
    (None, first_tombstone.unwrap_or(0))
}

/// Rebuilds the map with compacted live entries and power-of-two `new_bucket_cap`.
unsafe fn rehash(hdr: &mut SpMapHeader, min_entries: usize) {
    let new_entries_cap = min_entries
        .max(4)
        .checked_next_power_of_two()
        .unwrap_or_else(|| panic_with_str("Map capacity overflow"));
    let new_bucket_cap = new_entries_cap
        .checked_mul(2)
        .and_then(|n| n.max(8).checked_next_power_of_two())
        .unwrap_or_else(|| panic_with_str("Map bucket capacity overflow"));
    let stride = u64_to_usize(hdr.entry_stride);
    let align = u64_to_usize(hdr.entry_align);

    let new_buckets = alloc_array::<i64>(new_bucket_cap);
    let new_alive = alloc_array::<u8>(new_entries_cap);
    let new_hash = alloc_array::<u64>(new_entries_cap);
    let new_buf = alloc_entries_buf(stride, align, new_entries_cap);

    // SAFETY: `new_buckets` holds `new_bucket_cap` entries.
    for slot in 0..new_bucket_cap {
        unsafe { *new_buckets.add(slot) = BUCKET_EMPTY };
    }

    let mask = new_bucket_cap - 1;
    let mut next_idx = 0_usize;
    let old_used = u64_to_usize(hdr.entries_used);
    for old_idx in 0..old_used {
        // SAFETY: `old_idx < old_used <= hdr.entries_cap`.
        if unsafe { *hdr.entries_alive.add(old_idx) } == 0 {
            continue;
        }
        let hash = unsafe { *hdr.entries_hash.add(old_idx) };
        unsafe {
            *new_alive.add(next_idx) = 1;
            *new_hash.add(next_idx) = hash;
            if stride > 0 {
                ptr::copy_nonoverlapping(
                    hdr.entries_buf.add(old_idx * stride),
                    new_buf.add(next_idx * stride),
                    stride,
                );
            }
        }
        let mut slot = bucket_index(hash, mask);
        while unsafe { *new_buckets.add(slot) } != BUCKET_EMPTY {
            slot = (slot + 1) & mask;
        }
        unsafe { *new_buckets.add(slot) = usize_to_i64(next_idx) };
        next_idx += 1;
    }

    // SAFETY: free old buffers with their recorded capacities.
    unsafe {
        dealloc_array(hdr.buckets, u64_to_usize(hdr.bucket_cap));
        dealloc_array(hdr.entries_alive, u64_to_usize(hdr.entries_cap));
        dealloc_array(hdr.entries_hash, u64_to_usize(hdr.entries_cap));
        if let Some(old_layout) = entries_buf_layout(stride, align, u64_to_usize(hdr.entries_cap)) {
            dealloc(hdr.entries_buf, old_layout);
        }
    }

    hdr.buckets = new_buckets;
    hdr.bucket_cap = usize_to_u64(new_bucket_cap);
    hdr.entries_alive = new_alive;
    hdr.entries_hash = new_hash;
    hdr.entries_buf = new_buf;
    hdr.entries_cap = usize_to_u64(new_entries_cap);
    hdr.entries_used = usize_to_u64(next_idx);
}

unsafe fn ensure_insert_capacity(hdr: &mut SpMapHeader) {
    let lhs = hdr.entries_used.saturating_add(1).saturating_mul(3);
    let rhs = hdr.bucket_cap.saturating_mul(2);
    let need_grow = hdr.bucket_cap == 0 || hdr.entries_used >= hdr.entries_cap || lhs >= rhs;
    if need_grow {
        // Target capacity based on live entries + 1 so repeated insert/remove
        // compacts tombstones without unbounded growth.
        let target = u64_to_usize(hdr.live_len)
            .checked_add(1)
            .unwrap_or_else(|| panic_with_str("Map size overflow"))
            .max(4);
        let cur_cap = u64_to_usize(hdr.entries_cap);
        let next_cap = if target <= cur_cap / 2 && cur_cap >= 8 {
            cur_cap
        } else {
            target.max(cur_cap.saturating_mul(2))
        };
        // SAFETY: `hdr` is uniquely owned.
        unsafe { rehash(hdr, next_cap) };
    }
}

pub(crate) unsafe fn copy_and_retain(desc: &SpTypeDesc, src: *const u8, dst: *mut u8) {
    let stride = desc.stride();
    if stride > 0 {
        // SAFETY: caller guarantees non-overlapping `src` and `dst`.
        unsafe { ptr::copy_nonoverlapping(src, dst, stride) };
    }
    // SAFETY: `dst` now holds a bitwise copy needing RC retain if applicable.
    unsafe { desc.retain_elem(dst) };
}

/// Allocates an empty insertion-ordered `SpMap`.
///
/// # Safety
/// `key_desc` and `val_desc` must be non-null pointers to static `SpTypeDesc`s.
#[no_mangle]
pub unsafe extern "C" fn sp_map_new(
    key_desc: *const SpTypeDesc,
    val_desc: *const SpTypeDesc,
    initial_cap: u64,
) -> *mut SpMapHeader {
    assert!(
        !key_desc.is_null() && !val_desc.is_null(),
        "sp_map_new: null descriptor"
    );
    // SAFETY: both descriptors are valid static `SpTypeDesc`s.
    let (k_size, k_align, v_size, v_align) = unsafe {
        (
            (*key_desc).stride(),
            (*key_desc).align(),
            (*val_desc).stride(),
            (*val_desc).align(),
        )
    };
    let entry_align = k_align.max(v_align).max(1);
    let val_offset = align_up(k_size, v_align);
    let raw_end = val_offset
        .checked_add(v_size)
        .unwrap_or_else(|| panic_with_str("Map entry layout overflow"));
    let entry_stride = align_up(raw_end, entry_align);

    let layout = header_layout();
    // SAFETY: `layout` has non-zero size matching `SpMapHeader`.
    let raw = unsafe { alloc(layout) };
    if raw.is_null() {
        handle_alloc_error(layout);
    }
    #[allow(clippy::cast_ptr_alignment)]
    let hdr_ptr = raw.cast::<SpMapHeader>();
    // SAFETY: `hdr_ptr` is newly allocated and aligned.
    unsafe {
        hdr_ptr.write(SpMapHeader {
            refcount: Cell::new(1),
            live_len: 0,
            entries_used: 0,
            entries_cap: 0,
            bucket_cap: 0,
            buckets: ptr::NonNull::<i64>::dangling().as_ptr(),
            entries_alive: ptr::NonNull::<u8>::dangling().as_ptr(),
            entries_hash: ptr::NonNull::<u64>::dangling().as_ptr(),
            entries_buf: ptr::NonNull::<u8>::dangling().as_ptr(),
            key_desc,
            val_desc,
            val_offset: usize_to_u64(val_offset),
            entry_stride: usize_to_u64(entry_stride),
            entry_align: usize_to_u64(entry_align),
        });
        if initial_cap > 0 {
            rehash(&mut *hdr_ptr, u64_to_usize(initial_cap));
        }
    }
    hdr_ptr
}

/// Increments the reference count of `map` and returns `map`.
///
/// # Safety
/// If non-null, `map` must point to a live `SpMapHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_map_retain(map: *mut SpMapHeader) -> *mut SpMapHeader {
    if map.is_null() {
        return map;
    }
    // SAFETY: `map` is a live `SpMapHeader`.
    let rc = unsafe { &(*map).refcount };
    let next = rc
        .get()
        .checked_add(1)
        .unwrap_or_else(|| panic_with_str("SpMap refcount overflow"));
    rc.set(next);
    map
}

/// Decrements the reference count of `map`, releasing all live entries at 0.
///
/// # Safety
/// If non-null, `map` must point to a live `SpMapHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_map_release(map: *mut SpMapHeader) {
    if map.is_null() {
        return;
    }
    // SAFETY: `map` is a live `SpMapHeader`.
    let rc = unsafe { &(*map).refcount };
    let current = rc.get();
    assert!(current > 0, "sp_map_release: double-free on zero refcount");
    if current > 1 {
        rc.set(current - 1);
        return;
    }
    rc.set(0);
    // SAFETY: `current == 1`; we hold the final reference.
    unsafe {
        let hdr = &*map;
        let key_desc = &*hdr.key_desc;
        let val_desc = &*hdr.val_desc;
        let used = u64_to_usize(hdr.entries_used);
        for idx in (0..used).rev() {
            if *hdr.entries_alive.add(idx) != 0 {
                val_desc.release_elem(entry_val_mut(hdr, idx));
                key_desc.release_elem(entry_key_mut(hdr, idx));
            }
        }
        dealloc_array(hdr.buckets, u64_to_usize(hdr.bucket_cap));
        dealloc_array(hdr.entries_alive, u64_to_usize(hdr.entries_cap));
        dealloc_array(hdr.entries_hash, u64_to_usize(hdr.entries_cap));
        if let Some(buf_layout) = entries_buf_layout(
            u64_to_usize(hdr.entry_stride),
            u64_to_usize(hdr.entry_align),
            u64_to_usize(hdr.entries_cap),
        ) {
            dealloc(hdr.entries_buf, buf_layout);
        }
        dealloc(map.cast::<u8>(), header_layout());
    }
}

/// Ensures `*map_slot` has `refcount == 1`, deep-cloning live entries if shared.
///
/// # Safety
/// `map_slot` must point to a valid writable `*mut SpMapHeader` holding a live map.
#[no_mangle]
pub unsafe extern "C" fn sp_map_ensure_unique(map_slot: *mut *mut SpMapHeader) {
    assert!(!map_slot.is_null(), "sp_map_ensure_unique: null slot");
    // SAFETY: `map_slot` points to a valid `*mut SpMapHeader`.
    let old = unsafe { *map_slot };
    assert!(!old.is_null(), "sp_map_ensure_unique: null map");
    // SAFETY: `old` is a live `SpMapHeader`.
    let old_hdr = unsafe { &*old };
    if old_hdr.refcount.get() <= 1 {
        return;
    }
    // SAFETY: `old_hdr` descriptors are valid.
    let cloned = unsafe { sp_map_new(old_hdr.key_desc, old_hdr.val_desc, old_hdr.live_len) };
    // SAFETY: `cloned` is freshly allocated and `old_hdr` is valid.
    unsafe {
        let dst = &mut *cloned;
        let key_desc = &*old_hdr.key_desc;
        let val_desc = &*old_hdr.val_desc;
        let mask = u64_to_usize(dst.bucket_cap).saturating_sub(1);
        let mut next_idx = 0_usize;
        for old_idx in 0..u64_to_usize(old_hdr.entries_used) {
            if *old_hdr.entries_alive.add(old_idx) == 0 {
                continue;
            }
            let hash = *old_hdr.entries_hash.add(old_idx);
            *dst.entries_alive.add(next_idx) = 1;
            *dst.entries_hash.add(next_idx) = hash;
            copy_and_retain(
                key_desc,
                entry_key_const(old_hdr, old_idx),
                entry_key_mut(dst, next_idx),
            );
            copy_and_retain(
                val_desc,
                entry_val_const(old_hdr, old_idx),
                entry_val_mut(dst, next_idx),
            );
            let mut slot = bucket_index(hash, mask);
            while *dst.buckets.add(slot) != BUCKET_EMPTY {
                slot = (slot + 1) & mask;
            }
            *dst.buckets.add(slot) = usize_to_i64(next_idx);
            next_idx += 1;
        }
        dst.entries_used = usize_to_u64(next_idx);
        dst.live_len = usize_to_u64(next_idx);
        *map_slot = cloned;
        sp_map_release(old);
    }
}

/// Returns the number of live entries in `map`.
///
/// # Safety
/// If non-null, `map` must point to a live `SpMapHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_map_size(map: *const SpMapHeader) -> i64 {
    if map.is_null() {
        return 0;
    }
    // SAFETY: `map` is a live `SpMapHeader`.
    let len = unsafe { (*map).live_len };
    i64::try_from(len).unwrap_or_else(|_| panic_with_str("Map size exceeds i64"))
}

/// Returns `true` when `map` contains zero live entries.
///
/// # Safety
/// If non-null, `map` must point to a live `SpMapHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_map_empty(map: *const SpMapHeader) -> bool {
    // SAFETY: caller guarantees `map` validity.
    unsafe { sp_map_size(map) == 0 }
}

/// Returns `true` when `key` is present in `map`.
///
/// # Safety
/// If non-null, `map` must point to a live `SpMapHeader`; `key` must be initialized.
#[no_mangle]
pub unsafe extern "C" fn sp_map_contains(map: *const SpMapHeader, key: *const u8) -> bool {
    if map.is_null() {
        return false;
    }
    // SAFETY: `map` is a live `SpMapHeader`.
    unsafe {
        let hdr = &*map;
        let hash = (*hdr.key_desc).hash_elem(key);
        find_slot(hdr, hash, key).0.is_some()
    }
}

/// Safe optional lookup (`m.get(key)`). Copies + retains value into `out_val`.
///
/// # Safety
/// If non-null, `map` must point to a live `SpMapHeader`; `key` must be
/// initialized; `out_val`, if non-null, must be writable for one value.
#[no_mangle]
pub unsafe extern "C" fn sp_map_get_opt(
    map: *const SpMapHeader,
    key: *const u8,
    out_val: *mut u8,
) -> bool {
    if map.is_null() {
        return false;
    }
    // SAFETY: `map` is a live `SpMapHeader`.
    unsafe {
        let hdr = &*map;
        let hash = (*hdr.key_desc).hash_elem(key);
        let Some(idx) = find_slot(hdr, hash, key).0 else {
            return false;
        };
        if !out_val.is_null() {
            copy_and_retain(&*hdr.val_desc, entry_val_const(hdr, idx), out_val);
        }
        true
    }
}

/// Checked lookup (`m[key]`). Panics with `KeyError` if missing.
///
/// # Safety
/// `map` must point to a live `SpMapHeader`; `key` must be initialized; `out_val` writable.
#[no_mangle]
pub unsafe extern "C" fn sp_map_get_checked(
    map: *const SpMapHeader,
    key: *const u8,
    out_val: *mut u8,
) {
    assert!(!map.is_null(), "sp_map_get_checked: null map");
    // SAFETY: caller guarantees `map`, `key`, and `out_val` validity.
    if !unsafe { sp_map_get_opt(map, key, out_val) } {
        // SAFETY: `map` is a live `SpMapHeader`.
        let key_str = unsafe { (*(*map).key_desc).fmt_str_elem(key) };
        let key_text = unsafe { sp_string_as_str(key_str) }.to_string();
        unsafe { sp_string_release(key_str) };
        panic_with_str(&format!("KeyError: key '{key_text}' not found in map"));
    }
}

/// Ensures `*map_slot` is unique and returns a mutable pointer to the value slot
/// for `key`, or `null` if `key` is missing (`if var v ?= m.get(k)`).
///
/// # Safety
/// `map_slot` must point to a live map handle; `key` must be initialized.
#[no_mangle]
pub unsafe extern "C" fn sp_map_get_ptr_mut(
    map_slot: *mut *mut SpMapHeader,
    key: *const u8,
) -> *mut u8 {
    // SAFETY: caller guarantees `map_slot` validity.
    unsafe { sp_map_ensure_unique(map_slot) };
    // SAFETY: `*map_slot` is uniquely owned.
    unsafe {
        let hdr = &**map_slot;
        let hash = (*hdr.key_desc).hash_elem(key);
        let Some(idx) = find_slot(hdr, hash, key).0 else {
            return ptr::null_mut();
        };
        entry_val_mut(hdr, idx)
    }
}

/// Ensures `*map_slot` is unique and returns a mutable pointer to the value slot
/// for `key`, panicking with `KeyError` if missing (`m[k].push(...)`, `m[k] += 1`).
///
/// # Safety
/// `map_slot` must point to a live map handle; `key` must be initialized.
#[no_mangle]
pub unsafe extern "C" fn sp_map_elem_ptr_mut(
    map_slot: *mut *mut SpMapHeader,
    key: *const u8,
) -> *mut u8 {
    // SAFETY: caller guarantees `map_slot` and `key` validity.
    let ptr_val = unsafe { sp_map_get_ptr_mut(map_slot, key) };
    if ptr_val.is_null() {
        // SAFETY: `*map_slot` is valid.
        let hdr = unsafe { &**map_slot };
        let key_str = unsafe { (*hdr.key_desc).fmt_str_elem(key) };
        let key_text = unsafe { sp_string_as_str(key_str) }.to_string();
        unsafe { sp_string_release(key_str) };
        panic_with_str(&format!("KeyError: key '{key_text}' not found in map"));
    }
    ptr_val
}

/// Inserts `(key_in, val_in)` taking ownership of both. Overwrites existing value
/// (releasing old value and duplicate `key_in`). Writes retained copy to `out_ret`
/// if non-null.
///
/// # Safety
/// `map_slot` must point to a live map handle; `key_in` and `val_in` must be
/// initialized; `out_ret`, if non-null, must be writable for one value.
#[no_mangle]
pub unsafe extern "C" fn sp_map_insert(
    map_slot: *mut *mut SpMapHeader,
    key_in: *mut u8,
    val_in: *const u8,
    out_ret: *mut u8,
) {
    unsafe { sp_map_ensure_unique(map_slot) };
    unsafe {
        let raw_hdr = *map_slot;
        let key_desc = &*(*raw_hdr).key_desc;
        let val_desc = &*(*raw_hdr).val_desc;
        let hash = key_desc.hash_elem(key_in);

        if let (Some(idx), _) = find_slot(&*raw_hdr, hash, key_in) {
            let dst_val = entry_val_mut(&*raw_hdr, idx);
            let val_size = val_desc.stride();
            let self_overwrite = val_size > 0 && ptr::eq(val_in, dst_val);
            let mut old_val = Vec::new();
            if !self_overwrite && val_size > 0 {
                old_val.resize(val_size, 0_u8);
                ptr::copy_nonoverlapping(dst_val, old_val.as_mut_ptr(), val_size);
                ptr::copy_nonoverlapping(val_in, dst_val, val_size);
            }
            if !out_ret.is_null() {
                copy_and_retain(val_desc, dst_val, out_ret);
            }
            if !self_overwrite {
                val_desc.release_elem(if val_size > 0 {
                    old_val.as_mut_ptr()
                } else {
                    dst_val
                });
            }
            if !ptr::eq(key_in, entry_key_const(&*raw_hdr, idx)) {
                key_desc.release_elem(key_in);
            }
            return;
        }

        let key_size = key_desc.stride();
        let val_size = val_desc.stride();
        let mut staged_k = vec![0_u8; key_size];
        let mut staged_v = vec![0_u8; val_size];
        if key_size > 0 {
            ptr::copy_nonoverlapping(key_in, staged_k.as_mut_ptr(), key_size);
        }
        if val_size > 0 {
            ptr::copy_nonoverlapping(val_in, staged_v.as_mut_ptr(), val_size);
        }
        let hdr = &mut *raw_hdr;
        ensure_insert_capacity(hdr);
        let (_, insert_slot) = find_slot(hdr, hash, staged_k.as_ptr());
        let idx = u64_to_usize(hdr.entries_used);
        *hdr.entries_alive.add(idx) = 1;
        *hdr.entries_hash.add(idx) = hash;
        if key_size > 0 {
            ptr::copy_nonoverlapping(staged_k.as_ptr(), entry_key_mut(hdr, idx), key_size);
        }
        let dst_val = entry_val_mut(hdr, idx);
        if val_size > 0 {
            ptr::copy_nonoverlapping(staged_v.as_ptr(), dst_val, val_size);
        }
        *hdr.buckets.add(insert_slot) = usize_to_i64(idx);
        hdr.entries_used += 1;
        hdr.live_len += 1;
        if !out_ret.is_null() {
            copy_and_retain(val_desc, dst_val, out_ret);
        }
    }
}

/// Inserts `(key_in, default_in)` only if `key_in` is absent; takes ownership of
/// both `key_in` and `default_in` (releasing them if `key_in` already exists).
///
/// # Safety
/// Same preconditions as [`sp_map_insert`].
#[no_mangle]
pub unsafe extern "C" fn sp_map_get_or_insert(
    map_slot: *mut *mut SpMapHeader,
    key_in: *mut u8,
    default_in: *mut u8,
    out_ret: *mut u8,
) {
    unsafe { sp_map_ensure_unique(map_slot) };
    unsafe {
        let raw_hdr = *map_slot;
        let key_desc = &*(*raw_hdr).key_desc;
        let val_desc = &*(*raw_hdr).val_desc;
        let hash = key_desc.hash_elem(key_in);

        if let (Some(idx), _) = find_slot(&*raw_hdr, hash, key_in) {
            if !out_ret.is_null() {
                copy_and_retain(val_desc, entry_val_const(&*raw_hdr, idx), out_ret);
            }
            key_desc.release_elem(key_in);
            val_desc.release_elem(default_in);
            return;
        }
        sp_map_insert(map_slot, key_in, default_in, out_ret);
    }
}

/// Removes `key`, moving the removed value to `out_val` and returning `true` if found.
///
/// # Safety
/// `map_slot` must point to a live map handle; `key` must be initialized;
/// `out_val`, if non-null, must be writable for one value.
#[no_mangle]
pub unsafe extern "C" fn sp_map_remove(
    map_slot: *mut *mut SpMapHeader,
    key: *const u8,
    out_val: *mut u8,
) -> bool {
    unsafe { sp_map_ensure_unique(map_slot) };
    unsafe {
        let raw_hdr = *map_slot;
        let key_desc = &*(*raw_hdr).key_desc;
        let val_desc = &*(*raw_hdr).val_desc;
        let hash = key_desc.hash_elem(key);
        let (Some(idx), bucket_slot) = find_slot(&*raw_hdr, hash, key) else {
            return false;
        };
        let key_size = key_desc.stride();
        let val_size = val_desc.stride();
        let mut removed_k = vec![0_u8; key_size];
        let mut removed_v = Vec::new();
        if key_size > 0 {
            ptr::copy_nonoverlapping(
                entry_key_const(&*raw_hdr, idx),
                removed_k.as_mut_ptr(),
                key_size,
            );
        }
        if !out_val.is_null() {
            if val_size > 0 {
                ptr::copy_nonoverlapping(entry_val_const(&*raw_hdr, idx), out_val, val_size);
            }
        } else if val_size > 0 {
            removed_v.resize(val_size, 0_u8);
            ptr::copy_nonoverlapping(
                entry_val_const(&*raw_hdr, idx),
                removed_v.as_mut_ptr(),
                val_size,
            );
        }
        *(*raw_hdr).buckets.add(bucket_slot) = BUCKET_TOMBSTONE;
        *(*raw_hdr).entries_alive.add(idx) = 0;
        (*raw_hdr).live_len -= 1;
        key_desc.release_elem(if key_size > 0 {
            removed_k.as_mut_ptr()
        } else {
            crate::type_desc::dangling_aligned(key_desc.align())
        });
        if out_val.is_null() {
            val_desc.release_elem(if val_size > 0 {
                removed_v.as_mut_ptr()
            } else {
                crate::type_desc::dangling_aligned(val_desc.align())
            });
        }
        true
    }
}

/// Releases all live keys and values in `*map_slot` and resets it to empty.
///
/// # Safety
/// `map_slot` must point to a live map handle.
#[no_mangle]
pub unsafe extern "C" fn sp_map_clear(map_slot: *mut *mut SpMapHeader) {
    unsafe { sp_map_ensure_unique(map_slot) };
    unsafe {
        let raw_hdr = *map_slot;
        let used = u64_to_usize((*raw_hdr).entries_used);
        if used == 0 {
            return;
        }
        let key_desc = &*(*raw_hdr).key_desc;
        let val_desc = &*(*raw_hdr).val_desc;
        let old_buckets = (*raw_hdr).buckets;
        let old_bucket_cap = u64_to_usize((*raw_hdr).bucket_cap);
        let old_alive = (*raw_hdr).entries_alive;
        let old_hash = (*raw_hdr).entries_hash;
        let old_buf = (*raw_hdr).entries_buf;
        let old_entries_cap = u64_to_usize((*raw_hdr).entries_cap);
        let stride = u64_to_usize((*raw_hdr).entry_stride);
        let align = u64_to_usize((*raw_hdr).entry_align);
        let val_offset = u64_to_usize((*raw_hdr).val_offset);
        (*raw_hdr).buckets = ptr::NonNull::<i64>::dangling().as_ptr();
        (*raw_hdr).bucket_cap = 0;
        (*raw_hdr).entries_alive = ptr::NonNull::<u8>::dangling().as_ptr();
        (*raw_hdr).entries_hash = ptr::NonNull::<u64>::dangling().as_ptr();
        (*raw_hdr).entries_buf = crate::type_desc::dangling_aligned(align);
        (*raw_hdr).entries_cap = 0;
        (*raw_hdr).entries_used = 0;
        (*raw_hdr).live_len = 0;
        for idx in (0..used).rev() {
            if *old_alive.add(idx) != 0 {
                let kptr = if stride == 0 {
                    crate::type_desc::dangling_aligned(align)
                } else {
                    old_buf.add(idx * stride)
                };
                let vptr = if stride == 0 {
                    crate::type_desc::dangling_aligned(align)
                } else {
                    old_buf.add(idx * stride + val_offset)
                };
                val_desc.release_elem(vptr);
                key_desc.release_elem(kptr);
            }
        }
        dealloc_array(old_buckets, old_bucket_cap);
        dealloc_array(old_alive, old_entries_cap);
        dealloc_array(old_hash, old_entries_cap);
        if let Some(buf_layout) = entries_buf_layout(stride, align, old_entries_cap) {
            dealloc(old_buf, buf_layout);
        }
    }
}

#[cfg(test)]
#[path = "map_test.rs"]
mod tests;
