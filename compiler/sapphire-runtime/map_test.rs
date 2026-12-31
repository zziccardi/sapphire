use std::ptr;

use super::*;
use crate::array::{sp_array_format, sp_array_release};
use crate::string::{sp_string_as_str, sp_string_new_from_str, sp_string_release, SpStringHeader};
use crate::type_desc::{
    sp_td_int_cmp, sp_td_int_eq, sp_td_int_fmt, sp_td_int_hash, SpTypeDesc, SP_STRING_TYPE_DESC,
};

static INT_DESC: SpTypeDesc = SpTypeDesc {
    elem_size: std::mem::size_of::<i64>() as u64,
    elem_align: std::mem::align_of::<i64>() as u64,
    retain_fn: None,
    release_fn: None,
    eq_fn: Some(sp_td_int_eq),
    hash_fn: Some(sp_td_int_hash),
    cmp_fn: Some(sp_td_int_cmp),
    fmt_repr_fn: Some(sp_td_int_fmt),
    fmt_str_fn: Some(sp_td_int_fmt),
};

fn take_str(ptr_val: *mut SpStringHeader) -> String {
    // SAFETY: `ptr_val` is an owned `SpStringHeader`.
    let out = unsafe { sp_string_as_str(ptr_val) }.to_string();
    // SAFETY: releases the owned string after copying to Rust `String`.
    unsafe { sp_string_release(ptr_val) };
    out
}

#[test]
fn cow_insert_and_lookup_isolation() {
    // SAFETY: all handles and stack slots are valid for the test's lifetime.
    unsafe {
        let mut map_a = sp_map_new(&raw const SP_STRING_TYPE_DESC, &raw const INT_DESC, 0);
        for (key, val) in [("a", 10_i64), ("b", 20), ("c", 30)] {
            let mut key_handle = sp_string_new_from_str(key);
            sp_map_insert(
                &raw mut map_a,
                (&raw mut key_handle).cast::<u8>(),
                (&raw const val).cast::<u8>(),
                ptr::null_mut(),
            );
        }
        assert_eq!(sp_map_size(map_a), 3);
        assert_eq!(
            take_str(sp_map_format(map_a)),
            "{'a': 10, 'b': 20, 'c': 30}"
        );

        let mut map_b = sp_map_retain(map_a);
        let mut key_b = sp_string_new_from_str("b");
        let new_b = 99_i64;
        sp_map_insert(
            &raw mut map_b,
            (&raw mut key_b).cast::<u8>(),
            (&raw const new_b).cast::<u8>(),
            ptr::null_mut(),
        );

        let probe_b = sp_string_new_from_str("b");
        let mut val_a = 0_i64;
        let mut val_b = 0_i64;
        assert!(sp_map_get_opt(
            map_a,
            (&raw const probe_b).cast::<u8>(),
            (&raw mut val_a).cast::<u8>()
        ));
        assert!(sp_map_get_opt(
            map_b,
            (&raw const probe_b).cast::<u8>(),
            (&raw mut val_b).cast::<u8>()
        ));
        assert_eq!(val_a, 20);
        assert_eq!(val_b, 99);
        assert!(!sp_map_eq(map_a, map_b));

        sp_string_release(probe_b);
        sp_map_release(map_a);
        sp_map_release(map_b);
    }
}

#[test]
fn get_or_insert_remove_order_and_iteration() {
    // SAFETY: all handles and stack slots are valid for the test's lifetime.
    unsafe {
        let mut map_a = sp_map_new(&raw const SP_STRING_TYPE_DESC, &raw const INT_DESC, 0);
        for (key, val) in [("a", 10_i64), ("b", 20), ("c", 30)] {
            let mut key_handle = sp_string_new_from_str(key);
            sp_map_insert(
                &raw mut map_a,
                (&raw mut key_handle).cast::<u8>(),
                (&raw const val).cast::<u8>(),
                ptr::null_mut(),
            );
        }

        let mut k_exist = sp_string_new_from_str("a");
        let mut def_exist = 777_i64;
        let mut out_exist = 0_i64;
        sp_map_get_or_insert(
            &raw mut map_a,
            (&raw mut k_exist).cast::<u8>(),
            (&raw mut def_exist).cast::<u8>(),
            (&raw mut out_exist).cast::<u8>(),
        );
        assert_eq!(out_exist, 10);

        let mut k_new = sp_string_new_from_str("d");
        let mut def_new = 40_i64;
        let mut out_new = 0_i64;
        sp_map_get_or_insert(
            &raw mut map_a,
            (&raw mut k_new).cast::<u8>(),
            (&raw mut def_new).cast::<u8>(),
            (&raw mut out_new).cast::<u8>(),
        );
        assert_eq!(out_new, 40);

        let probe_b = sp_string_new_from_str("b");
        let mut removed = 0_i64;
        assert!(sp_map_remove(
            &raw mut map_a,
            (&raw const probe_b).cast::<u8>(),
            (&raw mut removed).cast::<u8>()
        ));
        assert_eq!(removed, 20);
        assert!(!sp_map_contains(map_a, (&raw const probe_b).cast::<u8>()));

        let keys = sp_map_keys(map_a);
        let vals = sp_map_values(map_a);
        assert_eq!(take_str(sp_array_format(keys)), "['a', 'c', 'd']");
        assert_eq!(take_str(sp_array_format(vals)), "[10, 30, 40]");

        let mut cursor = 0_i64;
        let mut iter_sum = 0_i64;
        let mut out_k: *mut SpStringHeader = ptr::null_mut();
        let mut out_v = 0_i64;
        loop {
            let idx = sp_map_iter_next_index(map_a, cursor);
            if idx < 0 {
                break;
            }
            sp_map_entry_key(map_a, idx, (&raw mut out_k).cast::<u8>());
            sp_map_entry_val(map_a, idx, (&raw mut out_v).cast::<u8>());
            #[allow(clippy::cast_ptr_alignment)]
            let val_ptr = sp_map_entry_val_ptr_const(map_a, idx).cast::<i64>();
            assert_eq!(val_ptr.read(), out_v);
            iter_sum += out_v;
            sp_string_release(out_k);
            cursor = idx + 1;
        }
        assert_eq!(iter_sum, 80);

        sp_map_clear(&raw mut map_a);
        assert!(sp_map_empty(map_a));

        sp_string_release(probe_b);
        sp_array_release(keys);
        sp_array_release(vals);
        sp_map_release(map_a);
    }
}

#[test]
fn map_eq_nan_values_are_not_equal_even_for_identical_handle() {
    use crate::type_desc::{sp_td_float_cmp, sp_td_float_eq, sp_td_float_fmt, sp_td_float_hash};

    static FLOAT_DESC: SpTypeDesc = SpTypeDesc {
        elem_size: std::mem::size_of::<f64>() as u64,
        elem_align: std::mem::align_of::<f64>() as u64,
        retain_fn: None,
        release_fn: None,
        eq_fn: Some(sp_td_float_eq),
        hash_fn: Some(sp_td_float_hash),
        cmp_fn: Some(sp_td_float_cmp),
        fmt_repr_fn: Some(sp_td_float_fmt),
        fmt_str_fn: Some(sp_td_float_fmt),
    };

    unsafe {
        let mut m = sp_map_new(&raw const INT_DESC, &raw const FLOAT_DESC, 2);
        let mut k = 1_i64;
        let v = f64::NAN;
        sp_map_insert(
            &raw mut m,
            (&raw mut k).cast::<u8>(),
            (&raw const v).cast::<u8>(),
            ptr::null_mut(),
        );
        assert!(!sp_map_eq(m, m));
        sp_map_release(m);
    }
}

unsafe extern "C" fn zst_val_eq(_lhs: *const u8, _rhs: *const u8) -> bool {
    true
}

static ZST_VAL_DESC: SpTypeDesc = SpTypeDesc {
    elem_size: 0,
    elem_align: 1,
    retain_fn: None,
    release_fn: None,
    eq_fn: Some(zst_val_eq),
    hash_fn: None,
    cmp_fn: None,
    fmt_repr_fn: None,
    fmt_str_fn: None,
};

#[test]
#[allow(clippy::cast_ptr_alignment)]
fn map_ensure_unique_get_checked_and_mut_ptrs_isolate_cow() {
    // SAFETY: all handles and stack buffers are valid for the test's lifetime.
    unsafe {
        let mut orig = sp_map_new(&raw const SP_STRING_TYPE_DESC, &raw const INT_DESC, 0);
        for (key, val) in [("x", 1_i64), ("y", 2), ("z", 3)] {
            let mut kh = sp_string_new_from_str(key);
            sp_map_insert(
                &raw mut orig,
                (&raw mut kh).cast(),
                (&raw const val).cast(),
                ptr::null_mut(),
            );
        }
        // Remove middle entry to leave a tombstone before CoW cloning.
        let probe_y = sp_string_new_from_str("y");
        assert!(sp_map_remove(
            &raw mut orig,
            (&raw const probe_y).cast(),
            ptr::null_mut()
        ));

        let orig_ptr = orig;
        sp_map_ensure_unique(&raw mut orig);
        assert!(ptr::eq(orig, orig_ptr));

        let mut shared = sp_map_retain(orig);
        sp_map_ensure_unique(&raw mut shared);
        assert!(!ptr::eq(orig, shared));
        assert!(sp_map_eq(orig, shared));

        let probe_x = sp_string_new_from_str("x");
        let mut checked_val = 0_i64;
        sp_map_get_checked(
            orig,
            (&raw const probe_x).cast(),
            (&raw mut checked_val).cast(),
        );
        assert_eq!(checked_val, 1);

        assert!(sp_map_get_ptr_mut(&raw mut shared, (&raw const probe_y).cast()).is_null());
        let ptr_x = ptr::NonNull::new(sp_map_get_ptr_mut(
            &raw mut shared,
            (&raw const probe_x).cast(),
        ))
        .unwrap();
        ptr_x.cast::<i64>().write(42);

        let probe_z = sp_string_new_from_str("z");
        let elem_z = ptr::NonNull::new(sp_map_elem_ptr_mut(
            &raw mut shared,
            (&raw const probe_z).cast(),
        ))
        .unwrap();
        elem_z.cast::<i64>().write(99);

        let first_idx = sp_map_iter_next_index(shared, 0);
        let iter_mut =
            ptr::NonNull::new(sp_map_entry_val_ptr_mut(&raw mut shared, first_idx)).unwrap();
        iter_mut.cast::<i64>().write(77);

        sp_map_get_checked(
            shared,
            (&raw const probe_x).cast(),
            (&raw mut checked_val).cast(),
        );
        assert_eq!(checked_val, 77);
        sp_map_get_checked(
            orig,
            (&raw const probe_x).cast(),
            (&raw mut checked_val).cast(),
        );
        assert_eq!(checked_val, 1);

        sp_string_release(probe_x);
        sp_string_release(probe_y);
        sp_string_release(probe_z);
        sp_map_release(orig);
        sp_map_release(shared);
    }
}

#[test]
fn map_rc_overwrites_tombstones_rehash_and_compaction() {
    // SAFETY: all handles and stack slots are valid for the test's lifetime.
    unsafe {
        let mut map = sp_map_new(&raw const INT_DESC, &raw const SP_STRING_TYPE_DESC, 0);
        sp_map_clear(&raw mut map);

        // Insert enough entries to trigger multiple rehash growths.
        for idx in 0_i64..20 {
            let mut key = idx;
            let val = sp_string_new_from_str(&format!("v{idx}"));
            let mut returned: *mut SpStringHeader = ptr::null_mut();
            sp_map_insert(
                &raw mut map,
                (&raw mut key).cast(),
                (&raw const val).cast(),
                (&raw mut returned).cast(),
            );
            assert_eq!(take_str(returned), format!("v{idx}"));
        }
        assert_eq!(sp_map_size(map), 20);

        // Overwrite an existing RC string value and test self-overwrite.
        let mut key_zero = 0_i64;
        let replacement = sp_string_new_from_str("updated");
        let mut out_rep: *mut SpStringHeader = ptr::null_mut();
        sp_map_insert(
            &raw mut map,
            (&raw mut key_zero).cast(),
            (&raw const replacement).cast(),
            (&raw mut out_rep).cast(),
        );
        assert_eq!(take_str(out_rep), "updated");

        // Remove most entries to create tombstones, then reinsert to trigger compaction.
        for idx in 1_i64..18 {
            assert!(sp_map_remove(
                &raw mut map,
                (&raw const idx).cast(),
                ptr::null_mut()
            ));
        }
        let missing = 999_i64;
        assert!(!sp_map_remove(
            &raw mut map,
            (&raw const missing).cast(),
            ptr::null_mut()
        ));
        for idx in 100_i64..112 {
            let mut key = idx;
            let val = sp_string_new_from_str("reborn");
            sp_map_insert(
                &raw mut map,
                (&raw mut key).cast(),
                (&raw const val).cast(),
                ptr::null_mut(),
            );
        }
        assert_eq!(sp_map_size(map), 15);
        sp_map_clear(&raw mut map);
        assert!(sp_map_empty(map));
        sp_map_release(map);
    }
}

#[test]
#[allow(clippy::cast_ptr_alignment)]
fn map_deep_copy_handles_rc_keys_custom_val_thunk_tombstones_and_zst() {
    unsafe extern "C" fn triple_i64(src: *const u8, dst: *mut u8) {
        // SAFETY: aligned `i64` source and destination slots.
        unsafe { dst.cast::<i64>().write(src.cast::<i64>().read() * 3) };
    }

    unsafe extern "C" fn noop_zst(_src: *const u8, _dst: *mut u8) {}

    // SAFETY: all handles and thunks match their descriptors.
    unsafe {
        let mut src = sp_map_new(&raw const SP_STRING_TYPE_DESC, &raw const INT_DESC, 4);
        for (k, v) in [("k1", 2_i64), ("drop_me", 99), ("k2", 5)] {
            let mut kh = sp_string_new_from_str(k);
            sp_map_insert(
                &raw mut src,
                (&raw mut kh).cast(),
                (&raw const v).cast(),
                ptr::null_mut(),
            );
        }
        let drop_k = sp_string_new_from_str("drop_me");
        assert!(sp_map_remove(
            &raw mut src,
            (&raw const drop_k).cast(),
            ptr::null_mut()
        ));

        let copied = crate::map_ops::sp_map_deep_copy(src, triple_i64);
        assert_eq!(take_str(sp_map_format(copied)), "{'k1': 6, 'k2': 15}");
        assert_eq!(take_str(sp_map_format(src)), "{'k1': 2, 'k2': 5}");

        let mut zst_map = sp_map_new(&raw const INT_DESC, &raw const ZST_VAL_DESC, 2);
        let mut zk = 7_i64;
        let zv = 0_u8;
        sp_map_insert(
            &raw mut zst_map,
            (&raw mut zk).cast(),
            &raw const zv,
            ptr::null_mut(),
        );
        let zst_copy = crate::map_ops::sp_map_deep_copy(zst_map, noop_zst);
        assert_eq!(sp_map_size(zst_copy), 1);

        sp_string_release(drop_k);
        sp_map_release(src);
        sp_map_release(copied);
        sp_map_release(zst_map);
        sp_map_release(zst_copy);
    }
}

#[test]
fn map_null_handles_eq_branches_and_validation_helpers() {
    let key_one = 1_i64;
    let key_two = 2_i64;
    let val_ten = 10_i64;
    // SAFETY: null checks and valid handles are exercised cleanly.
    unsafe {
        assert!(sp_map_retain(ptr::null_mut()).is_null());
        sp_map_release(ptr::null_mut());
        assert_eq!(sp_map_size(ptr::null()), 0);
        assert!(sp_map_empty(ptr::null()));
        assert!(!sp_map_contains(ptr::null(), (&raw const key_one).cast()));
        assert!(!sp_map_get_opt(
            ptr::null(),
            (&raw const key_one).cast(),
            ptr::null_mut()
        ));
        assert_eq!(sp_map_iter_next_index(ptr::null(), 0), -1);
        assert_eq!(take_str(sp_map_format(ptr::null())), "{}");
        assert!(sp_map_eq(ptr::null(), ptr::null()));

        let mut map_a = sp_map_new(&raw const INT_DESC, &raw const INT_DESC, 2);
        let mut map_b = sp_map_new(&raw const INT_DESC, &raw const INT_DESC, 2);
        let mut k1 = key_one;
        let mut k2 = key_two;
        sp_map_insert(
            &raw mut map_a,
            (&raw mut k1).cast(),
            (&raw const val_ten).cast(),
            ptr::null_mut(),
        );
        sp_map_insert(
            &raw mut map_b,
            (&raw mut k2).cast(),
            (&raw const val_ten).cast(),
            ptr::null_mut(),
        );
        assert!(!sp_map_eq(map_a, ptr::null()));
        assert!(!sp_map_eq(ptr::null(), map_a));
        assert!(!sp_map_eq(map_a, map_b));

        assert_eq!(
            format_key_error(&*map_a, (&raw const key_two).cast()),
            "KeyError: key '2' not found in map"
        );
        assert_eq!(
            crate::map_ops::validate_live_entry_or_err(&*map_a, -1),
            Err("invalid map entry index")
        );
        assert_eq!(
            crate::map_ops::validate_live_entry_or_err(&*map_a, 99),
            Err("stale or out-of-bounds map iterator index")
        );
        assert!(sp_map_remove(
            &raw mut map_a,
            (&raw const key_one).cast(),
            ptr::null_mut()
        ));
        assert_eq!(
            crate::map_ops::validate_live_entry_or_err(&*map_a, 0),
            Err("stale or out-of-bounds map iterator index")
        );
        assert!(!sp_map_eq(map_a, map_b));

        sp_map_release(map_a);
        sp_map_release(map_b);
    }
}

#[test]
#[should_panic(expected = "sp_map_new: null desc")]
fn map_new_checked_rejects_null_desc() {
    // SAFETY: verifying defensive null panic in `map_new_checked`.
    unsafe {
        let _ = map_new_checked(ptr::null(), &raw const INT_DESC, 0);
    }
}

#[test]
#[should_panic(expected = "sp_map_ensure_unique: null slot")]
fn map_ensure_unique_checked_rejects_null_slot() {
    // SAFETY: verifying defensive null panic in `map_ensure_unique_checked`.
    unsafe {
        map_ensure_unique_checked(ptr::null_mut());
    }
}

#[test]
#[should_panic(expected = "sp_map_ensure_unique: null map")]
fn map_ensure_unique_checked_rejects_null_map() {
    let mut null_map: *mut SpMapHeader = ptr::null_mut();
    // SAFETY: verifying defensive null panic in `map_ensure_unique_checked`.
    unsafe {
        map_ensure_unique_checked(&raw mut null_map);
    }
}

#[test]
#[should_panic(expected = "sp_map_get_checked: null map")]
fn require_map_ref_rejects_null_pointer() {
    // SAFETY: verifying defensive null panic in `require_map_ref`.
    unsafe {
        let _ = require_map_ref(ptr::null(), "sp_map_get_checked");
    }
}

#[repr(C, align(16))]
#[derive(Clone, Copy)]
struct AlignedKeyVal(u64, u64);

#[test]
fn aligned_staging_in_map_insert_overwrite_and_remove() {
    use std::cell::Cell;

    thread_local! {
        static MAP_DROPS: Cell<u64> = const { Cell::new(0) };
    }

    #[allow(clippy::cast_ptr_alignment)]
    unsafe extern "C" fn aligned_eq(lhs: *const u8, rhs: *const u8) -> bool {
        assert_eq!(lhs.align_offset(16), 0, "eq lhs misaligned");
        assert_eq!(rhs.align_offset(16), 0, "eq rhs misaligned");
        // SAFETY: both pointers are verified 16-byte aligned `AlignedKeyVal`s.
        unsafe { (*lhs.cast::<AlignedKeyVal>()).0 == (*rhs.cast::<AlignedKeyVal>()).0 }
    }

    #[allow(clippy::cast_ptr_alignment)]
    unsafe extern "C" fn aligned_hash(elem: *const u8) -> u64 {
        assert_eq!(elem.align_offset(16), 0, "hash elem misaligned");
        // SAFETY: `elem` is verified 16-byte aligned `AlignedKeyVal`.
        unsafe { (*elem.cast::<AlignedKeyVal>()).0 }
    }

    #[allow(clippy::cast_ptr_alignment)]
    unsafe extern "C" fn aligned_release(elem: *mut u8) {
        assert_eq!(elem.align_offset(16), 0, "release elem misaligned");
        // SAFETY: `elem` is verified 16-byte aligned `AlignedKeyVal`.
        let val = unsafe { *elem.cast::<AlignedKeyVal>() };
        MAP_DROPS.with(|sum| sum.set(sum.get() + val.0));
    }

    static ALIGNED_DESC: SpTypeDesc = SpTypeDesc {
        elem_size: std::mem::size_of::<AlignedKeyVal>() as u64,
        elem_align: std::mem::align_of::<AlignedKeyVal>() as u64,
        retain_fn: None,
        release_fn: Some(aligned_release),
        eq_fn: Some(aligned_eq),
        hash_fn: Some(aligned_hash),
        cmp_fn: None,
        fmt_repr_fn: None,
        fmt_str_fn: None,
    };

    MAP_DROPS.with(|sum| sum.set(0));
    // SAFETY: map handle and stack key/value buffers are valid across all calls.
    unsafe {
        let mut map = sp_map_new(&raw const ALIGNED_DESC, &raw const ALIGNED_DESC, 0);
        for key_id in [1_u64, 2, 3, 4, 5] {
            let mut key = AlignedKeyVal(key_id, 0);
            let val = AlignedKeyVal(key_id * 10, 0);
            sp_map_insert(
                &raw mut map,
                (&raw mut key).cast(),
                (&raw const val).cast(),
                ptr::null_mut(),
            );
        }
        let mut k1 = AlignedKeyVal(1, 0);
        let v1_new = AlignedKeyVal(100, 0);
        sp_map_insert(
            &raw mut map,
            (&raw mut k1).cast(),
            (&raw const v1_new).cast(),
            ptr::null_mut(),
        );
        let k2 = AlignedKeyVal(2, 0);
        assert!(sp_map_remove(
            &raw mut map,
            (&raw const k2).cast(),
            ptr::null_mut()
        ));
        sp_map_release(map);
    }
    assert_eq!(
        MAP_DROPS.with(Cell::get),
        1 + 10 + 2 + 20 + 1 + 100 + 3 + 30 + 4 + 40 + 5 + 50
    );
}
