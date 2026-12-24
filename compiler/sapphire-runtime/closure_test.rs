//! Unit tests for RC closure environments (`SpClosureEnvHeader`).

use std::ptr;
use std::sync::atomic::{AtomicI64, Ordering};

use super::*;
use crate::string::{sp_string_as_str, sp_string_release};

static DROPPED_VALUE: AtomicI64 = AtomicI64::new(0);

unsafe extern "C" fn record_drop_i64(ptr: *mut u8) {
    // SAFETY: test passes a valid `*mut i64` payload.
    let val = unsafe { ptr.cast::<i64>().read_unaligned() };
    DROPPED_VALUE.fetch_add(val, Ordering::SeqCst);
}

static EMPTY_DESC: SpTypeDesc = SpTypeDesc {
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

static I64_DROP_DESC: SpTypeDesc = SpTypeDesc {
    elem_size: 8,
    elem_align: 8,
    retain_fn: None,
    release_fn: Some(record_drop_i64),
    eq_fn: None,
    hash_fn: None,
    cmp_fn: None,
    fmt_repr_fn: None,
    fmt_str_fn: None,
};

#[test]
fn empty_env_returns_null_and_noop_lifecycle() {
    // SAFETY: `EMPTY_DESC` has `elem_size == 0`; null pointers are valid no-ops.
    unsafe {
        let env = sp_closure_env_alloc(&raw const EMPTY_DESC, ptr::null());
        assert!(env.is_null());
        assert!(sp_closure_env_data(env).is_null());
        sp_closure_env_retain(env);
        sp_closure_env_release(env);
    }
}

#[test]
fn capturing_env_retains_reads_and_runs_drop_once_at_zero() {
    DROPPED_VALUE.store(0, Ordering::SeqCst);
    let initial: i64 = 77;
    // SAFETY: `initial` is a valid initialized `i64` matching `I64_DROP_DESC`.
    unsafe {
        let Some(env_nn) = ptr::NonNull::new(sp_closure_env_alloc(
            &raw const I64_DROP_DESC,
            (&raw const initial).cast::<u8>(),
        )) else {
            panic!("expected non-null closure environment");
        };
        let env = env_nn.as_ptr();
        let Some(data) = ptr::NonNull::new(sp_closure_env_data(env)) else {
            panic!("expected non-null closure environment payload");
        };
        assert_eq!(data.cast::<i64>().read_unaligned(), 77);

        let mut val = SpClosureValue {
            fn_ptr: ptr::null(),
            env_ptr: env,
        };
        sp_td_closure_retain((&raw mut val).cast::<u8>());
        sp_td_closure_release((&raw mut val).cast::<u8>());
        assert_eq!(DROPPED_VALUE.load(Ordering::SeqCst), 0);

        sp_td_closure_release((&raw mut val).cast::<u8>());
        assert_eq!(DROPPED_VALUE.load(Ordering::SeqCst), 77);

        let formatted = sp_td_closure_fmt(ptr::null());
        assert_eq!(sp_string_as_str(formatted), "<closure>");
        sp_string_release(formatted);
    }
}

#[test]
#[should_panic(expected = "sp_closure_env_alloc: null desc")]
fn closure_env_alloc_rejects_null_desc() {
    // SAFETY: verifying null-desc defensive panic path.
    unsafe {
        let _ = closure_env_alloc_checked(ptr::null(), ptr::null());
    }
}

#[test]
#[should_panic(expected = "sp_closure_env_alloc: null init_data")]
fn closure_env_alloc_rejects_null_init_data_for_non_empty_env() {
    // SAFETY: verifying null-init_data defensive panic path for non-zero payload.
    unsafe {
        let _ = closure_env_alloc_checked(&raw const I64_DROP_DESC, ptr::null());
    }
}

#[test]
fn zst_env_with_release_fn_runs_dtor_at_zero() {
    static ZST_DROPS: AtomicI64 = AtomicI64::new(0);

    unsafe extern "C" fn drop_zst(_ptr: *mut u8) {
        ZST_DROPS.fetch_add(1, Ordering::SeqCst);
    }

    static ZST_DROP_DESC: SpTypeDesc = SpTypeDesc {
        elem_size: 0,
        elem_align: 1,
        retain_fn: None,
        release_fn: Some(drop_zst),
        eq_fn: None,
        hash_fn: None,
        cmp_fn: None,
        fmt_repr_fn: None,
        fmt_str_fn: None,
    };

    ZST_DROPS.store(0, Ordering::SeqCst);
    // SAFETY: `ZST_DROP_DESC` has zero payload size so `init_data` may be null.
    unsafe {
        let env = sp_closure_env_alloc(&raw const ZST_DROP_DESC, ptr::null());
        assert!(!env.is_null());
        sp_closure_env_retain(env);
        sp_closure_env_release(env);
        assert_eq!(ZST_DROPS.load(Ordering::SeqCst), 0);
        sp_closure_env_release(env);
        assert_eq!(ZST_DROPS.load(Ordering::SeqCst), 1);
    }
}
