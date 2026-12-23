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
