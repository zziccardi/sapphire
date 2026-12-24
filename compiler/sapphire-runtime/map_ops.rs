//! Iteration, projection, formatting, and equality operations for [`SpMapHeader`].

use std::ptr;

use crate::array::{sp_array_new, sp_array_push, SpArrayHeader};
use crate::map::{
    copy_and_retain, entry_key_const, entry_val_const, entry_val_mut, find_slot, SpMapHeader,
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
    assert!(!map.is_null(), "sp_map_keys: null map");
    // SAFETY: `map` is a live `SpMapHeader`.
    unsafe {
        let hdr = &*map;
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
    assert!(!map.is_null(), "sp_map_values: null map");
    // SAFETY: `map` is a live `SpMapHeader`.
    unsafe {
        let hdr = &*map;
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

/// Validates that `idx` refers to a currently live entry in `hdr`.
unsafe fn validate_live_entry(hdr: &SpMapHeader, idx: i64) -> usize {
    let pos = usize::try_from(idx).unwrap_or_else(|_| panic_with_str("invalid map entry index"));
    if pos >= u64_to_usize(hdr.entries_used) || unsafe { *hdr.entries_alive.add(pos) } == 0 {
        panic_with_str("stale or out-of-bounds map iterator index");
    }
    pos
}

/// Copies and retains the key of live entry `idx` into `out_key`.
///
/// # Safety
/// `map` must be a live `SpMapHeader`, `idx` a live entry index, and `out_key` writable.
#[no_mangle]
pub unsafe extern "C" fn sp_map_entry_key(map: *const SpMapHeader, idx: i64, out_key: *mut u8) {
    assert!(!map.is_null(), "sp_map_entry_key: null map");
    // SAFETY: `map` is live and `validate_live_entry` verifies `idx` is live.
    unsafe {
        let hdr = &*map;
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
    assert!(!map.is_null(), "sp_map_entry_val: null map");
    // SAFETY: `map` is live and `validate_live_entry` verifies `idx` is live.
    unsafe {
        let hdr = &*map;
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
    assert!(!map_slot.is_null(), "sp_map_entry_val_ptr_mut: null slot");
    // SAFETY: `map_slot` points to a live handle and `validate_live_entry` checks `idx`.
    unsafe {
        let hdr = &**map_slot;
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
    assert!(!map.is_null(), "sp_map_entry_val_ptr_const: null map");
    // SAFETY: `map` is live and `validate_live_entry` checks `idx`.
    unsafe {
        let hdr = &*map;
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
    assert!(!src.is_null(), "sp_map_deep_copy: null map");
    // SAFETY: `src` is a live `SpMapHeader` with valid descriptors.
    unsafe {
        let hdr = &*src;
        let key_desc = &*hdr.key_desc;
        let val_desc = &*hdr.val_desc;
        let key_size = key_desc.stride();
        let val_size = val_desc.stride();
        let mut dst = crate::map::sp_map_new(hdr.key_desc, hdr.val_desc, hdr.live_len);
        let mut key_buf = vec![0_u8; key_size];
        let mut val_buf = vec![0_u8; val_size];
        for idx in 0..u64_to_usize(hdr.entries_used) {
            if *hdr.entries_alive.add(idx) == 0 {
                continue;
            }
            let k_dst = if key_size > 0 {
                key_buf.as_mut_ptr()
            } else {
                crate::type_desc::dangling_aligned(key_desc.align())
            };
            let v_dst = if val_size > 0 {
                val_buf.as_mut_ptr()
            } else {
                crate::type_desc::dangling_aligned(val_desc.align())
            };
            copy_and_retain(key_desc, entry_key_const(hdr, idx), k_dst);
            val_copy_fn(entry_val_const(hdr, idx), v_dst);
            crate::map::sp_map_insert(&raw mut dst, k_dst, v_dst, ptr::null_mut());
        }
        dst
    }
}
