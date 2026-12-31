//! Lexical bump-allocating memory arena (`SpArena`) with LIFO destructor stack.
//!
//! All `proto` instances and clones reside in an `SpArena`. Bump allocation is
//! O(1) inside contiguous chunks, and bulk teardown (`sp_arena_drop` /
//! `sp_arena_reset`) runs registered destructors in strict LIFO order before
//! releasing chunks.

use std::alloc::{alloc, dealloc, handle_alloc_error, Layout};

use crate::panic::panic_with_str;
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
            panic_with_str("invalid arena chunk layout");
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
        // Compute alignment relative to the actual pointer address so requests
        // with `align > self.layout.align()` are always properly aligned.
        // SAFETY: `self.offset <= self.layout.size()` within the chunk allocation.
        let cur_ptr = unsafe { self.ptr.add(self.offset) };
        let padding = cur_ptr.align_offset(align);
        if padding == usize::MAX {
            return None;
        }
        let aligned = self.offset.checked_add(padding)?;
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
    tearing_down: bool,
}

impl SpArena {
    fn new() -> Self {
        Self {
            chunks: Vec::new(),
            next_chunk_cap: INITIAL_CHUNK_SIZE,
            dtors: Vec::new(),
            tearing_down: false,
        }
    }

    fn alloc_bytes(&mut self, size: usize, align: usize) -> *mut u8 {
        let eff_align = align.max(1);
        if !eff_align.is_power_of_two() {
            panic_with_str("sp_arena_alloc: alignment must be a power of two");
        }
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
            panic_with_str("fresh arena chunk allocation failed");
        };
        self.chunks.push(chunk);
        ptr
    }
}

/// Drains registered destructors in LIFO order without holding `&mut SpArena`
/// across user `__del__` callbacks (preventing aliasing UB on re-entrancy).
///
/// # Safety
/// `arena` must point to a live `SpArena` with no active `&mut SpArena` alias.
unsafe fn drain_dtors_lifo(arena: *mut SpArena) {
    loop {
        let next = {
            // SAFETY: `arena` is live and no `&mut SpArena` is held across `dtor`.
            let arena_ref = unsafe { &mut *arena };
            arena_ref.dtors.pop()
        };
        let Some((ptr, dtor)) = next else {
            break;
        };
        // SAFETY: caller registered a valid pointer and destructor for this arena.
        unsafe { dtor(ptr) };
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
    // SAFETY: caller guarantees `arena` is either null or a live `SpArena`.
    let Some(arena_ref) = (unsafe { arena.as_mut() }) else {
        panic_with_str("sp_arena_alloc: null arena");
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
        panic_with_str("sp_arena_register_dtor: null arena");
    };
    arena_ref.dtors.push((ptr, dtor));
}

/// Runs all registered destructors in LIFO order and rewinds bump storage.
///
/// # Safety
/// If non-null, `arena` must point to a live `SpArena`.
#[no_mangle]
pub unsafe extern "C" fn sp_arena_reset(arena: *mut SpArena) {
    if arena.is_null() {
        return;
    }
    // Guard against re-entrant `reset` / `drop` invoked from inside a dtor.
    {
        // SAFETY: `arena` is non-null and live.
        let arena_ref = unsafe { &mut *arena };
        if arena_ref.tearing_down {
            panic_with_str("sp_arena_reset: re-entrant arena reset during teardown");
        }
        arena_ref.tearing_down = true;
    }
    // SAFETY: `arena` remains live throughout destructor execution.
    unsafe { drain_dtors_lifo(arena) };
    // SAFETY: destructors have completed; no alias to `arena` is active.
    let arena_ref = unsafe { &mut *arena };
    arena_ref.tearing_down = false;
    arena_ref.next_chunk_cap = INITIAL_CHUNK_SIZE;
    if arena_ref.chunks.len() > 1 {
        arena_ref.chunks.truncate(1);
    }
    if let Some(first) = arena_ref.chunks.first_mut() {
        if first.layout.size() > INITIAL_CHUNK_SIZE {
            arena_ref.chunks.clear();
        } else {
            first.offset = 0;
        }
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
    {
        // SAFETY: `arena` is non-null and live.
        let arena_ref = unsafe { &mut *arena };
        if arena_ref.tearing_down {
            panic_with_str("sp_arena_drop: re-entrant arena drop during teardown");
        }
        arena_ref.tearing_down = true;
    }
    // SAFETY: `arena` remains live until `drain_dtors_lifo` finishes.
    unsafe { drain_dtors_lifo(arena) };
    // SAFETY: `arena` was created by `sp_arena_init` via `Box::into_raw`.
    let _boxed = unsafe { Box::from_raw(arena) };
}

#[cfg(test)]
#[path = "arena_test.rs"]
mod tests;
