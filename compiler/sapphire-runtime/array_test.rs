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

unsafe extern "C" fn zst_eq(_lhs: *const u8, _rhs: *const u8) -> bool {
    true
}

unsafe extern "C" fn zst_fmt(_elem: *const u8) -> *mut SpStringHeader {
    sp_string_new_from_str("()")
}

static ZST_DESC: SpTypeDesc = SpTypeDesc {
    elem_size: 0,
    elem_align: 1,
    retain_fn: None,
    release_fn: None,
    eq_fn: Some(zst_eq),
    hash_fn: None,
    cmp_fn: None,
    fmt_repr_fn: Some(zst_fmt),
    fmt_str_fn: Some(zst_fmt),
};

#[test]
fn ensure_unique_detaches_shared_array_and_preserves_unique_handle() {
    let init = [1_i64, 2, 3];
    // SAFETY: all handles and stack buffers are valid for the test's lifetime.
    unsafe {
        let mut orig = sp_array_from_raw(&raw const INT_DESC, init.as_ptr().cast::<u8>(), 3, false);
        let orig_ptr = orig;
        sp_array_ensure_unique(&raw mut orig);
        assert!(ptr::eq(orig, orig_ptr));
        assert_eq!((*orig).refcount.get(), 1);

        let mut shared = sp_array_retain(orig);
        assert_eq!((*orig).refcount.get(), 2);
        sp_array_ensure_unique(&raw mut shared);
        assert!(!ptr::eq(orig, shared));
        assert_eq!((*orig).refcount.get(), 1);
        assert_eq!((*shared).refcount.get(), 1);
        assert!(sp_array_eq(orig, shared));

        sp_array_release(orig);
        sp_array_release(shared);
    }
}

#[test]
fn first_last_and_get_opt_cover_empty_bounds_and_rc_strings() {
    // SAFETY: all handles and stack buffers are valid for the test's lifetime.
    unsafe {
        let mut out_int = 0_i64;
        assert!(!sp_array_get_opt(
            ptr::null(),
            0,
            (&raw mut out_int).cast::<u8>()
        ));
        assert!(!sp_array_first(
            ptr::null(),
            (&raw mut out_int).cast::<u8>()
        ));
        assert!(!sp_array_last(ptr::null(), (&raw mut out_int).cast::<u8>()));

        let empty = sp_array_new(&raw const INT_DESC, 0);
        assert!(!sp_array_first(empty, (&raw mut out_int).cast::<u8>()));
        assert!(!sp_array_last(empty, (&raw mut out_int).cast::<u8>()));
        assert!(!sp_array_get_opt(empty, 0, (&raw mut out_int).cast::<u8>()));
        sp_array_release(empty);

        let mut words = sp_array_new(&raw const SP_STRING_TYPE_DESC, 2);
        for text in ["first", "middle", "last"] {
            let item = sp_string_new_from_str(text);
            sp_array_push(
                &raw mut words,
                (&raw const item).cast::<u8>(),
                ptr::null_mut(),
            );
        }

        let mut fetched: *mut SpStringHeader = ptr::null_mut();
        assert!(sp_array_first(words, (&raw mut fetched).cast::<u8>()));
        assert_eq!(take_str(fetched), "first");
        assert!(sp_array_last(words, (&raw mut fetched).cast::<u8>()));
        assert_eq!(take_str(fetched), "last");
        assert!(sp_array_get_opt(words, 1, (&raw mut fetched).cast::<u8>()));
        assert_eq!(take_str(fetched), "middle");
        assert!(!sp_array_get_opt(
            words,
            -1,
            (&raw mut fetched).cast::<u8>()
        ));
        assert!(!sp_array_get_opt(words, 3, (&raw mut fetched).cast::<u8>()));

        sp_array_release(words);
    }
}

#[test]
#[allow(clippy::cast_ptr_alignment)]
fn elem_ptr_const_and_get_ptr_mut_handle_cow_bounds_and_zst() {
    let init = [10_i64, 20, 30];
    // SAFETY: all handles and stack buffers are valid for the test's lifetime.
    unsafe {
        let orig = sp_array_from_raw(&raw const INT_DESC, init.as_ptr().cast::<u8>(), 3, false);
        let mut shared = sp_array_retain(orig);

        // Read-only element pointer must NOT detach a shared CoW array.
        let const_ptr = sp_array_elem_ptr_const(shared, 1);
        assert_eq!(const_ptr.cast::<i64>().read(), 20);
        assert_eq!((*orig).refcount.get(), 2);

        // Out-of-bounds mutable optional lookup still detaches and returns null.
        assert!(sp_array_get_ptr_mut(&raw mut shared, -1).is_null());
        assert!(!ptr::eq(orig, shared));
        assert!(sp_array_get_ptr_mut(&raw mut shared, 3).is_null());

        let mut_ptr = ptr::NonNull::new(sp_array_get_ptr_mut(&raw mut shared, 1)).unwrap();
        mut_ptr.cast::<i64>().write(99);
        assert_eq!(sp_array_elem_ptr_const(orig, 1).cast::<i64>().read(), 20);
        assert_eq!(sp_array_elem_ptr_const(shared, 1).cast::<i64>().read(), 99);

        let mut zst = sp_array_from_raw(&raw const ZST_DESC, ptr::dangling::<u8>(), 2, false);
        assert!(!sp_array_elem_ptr_const(zst, 0).is_null());
        assert!(!sp_array_get_ptr_mut(&raw mut zst, 1).is_null());
        assert!(sp_array_get_ptr_mut(&raw mut zst, 2).is_null());

        sp_array_release(orig);
        sp_array_release(shared);
        sp_array_release(zst);
    }
}

#[test]
fn zst_array_lifecycle_push_insert_set_remove_swap_clear_and_slice() {
    let unit = 0_u8;
    // SAFETY: ZST operations never read/write payload bytes; handles stay valid.
    unsafe {
        let mut arr = sp_array_new(&raw const ZST_DESC, 0);
        sp_array_clear(&raw mut arr);
        sp_array_push(&raw mut arr, &raw const unit, ptr::null_mut());
        sp_array_push(&raw mut arr, &raw const unit, ptr::null_mut());
        sp_array_insert(&raw mut arr, 0, &raw const unit, ptr::null_mut());
        assert_eq!(sp_array_size(arr), 3);
        sp_array_set_checked(&raw mut arr, 1, &raw const unit);
        sp_array_swap(&raw mut arr, 0, 2);
        sp_array_swap(&raw mut arr, 1, 1);
        assert_eq!(take_str(sp_array_format(arr)), "[(), (), ()]");

        let sliced = sp_array_slice(arr, 1, true, 3);
        assert_eq!(sp_array_size(sliced), 2);
        let empty_slice = sp_array_slice(arr, 2, true, 1);
        assert!(sp_array_empty(empty_slice));

        assert!(sp_array_remove(&raw mut arr, 0, ptr::null_mut()));
        assert!(!sp_array_remove(&raw mut arr, 99, ptr::null_mut()));
        assert!(sp_array_pop(&raw mut arr, ptr::null_mut()));
        sp_array_clear(&raw mut arr);
        assert!(sp_array_empty(arr));

        sp_array_release(arr);
        sp_array_release(sliced);
        sp_array_release(empty_slice);
    }
}

#[test]
fn array_null_handles_and_eq_branches() {
    let init_a = [1_i64, 2];
    let init_b = [1_i64, 3];
    let init_c = [1_i64];
    // SAFETY: null checks and valid array handles are exercised cleanly.
    unsafe {
        assert!(sp_array_retain(ptr::null_mut()).is_null());
        sp_array_release(ptr::null_mut());
        assert_eq!(sp_array_size(ptr::null()), 0);
        assert!(sp_array_empty(ptr::null()));
        assert!(!sp_array_contains(
            ptr::null(),
            init_a.as_ptr().cast::<u8>()
        ));
        assert_eq!(take_str(sp_array_format(ptr::null())), "[]");
        assert!(sp_array_eq(ptr::null(), ptr::null()));

        let arr_a = sp_array_from_raw(&raw const INT_DESC, init_a.as_ptr().cast::<u8>(), 2, false);
        let arr_b = sp_array_from_raw(&raw const INT_DESC, init_b.as_ptr().cast::<u8>(), 2, false);
        let arr_c = sp_array_from_raw(&raw const INT_DESC, init_c.as_ptr().cast::<u8>(), 1, false);
        assert!(!sp_array_eq(arr_a, ptr::null()));
        assert!(!sp_array_eq(ptr::null(), arr_a));
        assert!(!sp_array_eq(arr_a, arr_c));
        assert!(!sp_array_eq(arr_a, arr_b));
        assert!(sp_array_eq(arr_a, arr_a));

        sp_array_release(arr_a);
        sp_array_release(arr_b);
        sp_array_release(arr_c);
    }
}

#[test]
#[allow(clippy::cast_ptr_alignment)]
fn array_deep_copy_handles_custom_thunk_rc_strings_and_zst() {
    unsafe extern "C" fn double_int(src: *const u8, dst: *mut u8) {
        // SAFETY: aligned `i64` source and destination slots.
        unsafe { dst.cast::<i64>().write(src.cast::<i64>().read() * 2) };
    }

    unsafe extern "C" fn retain_str_elem(src: *const u8, dst: *mut u8) {
        // SAFETY: aligned `*mut SpStringHeader` source and destination slots.
        unsafe {
            let original = src.cast::<*mut SpStringHeader>().read();
            let retained = crate::string::sp_string_retain(original);
            dst.cast::<*mut SpStringHeader>().write(retained);
        }
    }

    unsafe extern "C" fn noop_zst(_src: *const u8, _dst: *mut u8) {}

    let nums_raw = [4_i64, 5, 6];
    // SAFETY: all handles and thunks match their element descriptors.
    unsafe {
        let nums = sp_array_from_raw(
            &raw const INT_DESC,
            nums_raw.as_ptr().cast::<u8>(),
            3,
            false,
        );
        let doubled = crate::array_ops::sp_array_deep_copy(nums, double_int);
        assert_eq!(take_str(sp_array_format(doubled)), "[8, 10, 12]");

        let mut strs = sp_array_new(&raw const SP_STRING_TYPE_DESC, 2);
        for word in ["alpha", "beta"] {
            let item = sp_string_new_from_str(word);
            sp_array_push(
                &raw mut strs,
                (&raw const item).cast::<u8>(),
                ptr::null_mut(),
            );
        }
        let cloned_strs = crate::array_ops::sp_array_deep_copy(strs, retain_str_elem);
        assert_eq!(take_str(sp_array_format(cloned_strs)), "['alpha', 'beta']");

        let zst = sp_array_from_raw(&raw const ZST_DESC, ptr::dangling::<u8>(), 2, false);
        let cloned_zst = crate::array_ops::sp_array_deep_copy(zst, noop_zst);
        assert_eq!(sp_array_size(cloned_zst), 2);

        sp_array_release(nums);
        sp_array_release(doubled);
        sp_array_release(strs);
        sp_array_release(cloned_strs);
        sp_array_release(zst);
        sp_array_release(cloned_zst);
    }
}

#[test]
fn raw_array_reverse_contains_swap_and_slice_cover_ints_strings_and_zst() {
    let mut nums = [1_i64, 2, 3, 4];
    let target = 3_i64;
    let missing = 99_i64;
    // SAFETY: stack buffers hold initialized elements matching their descriptors.
    unsafe {
        crate::array_ops::sp_raw_array_reverse(&raw const INT_DESC, nums.as_mut_ptr().cast(), 4);
        assert_eq!(nums, [4, 3, 2, 1]);
        assert!(sp_raw_array_contains(
            &raw const INT_DESC,
            nums.as_ptr().cast(),
            4,
            (&raw const target).cast(),
        ));
        assert!(!sp_raw_array_contains(
            &raw const INT_DESC,
            nums.as_ptr().cast(),
            4,
            (&raw const missing).cast(),
        ));

        sp_raw_array_swap(&raw const INT_DESC, nums.as_mut_ptr().cast(), 4, 0, -1);
        sp_raw_array_swap(&raw const INT_DESC, nums.as_mut_ptr().cast(), 4, 1, 1);
        sp_raw_array_swap(&raw const INT_DESC, nums.as_mut_ptr().cast(), 4, 9, 0);
        sp_raw_array_swap(&raw const INT_DESC, nums.as_mut_ptr().cast(), 4, 0, 9);
        assert_eq!(nums, [1, 3, 2, 4]);

        let mut words = [
            sp_string_new_from_str("one"),
            sp_string_new_from_str("two"),
            sp_string_new_from_str("three"),
        ];
        let sliced = sp_raw_array_slice(
            &raw const SP_STRING_TYPE_DESC,
            words.as_ptr().cast(),
            3,
            1,
            false,
            0,
        );
        assert_eq!(take_str(sp_array_format(sliced)), "['two', 'three']");
        let empty_slice =
            sp_raw_array_slice(&raw const INT_DESC, nums.as_ptr().cast(), 4, 3, true, 1);
        assert!(sp_array_empty(empty_slice));

        let zst_slice =
            sp_raw_array_slice(&raw const ZST_DESC, ptr::dangling::<u8>(), 2, 0, true, 2);
        assert_eq!(sp_array_size(zst_slice), 2);
        assert!(sp_raw_array_contains(
            &raw const ZST_DESC,
            ptr::dangling::<u8>(),
            1,
            ptr::dangling::<u8>(),
        ));

        sp_array_release(sliced);
        sp_array_release(empty_slice);
        sp_array_release(zst_slice);
        for word in &mut words {
            sp_string_release(*word);
        }
    }
}

#[test]
fn raw_array_join_and_format_cover_empty_multi_and_zst() {
    let nums = [10_i64, 20, 30];
    // SAFETY: stack buffers and handles remain valid across all calls.
    unsafe {
        assert_eq!(
            take_str(sp_raw_array_join(
                &raw const INT_DESC,
                nums.as_ptr().cast(),
                0,
                false,
                ptr::null(),
            )),
            ""
        );
        assert_eq!(
            take_str(sp_raw_array_join(
                &raw const INT_DESC,
                nums.as_ptr().cast(),
                3,
                false,
                ptr::null(),
            )),
            "10, 20, 30"
        );
        let dash = sp_string_new_from_str("-");
        assert_eq!(
            take_str(sp_raw_array_join(
                &raw const INT_DESC,
                nums.as_ptr().cast(),
                3,
                true,
                dash,
            )),
            "10-20-30"
        );
        assert_eq!(
            take_str(sp_raw_array_join(
                &raw const ZST_DESC,
                ptr::dangling::<u8>(),
                2,
                false,
                ptr::null(),
            )),
            "(), ()"
        );
        assert_eq!(
            take_str(sp_raw_array_format(
                &raw const INT_DESC,
                nums.as_ptr().cast(),
                3
            )),
            "[10, 20, 30]"
        );
        assert_eq!(
            take_str(sp_raw_array_format(
                &raw const ZST_DESC,
                ptr::dangling::<u8>(),
                2
            )),
            "[(), ()]"
        );
        sp_string_release(dash);
    }
}

#[test]
fn in_place_reverse_sort_by_and_split_with_delimiter() {
    unsafe extern "C" fn cmp_i64(
        lhs: *const u8,
        rhs: *const u8,
        _fn_ptr: *const u8,
        _env: *mut u8,
    ) -> i64 {
        let a = unsafe { lhs.cast::<i64>().read_unaligned() };
        let b = unsafe { rhs.cast::<i64>().read_unaligned() };
        a.cmp(&b) as i64
    }

    let nums = [10_i64, 20, 30];
    // SAFETY: stack buffers and handles remain valid across all calls.
    unsafe {
        let mut arr = sp_array_from_raw(&raw const INT_DESC, nums.as_ptr().cast(), 3, false);
        let rev = sp_array_reverse(&raw mut arr, true);
        assert!(ptr::eq(arr, rev));
        assert_eq!(take_str(sp_array_format(arr)), "[30, 20, 10]");
        sp_array_release(rev);

        let desc_sorted = crate::array_ops::sp_array_sort_by(
            &raw mut arr,
            cmp_i64,
            ptr::null(),
            ptr::null_mut(),
            true,
            false,
        );
        assert_eq!(take_str(sp_array_format(desc_sorted)), "[30, 20, 10]");
        let asc_in_place = crate::array_ops::sp_array_sort_by(
            &raw mut arr,
            cmp_i64,
            ptr::null(),
            ptr::null_mut(),
            false,
            true,
        );
        assert!(ptr::eq(arr, asc_in_place));
        assert_eq!(take_str(sp_array_format(arr)), "[10, 20, 30]");

        let dash = sp_string_new_from_str("-");
        let csv = sp_string_new_from_str("a-b-c");
        let split_arr = sp_string_split(csv, true, dash);
        assert_eq!(take_str(sp_array_format(split_arr)), "['a', 'b', 'c']");

        sp_array_release(arr);
        sp_array_release(desc_sorted);
        sp_array_release(asc_in_place);
        sp_array_release(split_arr);
        sp_string_release(dash);
        sp_string_release(csv);
    }
}

#[test]
fn checked_index_or_err_reports_oob_and_negative_indices() {
    assert_eq!(checked_index_or_err(0, 3), Ok(0));
    assert_eq!(checked_index_or_err(2, 3), Ok(2));
    assert_eq!(
        checked_index_or_err(-1, 3),
        Err("Array index out of bounds: -1 (size 3)".to_string())
    );
    assert_eq!(
        checked_index_or_err(3, 3),
        Err("Array index out of bounds: 3 (size 3)".to_string())
    );
}

#[test]
#[should_panic(expected = "sp_array_new: null desc")]
fn array_new_checked_rejects_null_desc() {
    // SAFETY: verifying defensive null panic in `array_new_checked`.
    unsafe {
        let _ = array_new_checked(ptr::null(), 0);
    }
}

#[test]
#[should_panic(expected = "sp_array_ensure_unique: null slot")]
fn ensure_unique_checked_rejects_null_slot() {
    // SAFETY: verifying defensive null panic in `ensure_unique_checked`.
    unsafe {
        ensure_unique_checked(ptr::null_mut());
    }
}

#[test]
#[should_panic(expected = "sp_array_ensure_unique: null array")]
fn ensure_unique_checked_rejects_null_array() {
    let mut null_arr: *mut SpArrayHeader = ptr::null_mut();
    // SAFETY: verifying defensive null panic in `ensure_unique_checked`.
    unsafe {
        ensure_unique_checked(&raw mut null_arr);
    }
}

#[test]
#[should_panic(expected = "sp_array_get_checked: null array")]
fn require_array_ref_rejects_null_pointer() {
    // SAFETY: verifying defensive null panic in `require_array_ref`.
    unsafe {
        let _ = require_array_ref(ptr::null(), "sp_array_get_checked");
    }
}

#[test]
#[should_panic(expected = "sp_raw_array_format: null desc")]
fn require_type_desc_rejects_null_pointer() {
    // SAFETY: verifying defensive null panic in `require_type_desc`.
    unsafe {
        let _ = require_type_desc(ptr::null(), "sp_raw_array_format");
    }
}

#[repr(C, align(16))]
#[derive(Clone, Copy)]
struct AlignedVal(u64, u64);

#[test]
fn aligned_staging_in_set_remove_pop_and_reentrant_pop() {
    use std::cell::Cell;

    thread_local! {
        static RELEASED_SUM: Cell<u64> = const { Cell::new(0) };
        static REENTRANT_ARR: Cell<*mut *mut SpArrayHeader> = const { Cell::new(ptr::null_mut()) };
    }

    #[allow(clippy::cast_ptr_alignment)]
    unsafe extern "C" fn aligned_release(raw: *mut u8) {
        assert_eq!(raw.align_offset(16), 0, "callback received misaligned ptr");
        // SAFETY: `raw` is verified 16-byte aligned and holds an `AlignedVal`.
        let val = unsafe { *raw.cast::<AlignedVal>() };
        RELEASED_SUM.with(|sum| sum.set(sum.get() + val.0));
        let slot = REENTRANT_ARR.with(Cell::get);
        if !slot.is_null() {
            REENTRANT_ARR.with(|cell| cell.set(ptr::null_mut()));
            let extra = AlignedVal(999, 0);
            // SAFETY: re-entrant push forces buffer growth while popped element drops.
            unsafe { sp_array_push(slot, (&raw const extra).cast(), ptr::null_mut()) };
        }
    }

    static ALIGNED_DESC: SpTypeDesc = SpTypeDesc {
        elem_size: std::mem::size_of::<AlignedVal>() as u64,
        elem_align: std::mem::align_of::<AlignedVal>() as u64,
        retain_fn: None,
        release_fn: Some(aligned_release),
        eq_fn: None,
        hash_fn: None,
        cmp_fn: None,
        fmt_repr_fn: None,
        fmt_str_fn: None,
    };

    RELEASED_SUM.with(|sum| sum.set(0));
    // SAFETY: `arr` is owned locally and released before returning.
    unsafe {
        let mut arr = sp_array_new(&raw const ALIGNED_DESC, 1);
        for id in [10_u64, 20, 30] {
            let item = AlignedVal(id, id);
            sp_array_push(&raw mut arr, (&raw const item).cast(), ptr::null_mut());
        }
        let repl = AlignedVal(100, 100);
        sp_array_set_checked(&raw mut arr, 0, (&raw const repl).cast());
        assert!(sp_array_remove(&raw mut arr, 1, ptr::null_mut()));
        let arr_slot = &raw mut arr;
        REENTRANT_ARR.with(|cell| cell.set(arr_slot));
        assert!(sp_array_pop(arr_slot, ptr::null_mut()));
        assert_eq!(sp_array_size(arr), 2);
        sp_array_release(arr);
    }
    assert_eq!(RELEASED_SUM.with(Cell::get), 10 + 20 + 30 + 100 + 999);
}
