//! Arena-allocated prototype (`proto`) instances with `CoW` delegation chains.
//!
//! Each `proto` instance lives in a contiguous `[SpProtoHeader | payload]`
//! block bump-allocated inside its `SpArena`. A 64-bit `shadow_mask` tracks
//! which fields are owned locally on this instance versus delegated live to
//! `parent`.
//!
//! - Root instances (`parent == null`) initialize all fields and set all
//!   `shadow_mask` bits.
//! - Clones (`sp_proto_clone`) allocate in O(1) with `shadow_mask = 0` without
//!   copying parent fields.
//! - Reads (`sp_proto_field_ptr_const`) walk `parent` until the shadow bit is
//!   set, observing live mutations to unshadowed parent fields.
//! - Mutable borrows (`sp_proto_field_ptr_mut`) perform copy-on-write on first
//!   mutation of an inherited field (copying bytes + retaining nested RC
//!   handles + setting the shadow bit) so nested struct/collection mutations
//!   never corrupt the parent or sibling clones.
//! - Teardown (`sp_proto_drop_thunk`) runs registered user `__del__` hooks and
//!   releases ONLY locally shadowed fields in LIFO order.

use std::alloc::Layout;
use std::ptr;

use crate::arena::{sp_arena_alloc, sp_arena_register_dtor, SpArena};
use crate::string::{sp_string_new_from_str, SpStringHeader};
use crate::type_desc::{u64_to_usize, usize_to_u64, SpTypeDesc};

/// Per-field metadata entry inside an `SpProtoDesc`.
#[repr(C)]
pub struct SpProtoFieldDesc {
    pub offset: u64,
    pub type_desc: *const SpTypeDesc,
}

// SAFETY: `SpProtoFieldDesc` is immutable static metadata pointing to immutable
// `SpTypeDesc` globals emitted into `.rodata`.
unsafe impl Sync for SpProtoFieldDesc {}

/// Static prototype layout and lifecycle descriptor emitted once per `ProtoDef`.
#[repr(C)]
pub struct SpProtoDesc {
    pub payload_size: u64,
    pub payload_align: u64,
    pub field_count: u64,
    pub fields: *const SpProtoFieldDesc,
    pub has_any_drop: bool,
    pub user_dtor: Option<unsafe extern "C" fn(*mut u8)>,
}

// SAFETY: `SpProtoDesc` is immutable static metadata emitted once per `ProtoDef`.
unsafe impl Sync for SpProtoDesc {}

/// C-ABI header preceding every arena-allocated prototype instance.
#[repr(C)]
pub struct SpProtoHeader {
    pub parent: *mut SpProtoHeader,
    pub owning_arena: *mut SpArena,
    pub desc: *const SpProtoDesc,
    pub shadow_mask: u64,
}

fn proto_block_layout(desc: &SpProtoDesc) -> (Layout, usize) {
    let header_layout = Layout::new::<SpProtoHeader>();
    let payload_size = u64_to_usize(desc.payload_size);
    let payload_align = u64_to_usize(desc.payload_align).max(1);
    let Ok(payload_layout) = Layout::from_size_align(payload_size, payload_align) else {
        panic!("invalid proto payload layout");
    };
    let Ok((combined, offset)) = header_layout.extend(payload_layout) else {
        panic!("proto block layout overflow");
    };
    (combined.pad_to_align(), offset)
}

unsafe fn proto_field_desc(desc: &SpProtoDesc, field_idx: u32) -> &SpProtoFieldDesc {
    let idx = field_idx as usize;
    assert!(
        idx < u64_to_usize(desc.field_count),
        "proto field index out of bounds"
    );
    // SAFETY: `desc.fields` holds `desc.field_count` valid static entries.
    unsafe { &*desc.fields.add(idx) }
}

unsafe extern "C" fn sp_proto_drop_thunk(raw: *mut u8) {
    #[allow(clippy::cast_ptr_alignment)]
    let proto = raw.cast::<SpProtoHeader>();
    // SAFETY: `proto` was allocated by `sp_proto_alloc` or `sp_proto_clone`.
    unsafe {
        let desc = &*(*proto).desc;
        if let Some(dtor) = desc.user_dtor {
            // Compiled `proto.__del__(self: borrow var Proto)` expects a
            // pointer to a slot holding `*mut SpProtoHeader`, not `raw` directly.
            let mut proto_slot = proto;
            dtor(ptr::addr_of_mut!(proto_slot).cast::<u8>());
        }
        let (_, payload_offset) = proto_block_layout(desc);
        let payload = raw.add(payload_offset);
        let mask = (*proto).shadow_mask;
        let count = u64_to_usize(desc.field_count);
        for idx in (0..count).rev() {
            if idx < 64 && (mask & (1_u64 << idx)) != 0 {
                let fdesc = &*desc.fields.add(idx);
                let td = &*fdesc.type_desc;
                td.release_elem(payload.add(u64_to_usize(fdesc.offset)));
            }
        }
    }
}

/// Allocates a root prototype instance inside `arena` initialized from `init_payload`.
///
/// # Safety
/// `arena` and `desc` must be valid; when `desc.payload_size > 0`, `init_payload`
/// must point to an initialized payload whose ownership moves into the arena.
#[no_mangle]
#[allow(clippy::cast_ptr_alignment)]
pub unsafe extern "C" fn sp_proto_alloc(
    arena: *mut SpArena,
    desc: *const SpProtoDesc,
    init_payload: *const u8,
) -> *mut SpProtoHeader {
    assert!(!arena.is_null(), "sp_proto_alloc: null arena");
    // SAFETY: caller guarantees `desc` is either null or points to a valid static `SpProtoDesc`.
    let Some(desc_ref) = (unsafe { desc.as_ref() }) else {
        panic!("sp_proto_alloc: null desc");
    };
    let (layout, payload_offset) = proto_block_layout(desc_ref);
    // SAFETY: `arena` is live; `layout` is valid.
    let raw = unsafe {
        sp_arena_alloc(
            arena,
            usize_to_u64(layout.size()),
            usize_to_u64(layout.align()),
        )
    };
    let proto = raw.cast::<SpProtoHeader>();
    let payload_size = u64_to_usize(desc_ref.payload_size);
    // SAFETY: `proto` and `raw.add(payload_offset)` are freshly bump-allocated.
    unsafe {
        proto.write(SpProtoHeader {
            parent: ptr::null_mut(),
            owning_arena: arena,
            desc,
            shadow_mask: u64::MAX,
        });
        if payload_size > 0 {
            assert!(!init_payload.is_null(), "sp_proto_alloc: null init_payload");
            ptr::copy_nonoverlapping(init_payload, raw.add(payload_offset), payload_size);
        }
        if desc_ref.has_any_drop || desc_ref.user_dtor.is_some() {
            sp_arena_register_dtor(arena, raw, sp_proto_drop_thunk);
        }
    }
    proto
}

/// Clones `parent` in O(1) inside `target_arena` (or `parent.owning_arena` if null).
///
/// # Safety
/// `parent` must point to a live `SpProtoHeader`; `target_arena` may be null or live.
#[no_mangle]
#[allow(clippy::cast_ptr_alignment)]
pub unsafe extern "C" fn sp_proto_clone(
    parent: *mut SpProtoHeader,
    target_arena: *mut SpArena,
) -> *mut SpProtoHeader {
    // SAFETY: caller guarantees `parent` is either null or a live `SpProtoHeader`.
    let Some(parent_ref) = (unsafe { parent.as_ref() }) else {
        panic!("sp_proto_clone: null parent");
    };
    let arena = if target_arena.is_null() {
        parent_ref.owning_arena
    } else {
        target_arena
    };
    let desc = parent_ref.desc;
    // SAFETY: `desc` points to a valid static `SpProtoDesc` and `arena` is live.
    unsafe {
        let Some(desc_ref) = desc.as_ref() else {
            panic!("sp_proto_clone: null desc");
        };
        let (layout, _) = proto_block_layout(desc_ref);
        let raw = sp_arena_alloc(
            arena,
            usize_to_u64(layout.size()),
            usize_to_u64(layout.align()),
        );
        let proto = raw.cast::<SpProtoHeader>();
        proto.write(SpProtoHeader {
            parent,
            owning_arena: arena,
            desc,
            shadow_mask: 0,
        });
        if desc_ref.has_any_drop || desc_ref.user_dtor.is_some() {
            sp_arena_register_dtor(arena, raw, sp_proto_drop_thunk);
        }
        proto
    }
}

/// Returns the parent prototype pointer (`__proto__`), or null for root prototypes.
///
/// # Safety
/// `proto` must point to a live `SpProtoHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_proto_get_parent(proto: *const SpProtoHeader) -> *mut SpProtoHeader {
    // SAFETY: caller guarantees `proto` is either null or a live `SpProtoHeader`.
    let Some(hdr) = (unsafe { proto.as_ref() }) else {
        panic!("sp_proto_get_parent: null proto");
    };
    hdr.parent
}

/// Returns a read-only pointer to field `field_idx`, walking `parent` while unshadowed.
///
/// # Safety
/// `proto` must point to a live `SpProtoHeader` and `field_idx < field_count`.
#[no_mangle]
pub unsafe extern "C" fn sp_proto_field_ptr_const(
    proto: *const SpProtoHeader,
    field_idx: u32,
) -> *const u8 {
    assert!(field_idx < 64, "proto supports up to 64 fields");
    let bit = 1_u64 << field_idx;
    // SAFETY: every link in the parent chain is live in an enclosing arena.
    unsafe {
        let mut cur = proto;
        while let Some(hdr) = cur.as_ref() {
            if (hdr.shadow_mask & bit) != 0 || hdr.parent.is_null() {
                let Some(desc) = hdr.desc.as_ref() else {
                    panic!("sp_proto_field_ptr_const: null desc");
                };
                let (_, payload_offset) = proto_block_layout(desc);
                let fdesc = proto_field_desc(desc, field_idx);
                return cur
                    .cast::<u8>()
                    .add(payload_offset + u64_to_usize(fdesc.offset));
            }
            cur = hdr.parent;
        }
        panic!("sp_proto_field_ptr_const: null proto");
    }
}

/// Returns a writable pointer to field `field_idx` on `proto`, performing `CoW` shadowing.
///
/// If `field_idx` is currently delegated to an ancestor, this copies the
/// ancestor's current field bytes into `proto`'s local slot, retains any nested
/// RC handles (`String`, `[T]`, `[K: V]`, `SharedRef`, etc.), and sets the
/// shadow bit before returning the local pointer.
///
/// # Safety
/// `proto` must point to a live `SpProtoHeader` and `field_idx < field_count`.
#[no_mangle]
pub unsafe extern "C" fn sp_proto_field_ptr_mut(
    proto: *mut SpProtoHeader,
    field_idx: u32,
) -> *mut u8 {
    assert!(field_idx < 64, "proto supports up to 64 fields");
    let bit = 1_u64 << field_idx;
    // SAFETY: caller guarantees `proto` is either null or a live `SpProtoHeader`.
    let Some(hdr) = (unsafe { proto.as_mut() }) else {
        panic!("sp_proto_field_ptr_mut: null proto");
    };
    let desc_ptr = hdr.desc;
    let parent_ptr = hdr.parent;
    let is_shadowed = (hdr.shadow_mask & bit) != 0;
    // SAFETY: `proto` and its parent chain are live in their arenas.
    unsafe {
        let Some(desc) = desc_ptr.as_ref() else {
            panic!("sp_proto_field_ptr_mut: null desc");
        };
        let (_, payload_offset) = proto_block_layout(desc);
        let fdesc = proto_field_desc(desc, field_idx);
        let dst = proto
            .cast::<u8>()
            .add(payload_offset + u64_to_usize(fdesc.offset));
        if !is_shadowed {
            let src = sp_proto_field_ptr_const(parent_ptr, field_idx);
            let Some(td) = fdesc.type_desc.as_ref() else {
                panic!("sp_proto_field_ptr_mut: null field type descriptor");
            };
            let size = u64_to_usize(td.elem_size);
            if size > 0 {
                ptr::copy_nonoverlapping(src, dst, size);
            }
            td.retain_elem(dst);
            hdr.shadow_mask |= bit;
        }
        dst
    }
}

/// Overwrites field `field_idx` on `proto` with ownership of `new_val`.
///
/// Releases any previously shadowed local value in `field_idx`, moves `new_val`
/// into the local slot without copying from `parent`, and marks the shadow bit.
///
/// # Safety
/// `proto` must be live, `field_idx < field_count`, and `new_val` must hold an
/// initialized value of the field's type whose ownership transfers to `proto`.
#[no_mangle]
pub unsafe extern "C" fn sp_proto_set_field(
    proto: *mut SpProtoHeader,
    field_idx: u32,
    new_val: *const u8,
) {
    assert!(field_idx < 64, "proto supports up to 64 fields");
    let bit = 1_u64 << field_idx;
    // SAFETY: caller guarantees `proto` is either null or a live `SpProtoHeader`.
    let Some(hdr) = (unsafe { proto.as_mut() }) else {
        panic!("sp_proto_set_field: null proto");
    };
    let desc_ptr = hdr.desc;
    let is_shadowed = (hdr.shadow_mask & bit) != 0;
    // SAFETY: `proto` is live and `new_val` matches `fdesc.type_desc`.
    unsafe {
        let Some(desc) = desc_ptr.as_ref() else {
            panic!("sp_proto_set_field: null desc");
        };
        let (_, payload_offset) = proto_block_layout(desc);
        let fdesc = proto_field_desc(desc, field_idx);
        let Some(td) = fdesc.type_desc.as_ref() else {
            panic!("sp_proto_set_field: null field type descriptor");
        };
        let dst = proto
            .cast::<u8>()
            .add(payload_offset + u64_to_usize(fdesc.offset));
        if is_shadowed {
            td.release_elem(dst);
        }
        let size = u64_to_usize(td.elem_size);
        if size > 0 {
            assert!(!new_val.is_null(), "sp_proto_set_field: null new_val");
            ptr::copy_nonoverlapping(new_val, dst, size);
        }
        hdr.shadow_mask |= bit;
    }
}

/// `SpTypeDesc` identity equality callback for prototype handles.
///
/// # Safety
/// `lhs` and `rhs` must point to `*const SpProtoHeader` slots.
#[no_mangle]
pub unsafe extern "C" fn sp_td_proto_eq(lhs: *const u8, rhs: *const u8) -> bool {
    // SAFETY: both slots hold `*const SpProtoHeader`.
    unsafe {
        lhs.cast::<*const SpProtoHeader>().read_unaligned()
            == rhs.cast::<*const SpProtoHeader>().read_unaligned()
    }
}

/// `SpTypeDesc` formatting callback for prototype handles.
///
/// # Safety
/// `_slot` may be any pointer (not dereferenced).
#[no_mangle]
pub unsafe extern "C" fn sp_td_proto_fmt(_slot: *const u8) -> *mut SpStringHeader {
    sp_string_new_from_str("<proto>")
}

#[cfg(test)]
#[path = "proto_test.rs"]
mod tests;
