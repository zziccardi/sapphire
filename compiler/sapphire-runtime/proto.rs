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
use crate::panic::panic_with_str;
use crate::string::{sp_string_new_from_str, SpStringHeader};
use crate::type_desc::{
    header_payload_layout, u64_to_usize, usize_to_u64, AlignedStagingBuf, SpTypeDesc,
};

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
    pub shadow_extra: *mut u64,
    pub shadow_extra_words: u32,
}

/// Returns whether `field_idx` is shadowed locally on `hdr`.
///
/// # Safety
/// When `field_idx >= 64` and `hdr.shadow_extra` is non-null, `hdr.shadow_extra`
/// must point to at least `hdr.shadow_extra_words` readable `u64` words.
unsafe fn proto_is_shadowed(hdr: &SpProtoHeader, field_idx: usize) -> bool {
    if field_idx < 64 {
        (hdr.shadow_mask & (1_u64 << field_idx)) != 0
    } else {
        let word = (field_idx - 64) / 64;
        let bit = (field_idx - 64) % 64;
        if word >= hdr.shadow_extra_words as usize || hdr.shadow_extra.is_null() {
            return false;
        }
        // SAFETY: `word < hdr.shadow_extra_words` within arena-allocated bitset.
        unsafe { (*hdr.shadow_extra.add(word) & (1_u64 << bit)) != 0 }
    }
}

/// Marks `field_idx` as shadowed locally on `hdr`.
///
/// # Safety
/// When `field_idx >= 64`, `hdr.shadow_extra` must point to at least
/// `hdr.shadow_extra_words` writable `u64` words.
unsafe fn proto_set_shadowed(hdr: &mut SpProtoHeader, field_idx: usize) {
    if field_idx < 64 {
        hdr.shadow_mask |= 1_u64 << field_idx;
    } else {
        let word = (field_idx - 64) / 64;
        let bit = (field_idx - 64) % 64;
        if word >= hdr.shadow_extra_words as usize || hdr.shadow_extra.is_null() {
            panic_with_str("proto field index exceeds shadow bitset");
        }
        // SAFETY: `word < hdr.shadow_extra_words` within arena-allocated bitset.
        unsafe {
            *hdr.shadow_extra.add(word) |= 1_u64 << bit;
        }
    }
}

/// Allocates overflow shadow-bitset words in `arena` when a prototype has > 64 fields.
///
/// # Safety
/// `arena` must point to a live `SpArena`.
unsafe fn alloc_shadow_extra(
    arena: *mut SpArena,
    field_count: usize,
    fill_word: u64,
) -> (*mut u64, u32) {
    if field_count <= 64 {
        return (ptr::null_mut(), 0);
    }
    let extra_bits = field_count - 64;
    let words = extra_bits.div_ceil(64);
    let bytes = words
        .checked_mul(std::mem::size_of::<u64>())
        .unwrap_or_else(|| panic_with_str("proto shadow bitset overflow"));
    // SAFETY: `arena` is live and `bytes > 0`.
    let raw = unsafe {
        sp_arena_alloc(
            arena,
            usize_to_u64(bytes),
            usize_to_u64(std::mem::align_of::<u64>()),
        )
    };
    #[allow(clippy::cast_ptr_alignment)]
    let words_ptr = raw.cast::<u64>();
    for idx in 0..words {
        // SAFETY: `idx < words` within allocated bitset.
        unsafe { *words_ptr.add(idx) = fill_word };
    }
    let word_count =
        u32::try_from(words).unwrap_or_else(|_| panic_with_str("proto field count exceeds u32"));
    (words_ptr, word_count)
}

fn proto_block_layout(desc: &SpProtoDesc) -> (Layout, usize) {
    header_payload_layout::<SpProtoHeader>(desc.payload_size, desc.payload_align, "proto")
}

/// Bounds-checks `field_idx` and returns the corresponding static `SpProtoFieldDesc`.
///
/// # Safety
/// `desc.fields` must point to at least `desc.field_count` valid static entries.
unsafe fn proto_field_desc(desc: &SpProtoDesc, field_idx: u32) -> &SpProtoFieldDesc {
    let idx = field_idx as usize;
    if idx >= u64_to_usize(desc.field_count) {
        panic_with_str("proto field index out of bounds");
    }
    // SAFETY: `desc.fields` holds `desc.field_count` valid static entries.
    unsafe { &*desc.fields.add(idx) }
}

unsafe extern "C" fn sp_proto_drop_thunk(raw: *mut u8) {
    #[allow(clippy::cast_ptr_alignment)]
    let proto = raw.cast::<SpProtoHeader>();
    // SAFETY: `proto` was allocated by `sp_proto_alloc` or `sp_proto_clone`.
    unsafe {
        let Some(proto_ref) = proto.as_ref() else {
            panic_with_str("sp_proto_drop_thunk: null proto");
        };
        let Some(desc) = proto_ref.desc.as_ref() else {
            panic_with_str("sp_proto_drop_thunk: null desc");
        };
        if let Some(dtor) = desc.user_dtor {
            // Compiled `proto.__del__(self: borrow var Proto)` expects a
            // pointer to a slot holding `*mut SpProtoHeader`, not `raw` directly.
            let mut proto_slot = proto;
            dtor(ptr::addr_of_mut!(proto_slot).cast::<u8>());
        }
        let (_, payload_offset) = proto_block_layout(desc);
        let payload = raw.add(payload_offset);
        let count = u64_to_usize(desc.field_count);
        for idx in (0..count).rev() {
            if proto_is_shadowed(&*proto, idx) {
                let fdesc = &*desc.fields.add(idx);
                let Some(td) = fdesc.type_desc.as_ref() else {
                    panic_with_str("sp_proto_drop_thunk: null field type descriptor");
                };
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
    if arena.is_null() {
        panic_with_str("sp_proto_alloc: null arena");
    }
    // SAFETY: caller guarantees `desc` is either null or points to a valid static `SpProtoDesc`.
    let Some(desc_ref) = (unsafe { desc.as_ref() }) else {
        panic_with_str("sp_proto_alloc: null desc");
    };
    let payload_size = u64_to_usize(desc_ref.payload_size);
    if payload_size > 0 && init_payload.is_null() {
        panic_with_str("sp_proto_alloc: null init_payload");
    }
    let (layout, payload_offset) = proto_block_layout(desc_ref);
    // SAFETY: `arena` is live; `layout` is valid.
    let (shadow_extra, shadow_extra_words) =
        unsafe { alloc_shadow_extra(arena, u64_to_usize(desc_ref.field_count), u64::MAX) };
    // SAFETY: `arena` is live and `layout` has non-zero size/alignment.
    let raw = unsafe {
        sp_arena_alloc(
            arena,
            usize_to_u64(layout.size()),
            usize_to_u64(layout.align()),
        )
    };
    let proto = raw.cast::<SpProtoHeader>();
    // SAFETY: `proto` and `raw.add(payload_offset)` are freshly bump-allocated.
    unsafe {
        proto.write(SpProtoHeader {
            parent: ptr::null_mut(),
            owning_arena: arena,
            desc,
            shadow_mask: u64::MAX,
            shadow_extra,
            shadow_extra_words,
        });
        if payload_size > 0 {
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
        panic_with_str("sp_proto_clone: null parent");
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
            panic_with_str("sp_proto_clone: null desc");
        };
        let (shadow_extra, shadow_extra_words) =
            alloc_shadow_extra(arena, u64_to_usize(desc_ref.field_count), 0);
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
            shadow_extra,
            shadow_extra_words,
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
        panic_with_str("sp_proto_get_parent: null proto");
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
    // SAFETY: every link in the parent chain is live in an enclosing arena.
    unsafe {
        let mut cur = proto;
        while let Some(hdr) = cur.as_ref() {
            if proto_is_shadowed(hdr, field_idx as usize) || hdr.parent.is_null() {
                let Some(desc) = hdr.desc.as_ref() else {
                    panic_with_str("sp_proto_field_ptr_const: null desc");
                };
                let (_, payload_offset) = proto_block_layout(desc);
                let fdesc = proto_field_desc(desc, field_idx);
                return cur
                    .cast::<u8>()
                    .add(payload_offset + u64_to_usize(fdesc.offset));
            }
            cur = hdr.parent;
        }
        panic_with_str("sp_proto_field_ptr_const: null proto");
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
    // SAFETY: caller guarantees `proto` is either null or a live `SpProtoHeader`.
    let (desc_ptr, parent_ptr, is_shadowed) = unsafe {
        let Some(hdr) = proto.as_ref() else {
            panic_with_str("sp_proto_field_ptr_mut: null proto");
        };
        (
            hdr.desc,
            hdr.parent,
            proto_is_shadowed(hdr, field_idx as usize),
        )
    };
    // SAFETY: `proto` and its parent chain are live in their arenas.
    unsafe {
        let Some(desc) = desc_ptr.as_ref() else {
            panic_with_str("sp_proto_field_ptr_mut: null desc");
        };
        let (_, payload_offset) = proto_block_layout(desc);
        let fdesc = proto_field_desc(desc, field_idx);
        let dst = proto
            .cast::<u8>()
            .add(payload_offset + u64_to_usize(fdesc.offset));
        if !is_shadowed {
            let src = sp_proto_field_ptr_const(parent_ptr, field_idx);
            let Some(td) = fdesc.type_desc.as_ref() else {
                panic_with_str("sp_proto_field_ptr_mut: null field type descriptor");
            };
            let size = u64_to_usize(td.elem_size);
            if size > 0 {
                ptr::copy_nonoverlapping(src, dst, size);
            }
            td.retain_elem(dst);
            proto_set_shadowed(&mut *proto, field_idx as usize);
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
    // SAFETY: caller guarantees `proto` is either null or a live `SpProtoHeader`.
    let (desc_ptr, is_shadowed) = unsafe {
        let Some(hdr) = proto.as_ref() else {
            panic_with_str("sp_proto_set_field: null proto");
        };
        (hdr.desc, proto_is_shadowed(hdr, field_idx as usize))
    };
    // SAFETY: `proto` is live and `new_val` matches `fdesc.type_desc`.
    unsafe {
        let Some(desc) = desc_ptr.as_ref() else {
            panic_with_str("sp_proto_set_field: null desc");
        };
        let (_, payload_offset) = proto_block_layout(desc);
        let fdesc = proto_field_desc(desc, field_idx);
        let Some(td) = fdesc.type_desc.as_ref() else {
            panic_with_str("sp_proto_set_field: null field type descriptor");
        };
        let dst = proto
            .cast::<u8>()
            .add(payload_offset + u64_to_usize(fdesc.offset));
        let size = u64_to_usize(td.elem_size);
        if size > 0 {
            if new_val.is_null() {
                panic_with_str("sp_proto_set_field: null new_val");
            }
            if is_shadowed && ptr::eq(new_val, dst) {
                return;
            }
        }
        // Stage old shadowed value out in an aligned buffer and install `new_val`
        // BEFORE invoking `release_elem` so self-overwrite and re-entrant `__del__`
        // are sound and callback loads observe proper alignment.
        let old_buf = AlignedStagingBuf::new(if is_shadowed { size } else { 0 }, td.align());
        if is_shadowed && size > 0 {
            ptr::copy_nonoverlapping(dst, old_buf.as_mut_ptr(), size);
        }
        if size > 0 {
            ptr::copy_nonoverlapping(new_val, dst, size);
        }
        proto_set_shadowed(&mut *proto, field_idx as usize);
        if is_shadowed {
            td.release_elem(old_buf.as_mut_ptr());
        }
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
