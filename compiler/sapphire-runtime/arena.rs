//! Lexical bump-allocating memory arena (`SpArena`) with LIFO destructor stack.
//!
//! All `proto` instances and clones reside in an `SpArena`. Bump allocation is
//! O(1) inside contiguous chunks, and bulk teardown (`sp_arena_drop` /
//! `sp_arena_reset`) runs registered destructors in strict LIFO order before
//! releasing chunks.

use std::alloc::{alloc, dealloc, handle_alloc_error, Layout};
use std::ptr;

use crate::type_desc::u64_to_usize;

const INITIAL_CHUNK_SIZE: usize = 4096;
const MAX_CHUNK_SIZE: usize = 1024 * 1024;
const CHUNK_ALIGN: usize = 16;

/// Destructor callback registered on an `SpArena`.
pub type SpArenaDtorFn = unsafe extern "C" fn(*mut u8);

struct ArenaChunk {
    ptr: *mut u8,
    layout: Layout,
    offset: usize,
}

impl ArenaChunk {
    fn new(capacity: usize, align: usize) -> Self {
        let cap = capacity.max(1);
        let eff_align = align.max(CHUNK_ALIGN);
        let Ok(layout) = Layout::from_size_align(cap, eff_align) else {
            panic!("invalid arena chunk layout");
        };
        // SAFETY: `cap >= 1` and `eff_align` is a valid power of two.
        let ptr = unsafe { alloc(layout) };
        if ptr.is_null() {
            handle_alloc_error(layout);
        }
        Self {
            ptr,
            layout,
            offset: 0,
        }
    }

    fn try_alloc(&mut self, size: usize, align: usize) -> Option<*mut u8> {
        let aligned = align_up(self.offset, align);
        let end = aligned.checked_add(size)?;
        if end > self.layout.size() {
            return None;
        }
        self.offset = end;
        // SAFETY: `aligned <= self.layout.size()` within the chunk allocation.
        Some(unsafe { self.ptr.add(aligned) })
    }
}

impl Drop for ArenaChunk {
    fn drop(&mut self) {
        // SAFETY: `self.ptr` was allocated with `self.layout`.
        unsafe { dealloc(self.ptr, self.layout) };
    }
}

/// Heap-allocated bump arena owning chunks and LIFO destructor entries.
pub struct SpArena {
    chunks: Vec<ArenaChunk>,
    next_chunk_cap: usize,
    dtors: Vec<(*mut u8, SpArenaDtorFn)>,
}

const fn align_up(offset: usize, align: usize) -> usize {
    if align <= 1 {
        return offset;
    }
    let rem = offset % align;
    if rem == 0 {
        offset
    } else {
        offset + (align - rem)
    }
}

impl SpArena {
    fn new() -> Self {
        Self {
            chunks: Vec::new(),
            next_chunk_cap: INITIAL_CHUNK_SIZE,
            dtors: Vec::new(),
        }
    }

    fn alloc_bytes(&mut self, size: usize, align: usize) -> *mut u8 {
        let eff_align = align.max(1);
        let eff_size = size.max(1);
        if let Some(chunk) = self.chunks.last_mut() {
            if let Some(ptr) = chunk.try_alloc(eff_size, eff_align) {
                return ptr;
            }
        }
        let chunk_cap = self.next_chunk_cap.max(eff_size);
        self.next_chunk_cap = self.next_chunk_cap.saturating_mul(2).min(MAX_CHUNK_SIZE);
        let mut chunk = ArenaChunk::new(chunk_cap, eff_align);
        let Some(ptr) = chunk.try_alloc(eff_size, eff_align) else {
            panic!("fresh arena chunk allocation failed");
        };
        self.chunks.push(chunk);
        ptr
    }

    fn run_dtors_lifo(&mut self) {
        while let Some((ptr, dtor)) = self.dtors.pop() {
            // SAFETY: caller registered a valid pointer and destructor for this arena.
            unsafe { dtor(ptr) };
        }
    }
}

/// Allocates a new empty `SpArena`.
#[no_mangle]
pub extern "C" fn sp_arena_init() -> *mut SpArena {
    Box::into_raw(Box::new(SpArena::new()))
}

/// Bump-allocates `size` bytes with `align` inside `arena`.
///
/// # Safety
/// `arena` must point to a live `SpArena`.
#[no_mangle]
pub unsafe extern "C" fn sp_arena_alloc(arena: *mut SpArena, size: u64, align: u64) -> *mut u8 {
    // SAFETY: caller guarantees `arena` is either null or a live exclusively borrowed `SpArena`.
    let Some(arena_ref) = (unsafe { arena.as_mut() }) else {
        panic!("sp_arena_alloc: null arena");
    };
    arena_ref.alloc_bytes(u64_to_usize(size), u64_to_usize(align))
}

/// Registers a destructor callback to run in LIFO order when `arena` tears down.
///
/// # Safety
/// `arena` must point to a live `SpArena`; `ptr` must remain valid until teardown.
#[no_mangle]
pub unsafe extern "C" fn sp_arena_register_dtor(
    arena: *mut SpArena,
    ptr: *mut u8,
    dtor: SpArenaDtorFn,
) {
    // SAFETY: caller guarantees `arena` is either null or a live `SpArena`.
    let Some(arena_ref) = (unsafe { arena.as_mut() }) else {
        panic!("sp_arena_register_dtor: null arena");
    };
    arena_ref.dtors.push((ptr, dtor));
}

/// Runs all registered destructors in LIFO order and rewinds bump storage.
///
/// # Safety
/// If non-null, `arena` must point to a live `SpArena`.
#[no_mangle]
pub unsafe extern "C" fn sp_arena_reset(arena: *mut SpArena) {
    // SAFETY: caller guarantees `arena` is either null or a live `SpArena`.
    let Some(arena_ref) = (unsafe { arena.as_mut() }) else {
        return;
    };
    arena_ref.run_dtors_lifo();
    if arena_ref.chunks.len() > 1 {
        arena_ref.chunks.truncate(1);
    }
    if let Some(first) = arena_ref.chunks.first_mut() {
        first.offset = 0;
    }
}

/// Runs all registered destructors in LIFO order and frees the `SpArena`.
///
/// # Safety
/// If non-null, `arena` must point to a live `SpArena` owned by the caller.
#[no_mangle]
pub unsafe extern "C" fn sp_arena_drop(arena: *mut SpArena) {
    if arena.is_null() {
        return;
    }
    // SAFETY: `arena` was created by `sp_arena_init` via `Box::into_raw`.
    let mut boxed = unsafe { Box::from_raw(arena) };
    boxed.run_dtors_lifo();
    let _ = ptr::null::<u8>();
}

#[cfg(test)]
#[path = "arena_test.rs"]
mod tests;
