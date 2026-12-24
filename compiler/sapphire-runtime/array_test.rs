use std::ptr;

use super::*;
use crate::string::{sp_string_as_str, sp_string_new_from_str, sp_string_release, SpStringHeader};
use crate::type_desc::{
    sp_td_float_cmp, sp_td_float_eq, sp_td_float_fmt, sp_td_float_hash, sp_td_int_cmp,
    sp_td_int_eq, sp_td_int_fmt, sp_td_int_hash, SpTypeDesc, SP_STRING_TYPE_DESC,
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

fn take_str(ptr_val: *mut SpStringHeader) -> String {
    // SAFETY: `ptr_val` is a valid owned `SpStringHeader`.
    let out = unsafe { sp_string_as_str(ptr_val) }.to_string();
    // SAFETY: releases the owned string after copying to Rust `String`.
    unsafe { sp_string_release(ptr_val) };
    out
}

#[test]
fn cow_isolation_push_pop_insert_remove_swap_and_slice() {
    let init = [10_i64, 20, 30];
    // SAFETY: all handles and stack buffers are valid for the test's lifetime.
    unsafe {
        let mut a = sp_array_from_raw(&raw const INT_DESC, init.as_ptr().cast::<u8>(), 3, false);
        let mut b = sp_array_retain(a);

        let val = 99_i64;
        sp_array_set_checked(&raw mut b, 1, (&raw const val).cast::<u8>());

        let mut out_a = 0_i64;
        let mut out_b = 0_i64;
        sp_array_get_checked(a, 1, (&raw mut out_a).cast::<u8>());
        sp_array_get_checked(b, 1, (&raw mut out_b).cast::<u8>());
        assert_eq!(out_a, 20);
        assert_eq!(out_b, 99);

        let forty = 40_i64;
        let mut pushed = 0_i64;
        sp_array_push(
            &raw mut a,
            (&raw const forty).cast::<u8>(),
            (&raw mut pushed).cast::<u8>(),
        );
        assert_eq!(pushed, 40);
        assert_eq!(sp_array_size(a), 4);
        assert!(sp_array_contains(a, (&raw const forty).cast::<u8>()));

        let five = 5_i64;
        sp_array_insert(
            &raw mut a,
            0,
            (&raw const five).cast::<u8>(),
            ptr::null_mut(),
        );
        assert_eq!(take_str(sp_array_format(a)), "[5, 10, 20, 30, 40]");

        let mut removed = 0_i64;
        assert!(sp_array_remove(
            &raw mut a,
            -2,
            (&raw mut removed).cast::<u8>()
        ));
        assert_eq!(removed, 30);

        sp_array_swap(&raw mut a, 0, -1);
        sp_array_swap(&raw mut a, 0, 100);
        assert_eq!(take_str(sp_array_format(a)), "[40, 10, 20, 5]");

        let mid = sp_array_slice(a, 1, true, 3);
        assert_eq!(take_str(sp_array_format(mid)), "[10, 20]");
        let tail = sp_array_slice(a, -2, false, 0);
        assert_eq!(take_str(sp_array_format(tail)), "[20, 5]");

        let mut popped = 0_i64;
        assert!(sp_array_pop(&raw mut a, (&raw mut popped).cast::<u8>()));
        assert_eq!(popped, 5);
        sp_array_clear(&raw mut a);
        assert!(sp_array_empty(a));
        assert!(!sp_array_pop(&raw mut a, (&raw mut popped).cast::<u8>()));

        sp_array_release(a);
        sp_array_release(b);
        sp_array_release(mid);
        sp_array_release(tail);
    }
}

#[test]
fn sort_nan_ordering_reverse_join_and_string_split() {
    let raw_floats = [3.0_f64, f64::NAN, 1.0, 2.0, f64::NAN];
    // SAFETY: all handles and stack buffers are valid for the test's lifetime.
    unsafe {
        let mut floats = sp_array_from_raw(
            &raw const FLOAT_DESC,
            raw_floats.as_ptr().cast::<u8>(),
            5,
            false,
        );
        let asc = sp_array_sort(&raw mut floats, false, false);
        assert_eq!(take_str(sp_array_format(asc)), "[1.0, 2.0, 3.0, nan, nan]");
        let desc = sp_array_sort(&raw mut floats, true, true);
        assert_eq!(take_str(sp_array_format(desc)), "[nan, nan, 3.0, 2.0, 1.0]");
        assert!(ptr::eq(floats, desc));
        assert!(!sp_array_eq(floats, desc));

        let text = sp_string_new_from_str("alpha beta  gamma");
        let words = sp_string_split(text, false, ptr::null());
        assert_eq!(sp_array_size(words), 3);
        let comma = sp_string_new_from_str(",");
        assert_eq!(
            take_str(sp_array_join(words, true, comma)),
            "alpha,beta,gamma"
        );

        let utf8 = sp_string_new_from_str("Aé");
        let empty_sep = sp_string_new_from_str("");
        let chars = sp_string_split(utf8, true, empty_sep);
        assert_eq!(sp_array_size(chars), 2);
        assert_eq!(take_str(sp_array_format(chars)), "['A', 'é']");

        let mut words_mut = words;
        let rev = sp_array_reverse(&raw mut words_mut, false);
        assert_eq!(take_str(sp_array_format(rev)), "['gamma', 'beta', 'alpha']");

        sp_array_release(floats);
        sp_array_release(asc);
        sp_array_release(desc);
        sp_array_release(words_mut);
        sp_array_release(chars);
        sp_array_release(rev);
        sp_string_release(text);
        sp_string_release(comma);
        sp_string_release(utf8);
        sp_string_release(empty_sep);
    }
}

#[test]
fn string_array_retains_and_releases_cleanly() {
    // SAFETY: all handles and stack buffers are valid for the test's lifetime.
    unsafe {
        let mut arr = sp_array_new(&raw const SP_STRING_TYPE_DESC, 0);
        let s1 = sp_string_new_from_str("hello");
        sp_array_push(&raw mut arr, (&raw const s1).cast::<u8>(), ptr::null_mut());
        let mut clone = sp_array_retain(arr);
        let s2 = sp_string_new_from_str("world");
        sp_array_set_checked(&raw mut clone, 0, (&raw const s2).cast::<u8>());
        assert_eq!(take_str(sp_array_format(arr)), "['hello']");
        assert_eq!(take_str(sp_array_format(clone)), "['world']");
        sp_array_release(arr);
        sp_array_release(clone);
    }
}

#[test]
fn pop_and_remove_with_null_out_elem_release_elements_and_sort_by_survives_reentrancy() {
    use std::sync::atomic::{AtomicI64, Ordering};

    static DROP_SUM: AtomicI64 = AtomicI64::new(0);

    unsafe extern "C" fn track_drop(ptr: *mut u8) {
        let val = unsafe { ptr.cast::<i64>().read_unaligned() };
        DROP_SUM.fetch_add(val, Ordering::SeqCst);
    }

    static TRACKED_DESC: SpTypeDesc = SpTypeDesc {
        elem_size: std::mem::size_of::<i64>() as u64,
        elem_align: std::mem::align_of::<i64>() as u64,
        retain_fn: None,
        release_fn: Some(track_drop),
        eq_fn: Some(sp_td_int_eq),
        hash_fn: Some(sp_td_int_hash),
        cmp_fn: Some(sp_td_int_cmp),
        fmt_repr_fn: Some(sp_td_int_fmt),
        fmt_str_fn: Some(sp_td_int_fmt),
    };

    unsafe extern "C" fn mutating_cmp(
        a: *const u8,
        b: *const u8,
        _fn_ptr: *const u8,
        env: *mut u8,
    ) -> i64 {
        #[allow(clippy::cast_ptr_alignment)]
        let slot = env.cast::<*mut SpArrayHeader>();
        if sp_array_size(*slot) > 1 {
            let _ = sp_array_pop(slot, ptr::null_mut());
        }
        let lhs = a.cast::<i64>().read_unaligned();
        let rhs = b.cast::<i64>().read_unaligned();
        lhs.cmp(&rhs) as i64
    }

    DROP_SUM.store(0, Ordering::SeqCst);
    unsafe {
        let mut arr = sp_array_new(&raw const TRACKED_DESC, 4);
        for val in [10_i64, 20, 30, 40] {
            sp_array_push(&raw mut arr, (&raw const val).cast::<u8>(), ptr::null_mut());
        }
        assert!(sp_array_pop(&raw mut arr, ptr::null_mut()));
        assert_eq!(DROP_SUM.load(Ordering::SeqCst), 40);
        assert!(sp_array_remove(&raw mut arr, 0, ptr::null_mut()));
        assert_eq!(DROP_SUM.load(Ordering::SeqCst), 50);

        let slot_ptr = sp_array_elem_ptr_mut(&raw mut arr, 0);
        sp_array_set_checked(&raw mut arr, 0, slot_ptr);
        assert_eq!(DROP_SUM.load(Ordering::SeqCst), 50);

        sp_array_release(arr);
        assert_eq!(DROP_SUM.load(Ordering::SeqCst), 100);

        let mut nums = sp_array_new(&raw const INT_DESC, 4);
        for val in [3_i64, 1, 2, 0] {
            sp_array_push(
                &raw mut nums,
                (&raw const val).cast::<u8>(),
                ptr::null_mut(),
            );
        }
        let env_ptr = (&raw mut nums).cast::<u8>();
        let sorted = crate::array_ops::sp_array_sort_by(
            &raw mut nums,
            mutating_cmp,
            ptr::null(),
            env_ptr,
            false,
            true,
        );
        assert_eq!(take_str(sp_array_format(sorted)), "[0, 1, 2, 3]");
        sp_array_release(sorted);
        sp_array_release(nums);
    }
}
