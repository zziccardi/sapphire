//! Iteration, projection, formatting, and equality operations for [`SpMapHeader`].

use std::ptr;

use crate::array::{sp_array_new, sp_array_push, SpArrayHeader};
use crate::map::{
    copy_and_retain, entry_key_const, entry_val_const, entry_val_mut, find_slot, require_map_ref,
    SpMapHeader,
};
use crate::panic::panic_with_str;
use crate::string::{sp_string_as_str, sp_string_new_from_str, sp_string_release, SpStringHeader};
use crate::type_desc::{u64_to_usize, usize_to_i64};

/// Returns a new `SpArray` of keys in insertion order.
///
/// # Safety
/// `map` must point to a live `SpMapHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_map_keys(map: *const SpMapHeader) -> *mut SpArrayHeader {
    // SAFETY: Caller guarantees `map` is a live `SpMapHeader` when non-null.
    let hdr = unsafe { require_map_ref(map, "sp_map_keys") };
    // SAFETY: `hdr` descriptors and entry buffers are valid.
    unsafe {
        let key_desc = &*hdr.key_desc;
        let mut arr = sp_array_new(hdr.key_desc, hdr.live_len);
        for idx in 0..u64_to_usize(hdr.entries_used) {
            if *hdr.entries_alive.add(idx) == 0 {
                continue;
            }
            let src = entry_key_const(hdr, idx);
            sp_array_push(&raw mut arr, src, ptr::null_mut());
            let dst_idx = u64_to_usize((*arr).len - 1);
            let dst = (*arr).data.add(dst_idx * key_desc.stride());
            key_desc.retain_elem(dst);
        }
        arr
    }
}

/// Returns a new `SpArray` of values in insertion order.
///
/// # Safety
/// `map` must point to a live `SpMapHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_map_values(map: *const SpMapHeader) -> *mut SpArrayHeader {
    // SAFETY: Caller guarantees `map` is a live `SpMapHeader` when non-null.
    let hdr = unsafe { require_map_ref(map, "sp_map_values") };
    // SAFETY: `hdr` descriptors and entry buffers are valid.
    unsafe {
        let val_desc = &*hdr.val_desc;
        let mut arr = sp_array_new(hdr.val_desc, hdr.live_len);
        for idx in 0..u64_to_usize(hdr.entries_used) {
            if *hdr.entries_alive.add(idx) == 0 {
                continue;
            }
            let src = entry_val_const(hdr, idx);
            sp_array_push(&raw mut arr, src, ptr::null_mut());
            let dst_idx = u64_to_usize((*arr).len - 1);
            let dst = (*arr).data.add(dst_idx * val_desc.stride());
            val_desc.retain_elem(dst);
        }
        arr
    }
}

/// Returns the first live entry index `>= start_idx`, or `-1` when exhausted.
///
/// # Safety
/// If non-null, `map` must point to a live `SpMapHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_map_iter_next_index(map: *const SpMapHeader, start_idx: i64) -> i64 {
    if map.is_null() {
        return -1;
    }
    // SAFETY: `map` is a live `SpMapHeader`.
    unsafe {
        let hdr = &*map;
        let used = u64_to_usize(hdr.entries_used);
        let mut idx = usize::try_from(start_idx.max(0)).unwrap_or(used);
        while idx < used {
            if *hdr.entries_alive.add(idx) != 0 {
                return usize_to_i64(idx);
            }
            idx += 1;
        }
        -1
    }
}

/// Validates that `idx` refers to a currently live entry in `hdr`, returning an error string if not.
///
/// # Safety
/// `hdr` must be a live `SpMapHeader` with `hdr.entries_alive` valid for `hdr.entries_used` bytes.
pub(crate) unsafe fn validate_live_entry_or_err(
    hdr: &SpMapHeader,
    idx: i64,
) -> Result<usize, &'static str> {
    let pos = usize::try_from(idx).map_err(|_| "invalid map entry index")?;
    if pos >= u64_to_usize(hdr.entries_used) {
        return Err("stale or out-of-bounds map iterator index");
    }
    // SAFETY: `pos < hdr.entries_used <= hdr.entries_cap` within `hdr.entries_alive`.
    if unsafe { *hdr.entries_alive.add(pos) } == 0 {
        return Err("stale or out-of-bounds map iterator index");
    }
    Ok(pos)
}

/// Validates that `idx` refers to a currently live entry in `hdr`.
///
/// # Safety
/// Same preconditions as [`validate_live_entry_or_err`].
unsafe fn validate_live_entry(hdr: &SpMapHeader, idx: i64) -> usize {
    // SAFETY: Caller guarantees `hdr` is live.
    unsafe { validate_live_entry_or_err(hdr, idx) }.unwrap_or_else(|msg| panic_with_str(msg))
}

/// Copies and retains the key of live entry `idx` into `out_key`.
///
/// # Safety
/// `map` must be a live `SpMapHeader`, `idx` a live entry index, and `out_key` writable.
#[no_mangle]
pub unsafe extern "C" fn sp_map_entry_key(map: *const SpMapHeader, idx: i64, out_key: *mut u8) {
    // SAFETY: Caller guarantees `map` is live when non-null.
    let hdr = unsafe { require_map_ref(map, "sp_map_entry_key") };
    // SAFETY: `validate_live_entry` verifies `idx` is live.
    unsafe {
        let pos = validate_live_entry(hdr, idx);
        copy_and_retain(&*hdr.key_desc, entry_key_const(hdr, pos), out_key);
    }
}

/// Copies and retains the value of live entry `idx` into `out_val`.
///
/// # Safety
/// `map` must be a live `SpMapHeader`, `idx` a live entry index, and `out_val` writable.
#[no_mangle]
pub unsafe extern "C" fn sp_map_entry_val(map: *const SpMapHeader, idx: i64, out_val: *mut u8) {
    // SAFETY: Caller guarantees `map` is live when non-null.
    let hdr = unsafe { require_map_ref(map, "sp_map_entry_val") };
    // SAFETY: `validate_live_entry` verifies `idx` is live.
    unsafe {
        let pos = validate_live_entry(hdr, idx);
        copy_and_retain(&*hdr.val_desc, entry_val_const(hdr, pos), out_val);
    }
}

/// Returns a direct mutable pointer to the value slot of live entry `idx`.
///
/// # Safety
/// `map_slot` must point to a uniquely-owned live `SpMapHeader` and `idx` must be live.
#[no_mangle]
pub unsafe extern "C" fn sp_map_entry_val_ptr_mut(
    map_slot: *mut *mut SpMapHeader,
    idx: i64,
) -> *mut u8 {
    // SAFETY: Caller guarantees `map_slot` points to a valid handle when non-null.
    let slot = unsafe { map_slot.as_mut() }
        .unwrap_or_else(|| panic_with_str("sp_map_entry_val_ptr_mut: null slot"));
    // SAFETY: Caller guarantees `*map_slot` is a live handle when non-null.
    let hdr = unsafe { require_map_ref(*slot, "sp_map_entry_val_ptr_mut") };
    // SAFETY: `validate_live_entry` checks `idx`.
    unsafe {
        let pos = validate_live_entry(hdr, idx);
        entry_val_mut(hdr, pos)
    }
}

/// Returns a direct read-only pointer to the value slot of live entry `idx`.
///
/// # Safety
/// `map` must point to a live `SpMapHeader` and `idx` must be live.
#[no_mangle]
pub unsafe extern "C" fn sp_map_entry_val_ptr_const(
    map: *const SpMapHeader,
    idx: i64,
) -> *const u8 {
    // SAFETY: Caller guarantees `map` is live when non-null.
    let hdr = unsafe { require_map_ref(map, "sp_map_entry_val_ptr_const") };
    // SAFETY: `validate_live_entry` checks `idx`.
    unsafe {
        let pos = validate_live_entry(hdr, idx);
        entry_val_const(hdr, pos)
    }
}

/// Formats `map` as `"{'a': 7, 'b': 8}"` for `FormatValue` / f-string interpolation.
///
/// # Safety
/// If non-null, `map` must point to a live `SpMapHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_map_format(map: *const SpMapHeader) -> *mut SpStringHeader {
    if map.is_null() {
        return sp_string_new_from_str("{}");
    }
    // SAFETY: `map` is a live `SpMapHeader`.
    unsafe {
        let hdr = &*map;
        let key_desc = &*hdr.key_desc;
        let val_desc = &*hdr.val_desc;
        let mut out = String::from("{");
        let mut first = true;
        for idx in 0..u64_to_usize(hdr.entries_used) {
            if *hdr.entries_alive.add(idx) == 0 {
                continue;
            }
            if !first {
                out.push_str(", ");
            }
            first = false;
            let k_str = key_desc.fmt_repr_elem(entry_key_const(hdr, idx));
            let v_str = val_desc.fmt_repr_elem(entry_val_const(hdr, idx));
            out.push_str(sp_string_as_str(k_str));
            out.push_str(": ");
            out.push_str(sp_string_as_str(v_str));
            sp_string_release(k_str);
            sp_string_release(v_str);
        }
        out.push('}');
        sp_string_new_from_str(&out)
    }
}

/// Structural equality comparison of two `SpMap`s (order-independent).
///
/// # Safety
/// If non-null, `a` and `b` must point to live `SpMapHeader`s with identical types.
#[no_mangle]
pub unsafe extern "C" fn sp_map_eq(a: *const SpMapHeader, b: *const SpMapHeader) -> bool {
    if a.is_null() && b.is_null() {
        return true;
    }
    if a.is_null() || b.is_null() {
        return false;
    }
    // SAFETY: both `a` and `b` are live `SpMapHeader`s with valid descriptors.
    unsafe {
        let hdr_a = &*a;
        let hdr_b = &*b;
        if hdr_a.live_len != hdr_b.live_len {
            return false;
        }
        let val_desc = &*hdr_a.val_desc;
        for idx_a in 0..u64_to_usize(hdr_a.entries_used) {
            if *hdr_a.entries_alive.add(idx_a) == 0 {
                continue;
            }
            let hash = *hdr_a.entries_hash.add(idx_a);
            let key_a = entry_key_const(hdr_a, idx_a);
            let Some(idx_b) = find_slot(hdr_b, hash, key_a).0 else {
                return false;
            };
            if !val_desc.eq_elem(entry_val_const(hdr_a, idx_a), entry_val_const(hdr_b, idx_b)) {
                return false;
            }
        }
        true
    }
}

/// Allocates a new `SpMap` by copying/retaining keys and invoking `val_copy_fn(src_val, dst_val)`
/// per live entry.
///
/// # Safety
/// `src` must point to a live `SpMapHeader` and `val_copy_fn` must initialize `dst_val`.
#[no_mangle]
pub unsafe extern "C" fn sp_map_deep_copy(
    src: *const SpMapHeader,
    val_copy_fn: crate::array_ops::SpCopyElemFn,
) -> *mut SpMapHeader {
    // SAFETY: Caller guarantees `src` is a live `SpMapHeader` when non-null.
    let hdr = unsafe { require_map_ref(src, "sp_map_deep_copy") };
    // SAFETY: `hdr` descriptors are valid and `val_copy_fn` initializes `v_dst`.
    unsafe {
        let key_desc = &*hdr.key_desc;
        let val_desc = &*hdr.val_desc;
        let key_size = key_desc.stride();
        let val_size = val_desc.stride();
        let mut dst = crate::map::sp_map_new(hdr.key_desc, hdr.val_desc, hdr.live_len);
        let key_buf = crate::type_desc::AlignedStagingBuf::new(key_size, key_desc.align());
        let val_buf = crate::type_desc::AlignedStagingBuf::new(val_size, val_desc.align());
        let k_dst = key_buf.as_mut_ptr();
        let v_dst = val_buf.as_mut_ptr();
        for idx in 0..u64_to_usize(hdr.entries_used) {
            if *hdr.entries_alive.add(idx) == 0 {
                continue;
            }
            copy_and_retain(key_desc, entry_key_const(hdr, idx), k_dst);
            val_copy_fn(entry_val_const(hdr, idx), v_dst);
            crate::map::sp_map_insert(&raw mut dst, k_dst, v_dst, ptr::null_mut());
        }
        dst
    }
}
