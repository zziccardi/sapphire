//! Unit tests for `SpArena` bump allocation, reset, and LIFO teardown.

use std::ptr;
use std::sync::atomic::{AtomicI64, Ordering};

use super::*;

static DROP_TRACE: AtomicI64 = AtomicI64::new(0);

unsafe extern "C" fn record_tag(ptr: *mut u8) {
    // SAFETY: test stores an `i64` tag inside the arena-allocated slot.
    let val = unsafe { ptr.cast::<i64>().read_unaligned() };
    let prev = DROP_TRACE.load(Ordering::SeqCst);
    DROP_TRACE.store(prev * 10 + val, Ordering::SeqCst);
}

#[test]
fn arena_allocates_across_chunks_resets_and_runs_dtors_lifo() {
    DROP_TRACE.store(0, Ordering::SeqCst);
    let arena = sp_arena_init();
    // SAFETY: `arena` is freshly allocated and owned by this test.
    unsafe {
        let p1 = sp_arena_alloc(arena, 8, 8);
        p1.cast::<i64>().write_unaligned(1);
        sp_arena_register_dtor(arena, p1, record_tag);

        let p2 = sp_arena_alloc(arena, 8, 8);
        p2.cast::<i64>().write_unaligned(2);
        sp_arena_register_dtor(arena, p2, record_tag);

        // Allocate a jumbo block to force a second chunk.
        let jumbo = sp_arena_alloc(arena, 8192, 16);
        assert!(!jumbo.is_null());

        sp_arena_reset(arena);
        assert_eq!(DROP_TRACE.load(Ordering::SeqCst), 21);

        let p3 = sp_arena_alloc(arena, 8, 8);
        p3.cast::<i64>().write_unaligned(3);
        sp_arena_register_dtor(arena, p3, record_tag);

        sp_arena_drop(arena);
        assert_eq!(DROP_TRACE.load(Ordering::SeqCst), 213);
        // Dropping null is a safe no-op.
        sp_arena_drop(ptr::null_mut());
    }
}

#[test]
fn arena_respects_overaligned_requests_and_reentrant_dtor() {
    unsafe extern "C" fn reentrant_dtor(ptr: *mut u8) {
        let arena_ptr = unsafe { ptr.cast::<*mut SpArena>().read_unaligned() };
        let extra = unsafe { sp_arena_alloc(arena_ptr, 16, 16) };
        assert!(!extra.is_null());
    }

    let arena = sp_arena_init();
    // SAFETY: `arena` is freshly allocated and owned by this test.
    unsafe {
        let _pad = sp_arena_alloc(arena, 1, 1);
        let p64 = sp_arena_alloc(arena, 64, 64);
        assert_eq!((p64 as usize) % 64, 0);

        let slot = sp_arena_alloc(arena, std::mem::size_of::<*mut SpArena>() as u64, 8);
        slot.cast::<*mut SpArena>().write_unaligned(arena);
        sp_arena_register_dtor(arena, slot, reentrant_dtor);

        sp_arena_drop(arena);
    }
}
