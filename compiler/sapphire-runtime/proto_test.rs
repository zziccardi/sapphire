//! Unit tests for `SpProtoHeader` delegation, live mutation, `CoW`, and arena teardown.

use std::sync::atomic::{AtomicI64, Ordering};

use super::*;
use crate::arena::{sp_arena_drop, sp_arena_init};
use crate::type_desc::sp_td_int_fmt;

static PROTO_DROPS: AtomicI64 = AtomicI64::new(0);

unsafe extern "C" fn track_field_drop(ptr: *mut u8) {
    // SAFETY: test field is an `i64`.
    let val = unsafe { ptr.cast::<i64>().read_unaligned() };
    PROTO_DROPS.fetch_add(val, Ordering::SeqCst);
}

static FIELD_TD: SpTypeDesc = SpTypeDesc {
    elem_size: 8,
    elem_align: 8,
    retain_fn: None,
    release_fn: Some(track_field_drop),
    eq_fn: None,
    hash_fn: None,
    cmp_fn: None,
    fmt_repr_fn: Some(sp_td_int_fmt),
    fmt_str_fn: Some(sp_td_int_fmt),
};

static TWO_FIELDS: [SpProtoFieldDesc; 2] = [
    SpProtoFieldDesc {
        offset: 0,
        type_desc: &raw const FIELD_TD,
    },
    SpProtoFieldDesc {
        offset: 8,
        type_desc: &raw const FIELD_TD,
    },
];

static MONSTER_DESC: SpProtoDesc = SpProtoDesc {
    payload_size: 16,
    payload_align: 8,
    field_count: 2,
    fields: TWO_FIELDS.as_ptr(),
    has_any_drop: true,
    user_dtor: None,
};

#[test]
fn proto_delegates_live_mutations_cow_shadows_and_drops_only_shadowed_fields() {
    PROTO_DROPS.store(0, Ordering::SeqCst);
    let outer = sp_arena_init();
    let inner = sp_arena_init();
    let init: [i64; 2] = [100, 10];
    // SAFETY: all arenas, descriptors, and buffers match `MONSTER_DESC`.
    unsafe {
        let root = sp_proto_alloc(outer, &raw const MONSTER_DESC, init.as_ptr().cast::<u8>());
        assert!(sp_proto_get_parent(root).is_null());

        let child = sp_proto_clone(root, inner);
        assert_eq!(sp_proto_get_parent(child), root);

        // Live parent mutation propagates to unshadowed field 1.
        let new_atk: i64 = 30;
        sp_proto_set_field(root, 1, (&raw const new_atk).cast::<u8>());
        // Overwriting root's old atk (10) ran drop on 10.
        assert_eq!(PROTO_DROPS.load(Ordering::SeqCst), 10);
        assert_eq!(
            sp_proto_field_ptr_const(child, 1)
                .cast::<i64>()
                .read_unaligned(),
            30
        );

        // CoW mutable borrow shadows field 0 on child without touching root.
        #[allow(clippy::cast_ptr_alignment)]
        let child_hp_ptr = sp_proto_field_ptr_mut(child, 0).cast::<i64>();
        assert_eq!(child_hp_ptr.read_unaligned(), 100);
        child_hp_ptr.write_unaligned(250);
        assert_eq!(
            sp_proto_field_ptr_const(root, 0)
                .cast::<i64>()
                .read_unaligned(),
            100
        );

        // Dropping inner arena drops ONLY child's shadowed field 0 (250), NOT field 1!
        sp_arena_drop(inner);
        assert_eq!(PROTO_DROPS.load(Ordering::SeqCst), 260);

        // Dropping outer arena drops root's fields (30 + 100 = 130).
        sp_arena_drop(outer);
        assert_eq!(PROTO_DROPS.load(Ordering::SeqCst), 390);
    }
}

#[test]
fn proto_supports_more_than_64_fields_shadowing_and_drop() {
    static WIDE_DROPS: AtomicI64 = AtomicI64::new(0);

    unsafe extern "C" fn track_wide_drop(ptr: *mut u8) {
        let val = unsafe { ptr.cast::<i64>().read_unaligned() };
        WIDE_DROPS.fetch_add(val, Ordering::SeqCst);
    }

    static WIDE_FIELD_TD: SpTypeDesc = SpTypeDesc {
        elem_size: 8,
        elem_align: 8,
        retain_fn: None,
        release_fn: Some(track_wide_drop),
        eq_fn: None,
        hash_fn: None,
        cmp_fn: None,
        fmt_repr_fn: Some(sp_td_int_fmt),
        fmt_str_fn: Some(sp_td_int_fmt),
    };

    const FIELD_COUNT: usize = 70;
    let fields: [SpProtoFieldDesc; FIELD_COUNT] = std::array::from_fn(|idx| SpProtoFieldDesc {
        offset: (idx * 8) as u64,
        type_desc: &raw const WIDE_FIELD_TD,
    });
    let wide_desc = SpProtoDesc {
        payload_size: (FIELD_COUNT * 8) as u64,
        payload_align: 8,
        field_count: FIELD_COUNT as u64,
        fields: fields.as_ptr(),
        has_any_drop: true,
        user_dtor: None,
    };

    WIDE_DROPS.store(0, Ordering::SeqCst);
    let arena = sp_arena_init();
    let init: [i64; FIELD_COUNT] = std::array::from_fn(|idx| i64::try_from(idx).unwrap() + 1);
    // SAFETY: `wide_desc` and `fields` live past `sp_arena_drop`.
    unsafe {
        let root = sp_proto_alloc(arena, &raw const wide_desc, init.as_ptr().cast::<u8>());
        let child = sp_proto_clone(root, arena);
        assert_eq!(
            sp_proto_field_ptr_const(child, 69)
                .cast::<i64>()
                .read_unaligned(),
            70
        );
        let override_val: i64 = 1000;
        sp_proto_set_field(child, 69, (&raw const override_val).cast::<u8>());
        assert_eq!(
            sp_proto_field_ptr_const(child, 69)
                .cast::<i64>()
                .read_unaligned(),
            1000
        );
        assert_eq!(
            sp_proto_field_ptr_const(root, 69)
                .cast::<i64>()
                .read_unaligned(),
            70
        );
        sp_arena_drop(arena);
        let expected_root_sum: i64 = (1..=70).sum();
        assert_eq!(WIDE_DROPS.load(Ordering::SeqCst), expected_root_sum + 1000);
    }
}

static PLAIN_FIELD_TD: SpTypeDesc = SpTypeDesc {
    elem_size: 8,
    elem_align: 8,
    retain_fn: None,
    release_fn: None,
    eq_fn: None,
    hash_fn: None,
    cmp_fn: None,
    fmt_repr_fn: Some(sp_td_int_fmt),
    fmt_str_fn: Some(sp_td_int_fmt),
};

static DTOR_TWO_FIELDS: [SpProtoFieldDesc; 2] = [
    SpProtoFieldDesc {
        offset: 0,
        type_desc: &raw const PLAIN_FIELD_TD,
    },
    SpProtoFieldDesc {
        offset: 8,
        type_desc: &raw const PLAIN_FIELD_TD,
    },
];

#[test]
fn proto_td_eq_fmt_and_user_dtor_behave_correctly() {
    use crate::array::{sp_array_eq, sp_array_format, sp_array_from_raw, sp_array_release};
    use crate::string::{sp_string_as_str, sp_string_release};

    static USER_DTOR_CALLS: AtomicI64 = AtomicI64::new(0);

    unsafe extern "C" fn custom_dtor(_proto_slot: *mut u8) {
        USER_DTOR_CALLS.fetch_add(1, Ordering::SeqCst);
    }

    static DTOR_PROTO_DESC: SpProtoDesc = SpProtoDesc {
        payload_size: 16,
        payload_align: 8,
        field_count: 2,
        fields: DTOR_TWO_FIELDS.as_ptr(),
        has_any_drop: true,
        user_dtor: Some(custom_dtor),
    };

    static PROTO_ELEM_DESC: SpTypeDesc = SpTypeDesc {
        elem_size: std::mem::size_of::<*mut SpProtoHeader>() as u64,
        elem_align: std::mem::align_of::<*mut SpProtoHeader>() as u64,
        retain_fn: None,
        release_fn: None,
        eq_fn: Some(sp_td_proto_eq),
        hash_fn: None,
        cmp_fn: None,
        fmt_repr_fn: Some(sp_td_proto_fmt),
        fmt_str_fn: Some(sp_td_proto_fmt),
    };

    USER_DTOR_CALLS.store(0, Ordering::SeqCst);
    let arena = sp_arena_init();
    let init: [i64; 2] = [1, 2];
    // SAFETY: arena and proto descriptors stay live across all array and callback calls.
    unsafe {
        let root = sp_proto_alloc(arena, &raw const DTOR_PROTO_DESC, init.as_ptr().cast());
        let child = sp_proto_clone(root, arena);

        assert!(sp_td_proto_eq(
            (&raw const root).cast(),
            (&raw const root).cast()
        ));
        assert!(!sp_td_proto_eq(
            (&raw const root).cast(),
            (&raw const child).cast()
        ));

        let single_fmt = sp_td_proto_fmt((&raw const root).cast());
        assert_eq!(sp_string_as_str(single_fmt), "<proto>");
        sp_string_release(single_fmt);

        let pair = [root, child];
        let arr_a = sp_array_from_raw(&raw const PROTO_ELEM_DESC, pair.as_ptr().cast(), 2, false);
        let arr_b = sp_array_from_raw(&raw const PROTO_ELEM_DESC, pair.as_ptr().cast(), 2, false);
        assert!(sp_array_eq(arr_a, arr_b));
        let arr_fmt = sp_array_format(arr_a);
        assert_eq!(sp_string_as_str(arr_fmt), "[<proto>, <proto>]");

        sp_string_release(arr_fmt);
        sp_array_release(arr_a);
        sp_array_release(arr_b);
        sp_arena_drop(arena);
        assert_eq!(USER_DTOR_CALLS.load(Ordering::SeqCst), 2);
    }
}

#[repr(C, align(16))]
#[derive(Clone, Copy)]
struct AlignedProtoField(u64, u64);

#[test]
fn sp_proto_set_field_stages_aligned_old_value() {
    use std::cell::Cell;

    thread_local! {
        static PROTO_FIELD_DROPS: Cell<u64> = const { Cell::new(0) };
    }

    #[allow(clippy::cast_ptr_alignment)]
    unsafe extern "C" fn aligned_field_release(raw: *mut u8) {
        assert_eq!(raw.align_offset(16), 0, "proto release misaligned");
        // SAFETY: `raw` is verified 16-byte aligned `AlignedProtoField`.
        let val = unsafe { *raw.cast::<AlignedProtoField>() };
        PROTO_FIELD_DROPS.with(|sum| sum.set(sum.get() + val.0));
    }

    static FIELD_TD: SpTypeDesc = SpTypeDesc {
        elem_size: std::mem::size_of::<AlignedProtoField>() as u64,
        elem_align: std::mem::align_of::<AlignedProtoField>() as u64,
        retain_fn: None,
        release_fn: Some(aligned_field_release),
        eq_fn: None,
        hash_fn: None,
        cmp_fn: None,
        fmt_repr_fn: None,
        fmt_str_fn: None,
    };

    static FIELDS: [SpProtoFieldDesc; 1] = [SpProtoFieldDesc {
        offset: 0,
        type_desc: &raw const FIELD_TD,
    }];

    static PROTO_DESC: SpProtoDesc = SpProtoDesc {
        payload_size: std::mem::size_of::<AlignedProtoField>() as u64,
        payload_align: std::mem::align_of::<AlignedProtoField>() as u64,
        field_count: 1,
        fields: FIELDS.as_ptr(),
        has_any_drop: true,
        user_dtor: None,
    };

    PROTO_FIELD_DROPS.with(|sum| sum.set(0));
    let arena = sp_arena_init();
    let init = AlignedProtoField(11, 0);
    let updated = AlignedProtoField(22, 0);
    // SAFETY: arena and static descriptors live across proto operations.
    unsafe {
        let root = sp_proto_alloc(arena, &raw const PROTO_DESC, (&raw const init).cast());
        sp_proto_set_field(root, 0, (&raw const updated).cast());
        sp_arena_drop(arena);
    }
    assert_eq!(PROTO_FIELD_DROPS.with(Cell::get), 11 + 22);
}

#[test]
#[should_panic(expected = "proto field index out of bounds")]
fn proto_field_desc_rejects_out_of_bounds_index() {
    // SAFETY: `MONSTER_DESC` is a valid static descriptor with 2 fields.
    unsafe {
        let _ = proto_field_desc(&MONSTER_DESC, 2);
    }
}

#[test]
#[should_panic(expected = "proto field index exceeds shadow bitset")]
fn proto_set_shadowed_rejects_index_beyond_extra_words() {
    let mut hdr = SpProtoHeader {
        parent: ptr::null_mut(),
        owning_arena: ptr::null_mut(),
        desc: &raw const MONSTER_DESC,
        shadow_mask: 0,
        shadow_extra: ptr::null_mut(),
        shadow_extra_words: 0,
    };
    // SAFETY: verifying defensive out-of-bounds check before dereferencing `shadow_extra`.
    unsafe {
        proto_set_shadowed(&mut hdr, 64);
    }
}
