//! Unit tests for `Ref<T>`, `SharedRef<T>`, and `WeakRef<T>` runtime primitives.

use std::sync::atomic::{AtomicI64, Ordering};

use super::*;
use crate::string::{sp_string_as_str, sp_string_release};
use crate::type_desc::sp_td_int_fmt;

static REF_DROPS: AtomicI64 = AtomicI64::new(0);

unsafe extern "C" fn track_i64_drop(ptr: *mut u8) {
    // SAFETY: test passes an initialized `i64` payload.
    let val = unsafe { ptr.cast::<i64>().read_unaligned() };
    REF_DROPS.fetch_add(val, Ordering::SeqCst);
}

static TRACKED_I64_DESC: SpTypeDesc = SpTypeDesc {
    elem_size: 8,
    elem_align: 8,
    retain_fn: None,
    release_fn: Some(track_i64_drop),
    eq_fn: None,
    hash_fn: None,
    cmp_fn: None,
    fmt_repr_fn: Some(sp_td_int_fmt),
    fmt_str_fn: Some(sp_td_int_fmt),
};

#[test]
fn unique_ref_init_copy_format_and_drop() {
    REF_DROPS.store(0, Ordering::SeqCst);
    let val: i64 = 21;
    // SAFETY: `val` matches `TRACKED_I64_DESC`.
    unsafe {
        let r1 = sp_ref_init(&raw const TRACKED_I64_DESC, (&raw const val).cast::<u8>());
        let r2 = sp_ref_copy(r1);
        sp_ref_data(r2).cast::<i64>().write_unaligned(55);
        assert_eq!(sp_ref_data(r1).cast::<i64>().read_unaligned(), 21);
        assert_eq!(sp_ref_data(r2).cast::<i64>().read_unaligned(), 55);

        let fmt = sp_ref_format(r2);
        assert_eq!(sp_string_as_str(fmt), "55");
        sp_string_release(fmt);

        sp_ref_drop(r1);
        assert_eq!(REF_DROPS.load(Ordering::SeqCst), 21);
        sp_ref_drop(r2);
        assert_eq!(REF_DROPS.load(Ordering::SeqCst), 76);
    }
}

#[test]
fn shared_and_weak_ref_lifecycle_promotion_and_expiry() {
    REF_DROPS.store(0, Ordering::SeqCst);
    let val: i64 = 42;
    // SAFETY: `val` matches `TRACKED_I64_DESC`.
    unsafe {
        let unique = sp_ref_init(&raw const TRACKED_I64_DESC, (&raw const val).cast::<u8>());
        let s1 = sp_shared_from_ref(unique);
        // Promoting `Ref` -> `SharedRef` must NOT run payload destructor.
        assert_eq!(REF_DROPS.load(Ordering::SeqCst), 0);
        assert_eq!(sp_shared_data(s1).cast::<i64>().read_unaligned(), 42);

        let Some(s2_nn) = ptr::NonNull::new(sp_shared_retain(s1)) else {
            panic!("expected non-null retained SharedRef");
        };
        let s2 = s2_nn.as_ptr();
        let w1 = sp_shared_downgrade(s1);
        let up = sp_weak_upgrade(w1);
        assert!(!up.is_null());
        sp_shared_release(up);

        sp_shared_release(s1);
        assert_eq!(REF_DROPS.load(Ordering::SeqCst), 0);

        let fmt = sp_shared_format(s2);
        assert_eq!(sp_string_as_str(fmt), "42");
        sp_string_release(fmt);

        // Dropping final strong ref runs payload destructor immediately even
        // while `w1` keeps the control block alive.
        sp_shared_release(s2);
        assert_eq!(REF_DROPS.load(Ordering::SeqCst), 42);
        assert!(sp_weak_upgrade(w1).is_null());

        let wfmt = sp_weak_format(w1);
        assert_eq!(sp_string_as_str(wfmt), "<weak_ref>");
        sp_string_release(wfmt);

        sp_weak_release(w1);
    }
}

#[test]
#[should_panic(expected = "sp_shared_format: null shared ref")]
fn shared_format_rejects_null_pointer() {
    // SAFETY: verifying defensive null panic in `shared_format_checked`.
    unsafe {
        let _ = shared_format_checked(ptr::null());
    }
}

#[test]
#[should_panic(expected = "sp_shared_format: expired shared ref")]
fn shared_format_rejects_expired_control_block() {
    struct WeakGuard(*mut SpSharedBlock);
    impl Drop for WeakGuard {
        fn drop(&mut self) {
            // SAFETY: owns the single weak reference created below.
            unsafe { sp_weak_release(self.0) };
        }
    }
    let val: i64 = 9;
    // SAFETY: `weak` keeps the control block allocated while `strong == 0`;
    // leak is avoided via an RAII guard on unwind.
    unsafe {
        let shared = sp_shared_init(&raw const TRACKED_I64_DESC, (&raw const val).cast::<u8>());
        let weak = sp_shared_downgrade(shared);
        let _guard = WeakGuard(weak);
        sp_shared_release(shared);
        let _ = shared_format_checked(weak);
    }
}

#[test]
#[should_panic(expected = "sp_shared_data: null shared ref")]
fn shared_data_rejects_null_pointer() {
    // SAFETY: verifying defensive null panic in `shared_data_checked`.
    unsafe {
        let _ = shared_data_checked(ptr::null_mut());
    }
}

#[test]
#[should_panic(expected = "sp_ref_format: null ref")]
fn ref_format_rejects_null_pointer() {
    // SAFETY: verifying defensive null panic in `ref_format_checked`.
    unsafe {
        let _ = ref_format_checked(ptr::null());
    }
}

#[test]
#[allow(clippy::cast_ptr_alignment)]
fn ref_deep_copy_invokes_custom_copy_thunk() {
    unsafe extern "C" fn add_one_copy(src: *const u8, dst: *mut u8) {
        // SAFETY: both pointers reference aligned `i64` payloads.
        unsafe {
            let val = src.cast::<i64>().read();
            dst.cast::<i64>().write(val + 1);
        }
    }
    let init_val: i64 = 41;
    // SAFETY: valid descriptor and initialized `i64` payload.
    unsafe {
        let orig = sp_ref_init(&raw const TRACKED_I64_DESC, (&raw const init_val).cast());
        let cloned = sp_ref_deep_copy(orig, Some(add_one_copy));
        assert_eq!(sp_ref_data(cloned).cast::<i64>().read(), 42);
        let shallow = sp_ref_deep_copy(orig, None);
        assert_eq!(sp_ref_data(shallow).cast::<i64>().read(), 41);
        sp_ref_drop(shallow);
        sp_ref_drop(cloned);
        sp_ref_drop(orig);
    }
}
