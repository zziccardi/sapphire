//! Miri-verified unit tests for `SpTypeDesc` callbacks and string repr helpers.

use std::ptr;

use super::*;
use crate::array::{sp_array_format, sp_array_from_raw, sp_array_new, sp_array_push};
use crate::map::{sp_map_insert, sp_map_new};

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

static ARRAY_OF_INT_DESC: SpTypeDesc = SpTypeDesc {
    elem_size: std::mem::size_of::<*mut SpArrayHeader>() as u64,
    elem_align: std::mem::align_of::<*mut SpArrayHeader>() as u64,
    retain_fn: Some(sp_td_array_retain),
    release_fn: Some(sp_td_array_release),
    eq_fn: Some(sp_td_array_eq),
    hash_fn: None,
    cmp_fn: None,
    fmt_repr_fn: Some(sp_td_array_fmt),
    fmt_str_fn: Some(sp_td_array_fmt),
};

static MAP_ELEM_DESC: SpTypeDesc = SpTypeDesc {
    elem_size: std::mem::size_of::<*mut SpMapHeader>() as u64,
    elem_align: std::mem::align_of::<*mut SpMapHeader>() as u64,
    retain_fn: Some(sp_td_map_retain),
    release_fn: Some(sp_td_map_release),
    eq_fn: Some(sp_td_map_eq),
    hash_fn: None,
    cmp_fn: None,
    fmt_repr_fn: Some(sp_td_map_fmt),
    fmt_str_fn: Some(sp_td_map_fmt),
};

fn take_str(ptr_val: *mut SpStringHeader) -> String {
    // SAFETY: `ptr_val` is an owned `SpStringHeader`.
    let out = unsafe { sp_string_as_str(ptr_val) }.to_string();
    // SAFETY: releases the owned string after copying.
    unsafe { sp_string_release(ptr_val) };
    out
}

#[test]
fn format_repr_string_and_string_none_match_python_conventions() {
    // SAFETY: handles are created and released within this test.
    unsafe {
        assert_eq!(take_str(sp_string_none()), "None");
        assert_eq!(take_str(sp_format_repr_string(ptr::null())), "''");

        let plain = sp_string_new_from_str("hello");
        assert_eq!(take_str(sp_format_repr_string(plain)), "'hello'");

        let single_quote = sp_string_new_from_str("it's");
        assert_eq!(take_str(sp_format_repr_string(single_quote)), "\"it's\"");

        let both_quotes = sp_string_new_from_str("a'b\"c\\\n\r\t");
        assert_eq!(
            take_str(sp_format_repr_string(both_quotes)),
            r#"'a\'b"c\\\n\r\t'"#
        );

        for handle in [plain, single_quote, both_quotes] {
            sp_string_release(handle);
        }
    }
}

#[test]
fn fallback_type_desc_methods_and_layout_helpers() {
    assert_eq!(align_up(5, 0), 5);
    assert_eq!(align_up(5, 1), 5);
    assert_eq!(align_up(8, 8), 8);
    assert_eq!(align_up(5, 8), 8);
    assert!(!dangling_aligned(0).is_null());

    let raw_desc = SpTypeDesc {
        elem_size: 4,
        elem_align: 0,
        retain_fn: None,
        release_fn: None,
        eq_fn: None,
        hash_fn: None,
        cmp_fn: None,
        fmt_repr_fn: None,
        fmt_str_fn: None,
    };
    assert_eq!(raw_desc.align(), 1);

    let zst_desc = SpTypeDesc {
        elem_size: 0,
        elem_align: 1,
        retain_fn: None,
        release_fn: None,
        eq_fn: None,
        hash_fn: None,
        cmp_fn: None,
        fmt_repr_fn: None,
        fmt_str_fn: None,
    };

    let lhs: u32 = 42;
    let rhs: u32 = 42;
    let diff: u32 = 99;
    // SAFETY: stack buffers match `raw_desc` size; ZST never dereferences pointers.
    unsafe {
        assert!(raw_desc.eq_elem((&raw const lhs).cast(), (&raw const rhs).cast()));
        assert!(!raw_desc.eq_elem((&raw const lhs).cast(), (&raw const diff).cast()));
        assert_eq!(
            raw_desc.hash_elem((&raw const lhs).cast()),
            raw_desc.hash_elem((&raw const rhs).cast())
        );
        assert_eq!(
            raw_desc.cmp_elem((&raw const lhs).cast(), (&raw const diff).cast()),
            0
        );
        assert_eq!(
            take_str(raw_desc.fmt_str_elem((&raw const lhs).cast())),
            "<value>"
        );
        assert!(zst_desc.eq_elem(ptr::dangling(), ptr::dangling()));
        assert_eq!(zst_desc.hash_elem(ptr::dangling()), 0);
    }
}

#[test]
fn bool_type_desc_callbacks_cover_truthiness_hash_cmp_fmt() {
    let b_false = 0_u8;
    let b_true = 1_u8;
    let b_nonzero = 2_u8;
    // SAFETY: stack booleans match callback element sizes.
    unsafe {
        assert!(sp_td_bool_eq(&raw const b_true, &raw const b_nonzero));
        assert!(!sp_td_bool_eq(&raw const b_false, &raw const b_true));
        assert_eq!(
            sp_td_bool_hash(&raw const b_true),
            sp_td_bool_hash(&raw const b_nonzero)
        );
        assert_ne!(
            sp_td_bool_hash(&raw const b_false),
            sp_td_bool_hash(&raw const b_true)
        );
        assert_eq!(sp_td_bool_cmp(&raw const b_false, &raw const b_true), -1);
        assert_eq!(sp_td_bool_cmp(&raw const b_true, &raw const b_false), 1);
        assert_eq!(sp_td_bool_cmp(&raw const b_true, &raw const b_nonzero), 0);
        assert_eq!(take_str(sp_td_bool_fmt(&raw const b_true)), "true");
        assert_eq!(take_str(sp_td_bool_fmt(&raw const b_false)), "false");
    }
}

#[test]
fn float_type_desc_callbacks_handle_zero_nan_and_inf() {
    let pos_zero = 0.0_f64;
    let neg_zero = -0.0_f64;
    let one = 1.0_f64;
    let nan = f64::NAN;
    let pos_inf = f64::INFINITY;
    let neg_inf = f64::NEG_INFINITY;
    // SAFETY: stack floats match callback element sizes.
    unsafe {
        assert!(sp_td_float_eq(
            (&raw const pos_zero).cast(),
            (&raw const neg_zero).cast()
        ));
        assert!(!sp_td_float_eq(
            (&raw const nan).cast(),
            (&raw const nan).cast()
        ));
        assert_eq!(
            sp_td_float_hash((&raw const pos_zero).cast()),
            sp_td_float_hash((&raw const neg_zero).cast())
        );
        assert_eq!(float_hash_or_err(f64::NAN), Err("Map key cannot be NaN"));
        assert_ne!(
            sp_td_float_hash((&raw const pos_inf).cast()),
            sp_td_float_hash((&raw const neg_inf).cast())
        );

        assert_eq!(
            sp_td_float_cmp((&raw const nan).cast(), (&raw const nan).cast()),
            0
        );
        assert_eq!(
            sp_td_float_cmp((&raw const nan).cast(), (&raw const one).cast()),
            1
        );
        assert_eq!(
            sp_td_float_cmp((&raw const one).cast(), (&raw const nan).cast()),
            -1
        );
        assert_eq!(
            sp_td_float_cmp((&raw const neg_inf).cast(), (&raw const pos_inf).cast()),
            -1
        );
        assert_eq!(
            sp_td_float_cmp((&raw const pos_inf).cast(), (&raw const one).cast()),
            1
        );
        assert_eq!(
            sp_td_float_cmp((&raw const one).cast(), (&raw const one).cast()),
            0
        );

        assert_eq!(
            take_str(sp_td_float_fmt((&raw const pos_inf).cast())),
            "inf"
        );
        assert_eq!(
            take_str(sp_td_float_fmt((&raw const neg_inf).cast())),
            "-inf"
        );
        assert_eq!(take_str(sp_td_float_fmt((&raw const nan).cast())), "nan");
    }
}

#[test]
fn string_type_desc_callbacks_cover_retain_release_cmp_hash_and_fmt() {
    // SAFETY: owned `SpStringHeader` handles are retained and released cleanly.
    unsafe {
        let mut s_alpha = sp_string_new_from_str("alpha");
        let mut s_beta = sp_string_new_from_str("beta");
        let mut s_alpha2 = sp_string_new_from_str("alpha");

        sp_td_str_retain((&raw const s_alpha).cast());
        assert!(sp_td_str_eq(
            (&raw const s_alpha).cast(),
            (&raw const s_alpha2).cast()
        ));
        assert!(!sp_td_str_eq(
            (&raw const s_alpha).cast(),
            (&raw const s_beta).cast()
        ));
        assert_eq!(
            sp_td_str_hash((&raw const s_alpha).cast()),
            sp_td_str_hash((&raw const s_alpha2).cast())
        );
        assert!(sp_td_str_cmp((&raw const s_alpha).cast(), (&raw const s_beta).cast()) < 0);
        assert_eq!(
            sp_td_str_cmp((&raw const s_alpha).cast(), (&raw const s_alpha2).cast()),
            0
        );
        assert_eq!(
            take_str(sp_td_str_fmt_repr((&raw const s_alpha).cast())),
            "'alpha'"
        );
        assert_eq!(
            take_str(sp_td_str_fmt_str((&raw const s_alpha).cast())),
            "alpha"
        );

        // Release retained copy plus all three initial handles.
        sp_td_str_release((&raw mut s_alpha).cast());
        sp_td_str_release((&raw mut s_alpha).cast());
        sp_td_str_release((&raw mut s_beta).cast());
        sp_td_str_release((&raw mut s_alpha2).cast());
    }
}

#[test]
fn array_and_map_type_desc_callbacks_handle_nested_collections() {
    let raw_a = [1_i64, 2];
    let raw_b = [1_i64, 2];
    // SAFETY: nested containers own their element handles and release them deterministically.
    unsafe {
        let inner_a = sp_array_from_raw(&raw const INT_DESC, raw_a.as_ptr().cast(), 2, false);
        let inner_b = sp_array_from_raw(&raw const INT_DESC, raw_b.as_ptr().cast(), 2, false);
        assert!(sp_td_array_eq(
            (&raw const inner_a).cast(),
            (&raw const inner_b).cast()
        ));
        assert_eq!(
            take_str(sp_td_array_fmt((&raw const inner_a).cast())),
            "[1, 2]"
        );

        let mut outer_arr = sp_array_new(&raw const ARRAY_OF_INT_DESC, 1);
        sp_array_push(
            &raw mut outer_arr,
            (&raw const inner_a).cast(),
            ptr::null_mut(),
        );
        let mut outer_cow = sp_array_retain(outer_arr);
        sp_array_push(
            &raw mut outer_cow,
            (&raw const inner_b).cast(),
            ptr::null_mut(),
        );
        assert_eq!(take_str(sp_array_format(outer_cow)), "[[1, 2], [1, 2]]");

        let mut map_a = sp_map_new(&raw const INT_DESC, &raw const INT_DESC, 2);
        let mut map_b = sp_map_new(&raw const INT_DESC, &raw const INT_DESC, 2);
        let mut k = 1_i64;
        let v = 10_i64;
        sp_map_insert(
            &raw mut map_a,
            (&raw mut k).cast(),
            (&raw const v).cast(),
            ptr::null_mut(),
        );
        sp_map_insert(
            &raw mut map_b,
            (&raw mut k).cast(),
            (&raw const v).cast(),
            ptr::null_mut(),
        );
        assert!(sp_td_map_eq(
            (&raw const map_a).cast(),
            (&raw const map_b).cast()
        ));
        assert_eq!(
            take_str(sp_td_map_fmt((&raw const map_a).cast())),
            "{1: 10}"
        );

        let mut map_arr = sp_array_new(&raw const MAP_ELEM_DESC, 1);
        sp_array_push(&raw mut map_arr, (&raw const map_a).cast(), ptr::null_mut());
        let mut map_arr_cow = sp_array_retain(map_arr);
        sp_array_push(
            &raw mut map_arr_cow,
            (&raw const map_b).cast(),
            ptr::null_mut(),
        );
        assert_eq!(take_str(sp_array_format(map_arr_cow)), "[{1: 10}, {1: 10}]");

        sp_array_release(outer_arr);
        sp_array_release(outer_cow);
        sp_array_release(map_arr);
        sp_array_release(map_arr_cow);
    }
}

#[test]
#[should_panic(expected = "invalid demo payload layout")]
fn header_payload_layout_rejects_non_power_of_two_align() {
    let _ = header_payload_layout::<u64>(8, 3, "demo");
}

#[test]
#[should_panic(expected = "demo block layout overflow")]
fn header_payload_layout_rejects_combined_size_overflow() {
    let max_aligned = (isize::MAX as u64) - 7;
    let _ = header_payload_layout::<u64>(max_aligned, 8, "demo");
}
