//! Bulk and raw-slice array operations (`reverse`, `sort`, `join`, `format`,
//! `eq`, fixed-array helpers, and `sp_string_split`).

use std::alloc::dealloc;
use std::ptr;

use crate::array::{
    alloc_buffer, buffer_layout, checked_index, copy_and_retain, elem_ptr_const, elem_ptr_mut,
    normalize_negative_index, require_array_ref, require_type_desc, sp_array_ensure_unique,
    sp_array_from_raw, sp_array_new, sp_array_retain, SpArrayHeader,
};
use crate::panic::panic_with_str;
use crate::string::{sp_string_as_str, sp_string_new_from_str, sp_string_release, SpStringHeader};
use crate::type_desc::{u64_to_usize, usize_to_i64, usize_to_u64, SpTypeDesc, SP_STRING_TYPE_DESC};

/// Reverses `*arr_slot` in-place (returning a retained handle) or returns a new
/// reversed `SpArray` when `in_place` is `false`.
///
/// # Safety
/// `arr_slot` must point to a live array handle (writable when `in_place` is `true`).
#[no_mangle]
pub unsafe extern "C" fn sp_array_reverse(
    arr_slot: *mut *mut SpArrayHeader,
    in_place: bool,
) -> *mut SpArrayHeader {
    // SAFETY: caller guarantees `arr_slot` points to a valid handle when non-null.
    let slot = unsafe { arr_slot.as_ref() }
        .unwrap_or_else(|| panic_with_str("sp_array_reverse: null slot"));
    if in_place {
        // SAFETY: caller guarantees writable `arr_slot`.
        unsafe { sp_array_ensure_unique(arr_slot) };
        // SAFETY: `*arr_slot` is uniquely owned and valid.
        unsafe {
            let hdr = &mut **arr_slot;
            let len = u64_to_usize(hdr.len);
            let desc = require_type_desc(hdr.desc, "sp_array_reverse");
            let stride = desc.stride();
            if stride > 0 {
                for idx in 0..(len / 2) {
                    ptr::swap_nonoverlapping(
                        elem_ptr_mut(hdr, idx),
                        elem_ptr_mut(hdr, len - 1 - idx),
                        stride,
                    );
                }
            }
            return sp_array_retain(*arr_slot);
        }
    }
    // SAFETY: caller guarantees `*arr_slot` is a live `SpArrayHeader` when non-null.
    let hdr = unsafe { require_array_ref(*slot, "sp_array_reverse") };
    // SAFETY: `hdr.desc` is a valid static descriptor when non-null.
    let desc = unsafe { require_type_desc(hdr.desc, "sp_array_reverse") };
    let len = u64_to_usize(hdr.len);
    // SAFETY: `hdr` and `desc` are live and valid across the copy loop.
    unsafe {
        let out = sp_array_new(hdr.desc, hdr.len);
        let out_hdr = &mut *out;
        for idx in 0..len {
            copy_and_retain(
                desc,
                elem_ptr_const(hdr, len - 1 - idx),
                elem_ptr_mut(out_hdr, idx),
            );
        }
        out_hdr.len = hdr.len;
        out
    }
}

/// Builds a new `SpArray` by copying retained elements from `snapshot` in `order`.
///
/// # Safety
/// `snapshot` must point to a live `SpArrayHeader` with `order` containing valid
/// indices `< (*snapshot).len`.
unsafe fn build_sorted_from_snapshot(
    snapshot: *const SpArrayHeader,
    order: &[usize],
) -> *mut SpArrayHeader {
    // SAFETY: `snapshot` is a retained immutable `SpArrayHeader` with `len == order.len()`.
    unsafe {
        let src_hdr = &*snapshot;
        let desc = require_type_desc(src_hdr.desc, "build_sorted_from_snapshot");
        let out = sp_array_new(src_hdr.desc, src_hdr.len);
        let out_hdr = &mut *out;
        for (dst_idx, &src_idx) in order.iter().enumerate() {
            copy_and_retain(
                desc,
                elem_ptr_const(src_hdr, src_idx),
                elem_ptr_mut(out_hdr, dst_idx),
            );
        }
        out_hdr.len = src_hdr.len;
        out
    }
}

/// Permutes `*arr_slot` into `order` (in-place without retain/drop, or into a fresh copy).
///
/// # Safety
/// `*arr_slot` must point to a live `SpArrayHeader` (uniquely owned when `in_place` is `true`),
/// and `order` must be a valid permutation of `0..(*(*arr_slot)).len`.
unsafe fn apply_sort_order(
    arr_slot: *mut *mut SpArrayHeader,
    order: &[usize],
    in_place: bool,
) -> *mut SpArrayHeader {
    // SAFETY: caller guarantees `*arr_slot` is a live `SpArrayHeader` and
    // uniquely owned when `in_place` is `true`.
    let src_hdr = unsafe { &**arr_slot };
    let len = u64_to_usize(src_hdr.len);
    // SAFETY: `src_hdr.desc` is validated to be non-null before use.
    let desc = unsafe { require_type_desc(src_hdr.desc, "apply_sort_order") };
    let stride = desc.stride();
    if in_place {
        if stride > 0 && len > 1 {
            let tmp_buf = alloc_buffer(desc, len);
            // SAFETY: `tmp_buf` holds `len * stride` bytes; moves elements without retain/release.
            unsafe {
                for (dst_idx, &src_idx) in order.iter().enumerate() {
                    ptr::copy_nonoverlapping(
                        elem_ptr_const(src_hdr, src_idx),
                        tmp_buf.add(dst_idx * stride),
                        stride,
                    );
                }
                ptr::copy_nonoverlapping(tmp_buf, src_hdr.data, len * stride);
                if let Some(layout) = buffer_layout(desc, len) {
                    dealloc(tmp_buf, layout);
                }
            }
        }
        // SAFETY: `*arr_slot` is valid.
        return unsafe { sp_array_retain(*arr_slot) };
    }
    // SAFETY: `*arr_slot` is valid and `order` is a permutation of `0..len`.
    unsafe { build_sorted_from_snapshot(*arr_slot, order) }
}

/// Stable-sorts `*arr_slot` using `desc.cmp_fn` (default ordering).
///
/// # Safety
/// `arr_slot` must point to a live array handle (writable when `in_place` is `true`).
#[no_mangle]
pub unsafe extern "C" fn sp_array_sort(
    arr_slot: *mut *mut SpArrayHeader,
    reverse: bool,
    in_place: bool,
) -> *mut SpArrayHeader {
    // SAFETY: caller guarantees `arr_slot` points to a valid handle when non-null.
    let slot =
        unsafe { arr_slot.as_ref() }.unwrap_or_else(|| panic_with_str("sp_array_sort: null slot"));
    if in_place {
        // SAFETY: caller guarantees writable `arr_slot`.
        unsafe { sp_array_ensure_unique(arr_slot) };
    }
    // SAFETY: `*arr_slot` is a live `SpArrayHeader` when non-null.
    let src_hdr =
        unsafe { require_array_ref(if in_place { *arr_slot } else { *slot }, "sp_array_sort") };
    let len = u64_to_usize(src_hdr.len);
    // SAFETY: `src_hdr.desc` points to a valid static descriptor when non-null.
    let desc = unsafe { require_type_desc(src_hdr.desc, "sp_array_sort") };
    let mut order: Vec<usize> = (0..len).collect();
    order.sort_by(|&a, &b| {
        // SAFETY: `a` and `b` are valid indices into `src_hdr`.
        let cmp = unsafe { desc.cmp_elem(elem_ptr_const(src_hdr, a), elem_ptr_const(src_hdr, b)) };
        let ord = cmp.cmp(&0);
        if reverse {
            ord.reverse()
        } else {
            ord
        }
    });
    // SAFETY: `order` is a permutation of `0..len` and `*arr_slot` is valid.
    unsafe { apply_sort_order(arr_slot, &order, in_place) }
}

/// Comparator trampoline signature passed to `sp_array_sort_by`.
pub type SpSortCmpTrampoline =
    unsafe extern "C" fn(*const u8, *const u8, *const u8, *mut u8) -> i64;

/// Stable-sorts `*arr_slot` using a Sapphire closure comparator trampoline.
///
/// # Safety
/// `arr_slot` must point to a live array handle (writable when `in_place` is `true`),
/// and `trampoline` must be valid to invoke with `(elem_a, elem_b, fn_ptr, env_ptr)`.
#[no_mangle]
pub unsafe extern "C" fn sp_array_sort_by(
    arr_slot: *mut *mut SpArrayHeader,
    trampoline: SpSortCmpTrampoline,
    fn_ptr: *const u8,
    env_ptr: *mut u8,
    reverse: bool,
    in_place: bool,
) -> *mut SpArrayHeader {
    // SAFETY: caller guarantees `arr_slot` points to a valid handle when non-null.
    let slot = unsafe { arr_slot.as_ref() }
        .unwrap_or_else(|| panic_with_str("sp_array_sort_by: null slot"));
    let raw = *slot;
    // SAFETY: validates `*arr_slot` is non-null before retaining.
    let _ = unsafe { require_array_ref(raw, "sp_array_sort_by") };
    // Retain an immutable CoW snapshot before invoking the arbitrary user
    // comparator so any re-entrant mutation clones away from `snapshot` and
    // can never invalidate element pointers or cause `order.len() != len` OOB.
    // SAFETY: `raw` was verified non-null above and points to a live `SpArrayHeader`.
    let snapshot = unsafe { sp_array_retain(raw) };
    // SAFETY: `snapshot` is a retained live `SpArrayHeader`.
    let len = u64_to_usize(unsafe { (*snapshot).len });
    let mut order: Vec<usize> = (0..len).collect();
    order.sort_by(|&a, &b| {
        // SAFETY: `snapshot` is kept alive and immutable via `refcount >= 2`
        // for the entire duration of `sort_by`.
        let cmp = unsafe {
            let snap_hdr = &*snapshot;
            trampoline(
                elem_ptr_const(snap_hdr, a),
                elem_ptr_const(snap_hdr, b),
                fn_ptr,
                env_ptr,
            )
        };
        let ord = cmp.cmp(&0);
        if reverse {
            ord.reverse()
        } else {
            ord
        }
    });
    // SAFETY: if `in_place` and the comparator neither re-entrantly replaced
    // `*arr_slot` nor retained another handle (`refcount == 2`), release our
    // temporary snapshot ref and permute elements in place without running
    // copy/retain or element destructors. Otherwise build a sorted CoW array
    // from the immutable `snapshot`.
    unsafe {
        if in_place && *arr_slot == snapshot && (*snapshot).refcount.get() == 2 {
            crate::array::sp_array_release(snapshot);
            return apply_sort_order(arr_slot, &order, true);
        }
        let sorted = build_sorted_from_snapshot(snapshot, &order);
        if in_place {
            let prev = *arr_slot;
            *arr_slot = sp_array_retain(sorted);
            crate::array::sp_array_release(prev);
        }
        crate::array::sp_array_release(snapshot);
        sorted
    }
}

/// Reverses a fixed-size array buffer in place.
///
/// # Safety
/// `desc` must be valid; `elems` must hold `count` writable initialized elements.
#[no_mangle]
pub unsafe extern "C" fn sp_raw_array_reverse(desc: *const SpTypeDesc, elems: *mut u8, count: u64) {
    // SAFETY: Caller guarantees `desc` is valid when non-null.
    let desc_ref = unsafe { require_type_desc(desc, "sp_raw_array_reverse") };
    let len = u64_to_usize(count);
    let stride = desc_ref.stride();
    if stride > 0 {
        // SAFETY: `elems` is writable for `len * stride` bytes.
        unsafe {
            for idx in 0..(len / 2) {
                ptr::swap_nonoverlapping(
                    elems.add(idx * stride),
                    elems.add((len - 1 - idx) * stride),
                    stride,
                );
            }
        }
    }
}

/// Returns `true` if the raw fixed-size buffer contains an element equal to `elem`.
///
/// # Safety
/// `desc` must be valid; `elems` must hold `count` initialized elements; `elem` initialized.
#[no_mangle]
pub unsafe extern "C" fn sp_raw_array_contains(
    desc: *const SpTypeDesc,
    elems: *const u8,
    count: u64,
    elem: *const u8,
) -> bool {
    // SAFETY: Caller guarantees `desc` is valid when non-null.
    let desc_ref = unsafe { require_type_desc(desc, "sp_raw_array_contains") };
    let stride = desc_ref.stride();
    // SAFETY: `elems` is valid for `count` elements.
    unsafe {
        for idx in 0..u64_to_usize(count) {
            let cur = if stride == 0 {
                crate::type_desc::dangling_aligned(desc_ref.align())
            } else {
                elems.add(idx * stride)
            };
            if desc_ref.eq_elem(cur, elem) {
                return true;
            }
        }
        false
    }
}

/// Swaps elements at `i` and `j` inside a fixed-size array buffer (negative supported).
///
/// # Safety
/// `desc` must be valid; `elems` must point to `count` writable initialized elements.
#[no_mangle]
pub unsafe extern "C" fn sp_raw_array_swap(
    desc: *const SpTypeDesc,
    elems: *mut u8,
    count: u64,
    i: i64,
    j: i64,
) {
    // SAFETY: Caller guarantees `desc` is valid when non-null.
    let desc_ref = unsafe { require_type_desc(desc, "sp_raw_array_swap") };
    let len = u64_to_usize(count);
    let Some(pos_i) = checked_index(normalize_negative_index(i, len), len) else {
        return;
    };
    let Some(pos_j) = checked_index(normalize_negative_index(j, len), len) else {
        return;
    };
    if pos_i == pos_j {
        return;
    }
    let stride = desc_ref.stride();
    if stride > 0 {
        // SAFETY: `pos_i != pos_j`, both `< len`, and `elems` is writable.
        unsafe {
            ptr::swap_nonoverlapping(elems.add(pos_i * stride), elems.add(pos_j * stride), stride);
        }
    }
}

/// Slices a fixed-size array buffer `[start..end)` into a new dynamic `SpArray`.
///
/// # Safety
/// `desc` must be valid; `elems` must hold `count` initialized elements.
#[no_mangle]
pub unsafe extern "C" fn sp_raw_array_slice(
    desc: *const SpTypeDesc,
    elems: *const u8,
    count: u64,
    start: i64,
    has_end: bool,
    end: i64,
) -> *mut SpArrayHeader {
    // SAFETY: Caller guarantees `desc` is valid when non-null.
    let desc_ref = unsafe { require_type_desc(desc, "sp_raw_array_slice") };
    let len = u64_to_usize(count);
    let len_i64 = usize_to_i64(len);
    let start_pos =
        usize::try_from(normalize_negative_index(start, len).clamp(0, len_i64)).unwrap_or(len);
    let end_pos = if has_end {
        usize::try_from(normalize_negative_index(end, len).clamp(0, len_i64)).unwrap_or(len)
    } else {
        len
    };
    if start_pos >= end_pos {
        // SAFETY: `desc` is valid.
        return unsafe { sp_array_new(desc, 0) };
    }
    let slice_len = usize_to_u64(end_pos - start_pos);
    let stride = desc_ref.stride();
    // SAFETY: `start_pos < end_pos <= len`.
    unsafe {
        let start_ptr = if stride == 0 {
            crate::type_desc::dangling_aligned(desc_ref.align())
        } else {
            elems.add(start_pos * stride)
        };
        sp_array_from_raw(desc, start_ptr, slice_len, true)
    }
}

/// Joins `count` contiguous elements described by `desc` with `sep` (default `", "`).
///
/// # Safety
/// `desc` must be valid; `elems` must hold `count` initialized elements; `sep`
/// must be valid or null when `has_sep` is `true`.
#[no_mangle]
pub unsafe extern "C" fn sp_raw_array_join(
    desc: *const SpTypeDesc,
    elems: *const u8,
    count: u64,
    has_sep: bool,
    sep: *const SpStringHeader,
) -> *mut SpStringHeader {
    // SAFETY: Caller guarantees `desc` is valid when non-null.
    let desc_ref = unsafe { require_type_desc(desc, "sp_raw_array_join") };
    let delimiter = if has_sep {
        // SAFETY: `sep` is a valid `SpString` pointer or null.
        unsafe { sp_string_as_str(sep) }
    } else {
        ", "
    };
    let stride = desc_ref.stride();
    let len = u64_to_usize(count);
    let mut out = String::new();
    for idx in 0..len {
        if idx > 0 {
            out.push_str(delimiter);
        }
        // SAFETY: `idx < len` and `elems` holds `len` elements of `stride` bytes.
        let elem = if stride == 0 {
            crate::type_desc::dangling_aligned(desc_ref.align())
        } else {
            unsafe { elems.add(idx * stride) }
        };
        // SAFETY: `elem` points to an initialized element matching `desc_ref`.
        let piece = unsafe { desc_ref.fmt_str_elem(elem) };
        // SAFETY: `piece` is a newly allocated owned `SpStringHeader`.
        let piece_str = unsafe { sp_string_as_str(piece) };
        out.push_str(piece_str);
        // SAFETY: `piece` is owned locally and no longer borrowed via `piece_str`.
        unsafe { sp_string_release(piece) };
    }
    sp_string_new_from_str(&out)
}

/// Joins elements of `arr` into a newly allocated `SpString`.
///
/// # Safety
/// `arr` must point to a live `SpArrayHeader`; `sep` must be valid when `has_sep`.
#[no_mangle]
pub unsafe extern "C" fn sp_array_join(
    arr: *const SpArrayHeader,
    has_sep: bool,
    sep: *const SpStringHeader,
) -> *mut SpStringHeader {
    // SAFETY: Caller guarantees `arr` is a live `SpArrayHeader` when non-null.
    let hdr = unsafe { require_array_ref(arr, "sp_array_join") };
    // SAFETY: `hdr.data` holds `hdr.len` valid elements.
    unsafe { sp_raw_array_join(hdr.desc, hdr.data, hdr.len, has_sep, sep) }
}

/// Formats `count` contiguous elements described by `desc` as `"[a, b, c]"`.
///
/// # Safety
/// `desc` must be valid; `elems` must hold `count` initialized elements.
#[no_mangle]
pub unsafe extern "C" fn sp_raw_array_format(
    desc: *const SpTypeDesc,
    elems: *const u8,
    count: u64,
) -> *mut SpStringHeader {
    // SAFETY: Caller guarantees `desc` is valid when non-null.
    let desc_ref = unsafe { require_type_desc(desc, "sp_raw_array_format") };
    let stride = desc_ref.stride();
    let len = u64_to_usize(count);
    let mut out = String::from("[");
    for idx in 0..len {
        if idx > 0 {
            out.push_str(", ");
        }
        let elem = if stride == 0 {
            crate::type_desc::dangling_aligned(desc_ref.align())
        } else {
            // SAFETY: `idx < len`.
            unsafe { elems.add(idx * stride) }
        };
        let piece = unsafe { desc_ref.fmt_repr_elem(elem) };
        let piece_str = unsafe { sp_string_as_str(piece) };
        out.push_str(piece_str);
        unsafe { sp_string_release(piece) };
    }
    out.push(']');
    sp_string_new_from_str(&out)
}

/// Formats `arr` as `"[a, b, c]"` for `FormatValue` / f-string interpolation.
///
/// # Safety
/// If non-null, `arr` must point to a live `SpArrayHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_array_format(arr: *const SpArrayHeader) -> *mut SpStringHeader {
    if arr.is_null() {
        return sp_string_new_from_str("[]");
    }
    // SAFETY: `arr` is a live `SpArrayHeader`.
    let hdr = unsafe { &*arr };
    // SAFETY: `hdr.data` holds `hdr.len` valid elements.
    unsafe { sp_raw_array_format(hdr.desc, hdr.data, hdr.len) }
}

/// Structural equality comparison of two `SpArray`s.
///
/// # Safety
/// If non-null, `a` and `b` must point to live `SpArrayHeader`s of the same element type.
#[no_mangle]
pub unsafe extern "C" fn sp_array_eq(a: *const SpArrayHeader, b: *const SpArrayHeader) -> bool {
    if a.is_null() && b.is_null() {
        return true;
    }
    if a.is_null() || b.is_null() {
        return false;
    }
    // SAFETY: both `a` and `b` are live `SpArrayHeader`s with valid `desc`.
    unsafe {
        let hdr_a = &*a;
        let hdr_b = &*b;
        if hdr_a.len != hdr_b.len {
            return false;
        }
        let desc = &*hdr_a.desc;
        for idx in 0..u64_to_usize(hdr_a.len) {
            if !desc.eq_elem(elem_ptr_const(hdr_a, idx), elem_ptr_const(hdr_b, idx)) {
                return false;
            }
        }
        true
    }
}

/// Splits `s` by `sep` (or whitespace when `!has_sep`, or UTF-8 chars when `sep == ""`).
///
/// # Safety
/// If non-null, `s` and `sep` must point to live `SpStringHeader`s.
#[no_mangle]
pub unsafe extern "C" fn sp_string_split(
    s: *const SpStringHeader,
    has_sep: bool,
    sep: *const SpStringHeader,
) -> *mut SpArrayHeader {
    // SAFETY: `s` and `sep` are valid `SpString` pointers or null.
    let text = unsafe { sp_string_as_str(s) };
    let mut parts: Vec<*mut SpStringHeader> = Vec::new();
    if has_sep {
        let delim = unsafe { sp_string_as_str(sep) };
        if delim.is_empty() {
            let mut buf = [0_u8; 4];
            for ch in text.chars() {
                let encoded = ch.encode_utf8(&mut buf);
                parts.push(sp_string_new_from_str(encoded));
            }
        } else {
            for part in text.split(delim) {
                parts.push(sp_string_new_from_str(part));
            }
        }
    } else {
        for word in text.split_whitespace() {
            parts.push(sp_string_new_from_str(word));
        }
    }
    let count = usize_to_u64(parts.len());
    // SAFETY: `parts` holds `count` owned `*mut SpStringHeader` values moved into the array.
    unsafe {
        sp_array_from_raw(
            &raw const SP_STRING_TYPE_DESC,
            parts.as_ptr().cast::<u8>(),
            count,
            false,
        )
    }
}

/// Element deep-copy callback invoked by `sp_array_deep_copy`.
pub type SpCopyElemFn = unsafe extern "C" fn(*const u8, *mut u8);

/// Allocates a new array by invoking `copy_fn(src_elem, dst_elem)` per element.
///
/// # Safety
/// `src` must point to a live `SpArrayHeader` and `copy_fn` must initialize `dst_elem`.
#[no_mangle]
pub unsafe extern "C" fn sp_array_deep_copy(
    src: *const SpArrayHeader,
    copy_fn: SpCopyElemFn,
) -> *mut SpArrayHeader {
    // SAFETY: Caller guarantees `src` is a live `SpArrayHeader` when non-null.
    let src_ref = unsafe { require_array_ref(src, "sp_array_deep_copy") };
    // SAFETY: `src_ref.desc` is valid and `copy_fn` initializes `dst_el`.
    unsafe {
        let len = u64_to_usize(src_ref.len);
        let dst = sp_array_new(src_ref.desc, src_ref.len);
        let dst_ref = &mut *dst;
        let stride = (*src_ref.desc).stride();
        for idx in 0..len {
            let src_el = elem_ptr_const(src_ref, idx);
            let dst_el = if stride == 0 {
                crate::type_desc::dangling_aligned((*src_ref.desc).align())
            } else {
                dst_ref.data.add(idx * stride)
            };
            copy_fn(src_el, dst_el);
        }
        dst_ref.len = src_ref.len;
        dst
    }
}
