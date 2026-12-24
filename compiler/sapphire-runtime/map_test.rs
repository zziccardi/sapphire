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
