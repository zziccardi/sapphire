//! Runtime type descriptors (`SpTypeDesc`) for generic `CoW` collections.
//!
//! `SpArray` and `SpMap` store arbitrary Sapphire element, key, and value types
//! without duplicating container logic per monomorphized type. Instead, LLVM
//! codegen emits one constant `SpTypeDesc` per element/key/value type with
//! size, alignment, and optional function pointers for RC retain, RAII drop,
//! structural equality, hashing, ordering, and string formatting.

use std::collections::hash_map::RandomState;
use std::hash::{BuildHasher, Hasher};
use std::ptr;
use std::slice;
use std::sync::OnceLock;

use crate::array::{
    sp_array_eq, sp_array_format, sp_array_release, sp_array_retain, SpArrayHeader,
};
use crate::map::{sp_map_eq, sp_map_format, sp_map_release, sp_map_retain, SpMapHeader};
use crate::panic::panic_with_str;
use crate::string::{
    sp_string_as_str, sp_string_cmp, sp_string_eq, sp_string_from_bool, sp_string_from_float,
    sp_string_from_int, sp_string_new_from_str, sp_string_release, sp_string_retain,
    SpStringHeader,
};

/// Element/key/value runtime operations table consumed by `SpArray` and `SpMap`.
#[repr(C)]
pub struct SpTypeDesc {
    pub elem_size: u64,
    pub elem_align: u64,
    pub retain_fn: Option<unsafe extern "C" fn(*const u8)>,
    pub release_fn: Option<unsafe extern "C" fn(*mut u8)>,
    pub eq_fn: Option<unsafe extern "C" fn(*const u8, *const u8) -> bool>,
    pub hash_fn: Option<unsafe extern "C" fn(*const u8) -> u64>,
    pub cmp_fn: Option<unsafe extern "C" fn(*const u8, *const u8) -> i64>,
    pub fmt_repr_fn: Option<unsafe extern "C" fn(*const u8) -> *mut SpStringHeader>,
    pub fmt_str_fn: Option<unsafe extern "C" fn(*const u8) -> *mut SpStringHeader>,
}

// `SpTypeDesc` holds immutable size metadata and stateless `extern "C"` function
// pointers, so sharing static descriptors across threads is sound.
unsafe impl Sync for SpTypeDesc {}

/// Static `SpTypeDesc` for `String`, used directly by `sp_string_split`.
pub static SP_STRING_TYPE_DESC: SpTypeDesc = SpTypeDesc {
    elem_size: std::mem::size_of::<*mut SpStringHeader>() as u64,
    elem_align: std::mem::align_of::<*mut SpStringHeader>() as u64,
    retain_fn: Some(sp_td_str_retain),
    release_fn: Some(sp_td_str_release),
    eq_fn: Some(sp_td_str_eq),
    hash_fn: Some(sp_td_str_hash),
    cmp_fn: Some(sp_td_str_cmp),
    fmt_repr_fn: Some(sp_td_str_fmt_repr),
    fmt_str_fn: Some(sp_td_str_fmt_str),
};

/// Converts `u64` to `usize`, panicking on overflow.
#[must_use]
pub fn u64_to_usize(val: u64) -> usize {
    usize::try_from(val).unwrap_or_else(|_| panic_with_str("Collection size exceeds address space"))
}

/// Converts `usize` to `u64`, panicking on overflow.
#[must_use]
pub fn usize_to_u64(val: usize) -> u64 {
    u64::try_from(val).unwrap_or_else(|_| panic_with_str("Collection size exceeds u64"))
}

/// Converts `usize` to `i64`, panicking on overflow.
#[must_use]
pub fn usize_to_i64(val: usize) -> i64 {
    i64::try_from(val).unwrap_or_else(|_| panic_with_str("Collection size exceeds i64"))
}

/// Rounds `offset` up to the next multiple of `align` (a non-zero power of two).
#[must_use]
pub fn align_up(offset: usize, align: usize) -> usize {
    if align <= 1 {
        return offset;
    }
    let rem = offset % align;
    if rem == 0 {
        offset
    } else {
        offset
            .checked_add(align - rem)
            .unwrap_or_else(|| panic_with_str("Layout alignment overflow"))
    }
}

/// Returns a non-null dangling pointer aligned to `align.max(1)` for ZST elements.
#[must_use]
pub fn dangling_aligned(align: usize) -> *mut u8 {
    ptr::without_provenance_mut(align.max(1))
}

/// Properly aligned heap staging slot for dynamically typed FFI elements.
///
/// Using `Vec<u8>` only guarantees 1-byte alignment, which triggers alignment
/// UB when compiler-generated `retain_fn` / `release_fn` / `copy_fn` thunks
/// perform aligned loads/stores on `i64`, pointers, or over-aligned structs.
pub(crate) struct AlignedStagingBuf {
    ptr: *mut u8,
    layout: Option<std::alloc::Layout>,
}

impl AlignedStagingBuf {
    #[must_use]
    pub(crate) fn new(size: usize, align: usize) -> Self {
        let effective_align = align.max(1);
        if size == 0 {
            return Self {
                ptr: dangling_aligned(effective_align),
                layout: None,
            };
        }
        let layout = std::alloc::Layout::from_size_align(size, effective_align)
            .unwrap_or_else(|_| panic_with_str("Staging buffer layout overflow"));
        // SAFETY: `size > 0` and `effective_align` is a valid non-zero power of two.
        let ptr = unsafe { std::alloc::alloc(layout) };
        if ptr.is_null() {
            std::alloc::handle_alloc_error(layout);
        }
        Self {
            ptr,
            layout: Some(layout),
        }
    }

    #[must_use]
    pub(crate) const fn as_ptr(&self) -> *const u8 {
        self.ptr
    }

    #[must_use]
    pub(crate) const fn as_mut_ptr(&self) -> *mut u8 {
        self.ptr
    }
}

impl Drop for AlignedStagingBuf {
    fn drop(&mut self) {
        if let Some(layout) = self.layout {
            // SAFETY: `self.ptr` was allocated with `layout` in `AlignedStagingBuf::new`.
            unsafe { std::alloc::dealloc(self.ptr, layout) };
        }
    }
}

/// Computes the combined `(Layout, payload_offset)` for a contiguous `[H | payload]` block.
#[must_use]
pub(crate) fn header_payload_layout<H>(
    payload_size: u64,
    payload_align: u64,
    context: &str,
) -> (std::alloc::Layout, usize) {
    let header_layout = std::alloc::Layout::new::<H>();
    let size = u64_to_usize(payload_size);
    let align = u64_to_usize(payload_align).max(1);
    let Ok(payload_layout) = std::alloc::Layout::from_size_align(size, align) else {
        panic_with_str(&format!("invalid {context} payload layout"));
    };
    let Ok((combined, offset)) = header_layout.extend(payload_layout) else {
        panic_with_str(&format!("{context} block layout overflow"));
    };
    (combined.pad_to_align(), offset)
}

static PROCESS_HASH_STATE: OnceLock<RandomState> = OnceLock::new();

/// Computes a per-process randomly seeded 64-bit SipHash-1-3 hash over `bytes`.
///
/// Uses Rust `std`'s `RandomState` to prevent algorithmic `HashDoS` collisions
/// while preserving consistent hashes within a single process lifetime.
#[must_use]
pub fn siphash_bytes(bytes: &[u8]) -> u64 {
    let state = PROCESS_HASH_STATE.get_or_init(RandomState::new);
    let mut hasher = state.build_hasher();
    hasher.write(bytes);
    hasher.finish()
}

impl SpTypeDesc {
    /// Returns the element stride in bytes as `usize`.
    #[must_use]
    pub fn stride(&self) -> usize {
        u64_to_usize(self.elem_size)
    }

    /// Returns the element alignment (at least 1) as `usize`.
    #[must_use]
    pub fn align(&self) -> usize {
        if self.elem_align == 0 {
            1
        } else {
            u64_to_usize(self.elem_align)
        }
    }

    /// Retains an RC element stored at `elem_ptr`, if this type needs retaining.
    ///
    /// # Safety
    /// `elem_ptr` must point to a valid initialized value of this descriptor's type.
    pub unsafe fn retain_elem(&self, elem_ptr: *const u8) {
        if let Some(retain_fn) = self.retain_fn {
            // SAFETY: caller guarantees `elem_ptr` holds a live value of this type.
            unsafe { retain_fn(elem_ptr) };
        }
    }

    /// Releases or destroys an element stored at `elem_ptr`, if needed.
    ///
    /// # Safety
    /// `elem_ptr` must point to a valid initialized value of this descriptor's type.
    pub unsafe fn release_elem(&self, elem_ptr: *mut u8) {
        if let Some(release_fn) = self.release_fn {
            // SAFETY: caller guarantees `elem_ptr` holds a live value of this type.
            unsafe { release_fn(elem_ptr) };
        }
    }

    /// Compares two elements for structural equality.
    ///
    /// # Safety
    /// Both pointers must point to valid initialized values of this descriptor's type.
    #[must_use]
    pub unsafe fn eq_elem(&self, lhs: *const u8, rhs: *const u8) -> bool {
        if let Some(eq_fn) = self.eq_fn {
            // SAFETY: caller guarantees both pointers hold live values of this type.
            return unsafe { eq_fn(lhs, rhs) };
        }
        let size = self.stride();
        if size == 0 {
            return true;
        }
        // SAFETY: both pointers are readable for `size` bytes.
        let lhs_bytes = unsafe { slice::from_raw_parts(lhs, size) };
        // SAFETY: both pointers are readable for `size` bytes.
        let rhs_bytes = unsafe { slice::from_raw_parts(rhs, size) };
        lhs_bytes == rhs_bytes
    }

    /// Computes a 64-bit hash for a map key stored at `elem_ptr`.
    ///
    /// # Safety
    /// `elem_ptr` must point to a valid initialized value of this descriptor's type.
    #[must_use]
    pub unsafe fn hash_elem(&self, elem_ptr: *const u8) -> u64 {
        if let Some(hash_fn) = self.hash_fn {
            // SAFETY: caller guarantees `elem_ptr` holds a live value of this type.
            return unsafe { hash_fn(elem_ptr) };
        }
        let size = self.stride();
        if size == 0 {
            return 0;
        }
        // SAFETY: `elem_ptr` is readable for `size` bytes.
        let bytes = unsafe { slice::from_raw_parts(elem_ptr, size) };
        siphash_bytes(bytes)
    }

    /// Compares two elements for `Array.sort`, returning `< 0`, `0`, or `> 0`.
    ///
    /// # Safety
    /// Both pointers must point to valid initialized values of this descriptor's type.
    #[must_use]
    pub unsafe fn cmp_elem(&self, lhs: *const u8, rhs: *const u8) -> i64 {
        if let Some(cmp_fn) = self.cmp_fn {
            // SAFETY: caller guarantees both pointers hold live values of this type.
            return unsafe { cmp_fn(lhs, rhs) };
        }
        0
    }

    /// Formats an element using collection-repr style (strings single-quoted).
    ///
    /// # Safety
    /// `elem_ptr` must point to a valid initialized value of this descriptor's type.
    #[must_use]
    pub unsafe fn fmt_repr_elem(&self, elem_ptr: *const u8) -> *mut SpStringHeader {
        if let Some(fmt_fn) = self.fmt_repr_fn {
            // SAFETY: caller guarantees `elem_ptr` holds a live value of this type.
            return unsafe { fmt_fn(elem_ptr) };
        }
        sp_string_new_from_str("<value>")
    }

    /// Formats an element using plain string style (strings unquoted).
    ///
    /// # Safety
    /// `elem_ptr` must point to a valid initialized value of this descriptor's type.
    #[must_use]
    pub unsafe fn fmt_str_elem(&self, elem_ptr: *const u8) -> *mut SpStringHeader {
        if let Some(fmt_fn) = self.fmt_str_fn {
            // SAFETY: caller guarantees `elem_ptr` holds a live value of this type.
            return unsafe { fmt_fn(elem_ptr) };
        }
        // SAFETY: delegated to `fmt_repr_elem` with the same pointer preconditions.
        unsafe { self.fmt_repr_elem(elem_ptr) }
    }
}

/// Formats `s` like Python `repr(s)` for collection formatting (`'a'`, etc.).
///
/// # Safety
/// If non-null, `s` must point to a live `SpStringHeader`.
#[no_mangle]
pub unsafe extern "C" fn sp_format_repr_string(s: *const SpStringHeader) -> *mut SpStringHeader {
    // SAFETY: `s` is a valid `SpString` pointer or null.
    let text = unsafe { sp_string_as_str(s) };
    let quote = if text.contains('\'') && !text.contains('"') {
        '"'
    } else {
        '\''
    };
    let mut out = String::with_capacity(text.len() + 2);
    out.push(quote);
    for ch in text.chars() {
        match ch {
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if c == quote => {
                out.push('\\');
                out.push(quote);
            }
            c => out.push(c),
        }
    }
    out.push(quote);
    sp_string_new_from_str(&out)
}

/// Returns a newly allocated `"None"` string for formatting `none` optionals.
#[no_mangle]
pub extern "C" fn sp_string_none() -> *mut SpStringHeader {
    sp_string_new_from_str("None")
}

// ---- Built-in primitive and collection descriptor callbacks -----------------

/// `SpTypeDesc` equality callback for `int` (`i64`).
///
/// # Safety
/// `lhs` and `rhs` must be readable for `size_of::<i64>()` bytes.
#[no_mangle]
pub const unsafe extern "C" fn sp_td_int_eq(lhs: *const u8, rhs: *const u8) -> bool {
    // SAFETY: pointers refer to `i64` values (possibly unaligned).
    let a = unsafe { ptr::read_unaligned(lhs.cast::<i64>()) };
    let b = unsafe { ptr::read_unaligned(rhs.cast::<i64>()) };
    a == b
}

/// `SpTypeDesc` hash callback for `int` (`i64`).
///
/// # Safety
/// `elem` must be readable for `size_of::<i64>()` bytes.
#[no_mangle]
pub unsafe extern "C" fn sp_td_int_hash(elem: *const u8) -> u64 {
    // SAFETY: pointer refers to an `i64` value.
    let val = unsafe { ptr::read_unaligned(elem.cast::<i64>()) };
    siphash_bytes(&val.to_ne_bytes())
}

/// `SpTypeDesc` three-way compare callback for `int` (`i64`).
///
/// # Safety
/// `lhs` and `rhs` must be readable for `size_of::<i64>()` bytes.
#[no_mangle]
pub unsafe extern "C" fn sp_td_int_cmp(lhs: *const u8, rhs: *const u8) -> i64 {
    // SAFETY: pointers refer to `i64` values.
    let a = unsafe { ptr::read_unaligned(lhs.cast::<i64>()) };
    let b = unsafe { ptr::read_unaligned(rhs.cast::<i64>()) };
    match a.cmp(&b) {
        std::cmp::Ordering::Less => -1,
        std::cmp::Ordering::Equal => 0,
        std::cmp::Ordering::Greater => 1,
    }
}

/// `SpTypeDesc` format callback for `int` (`i64`).
///
/// # Safety
/// `elem` must be readable for `size_of::<i64>()` bytes.
#[no_mangle]
pub unsafe extern "C" fn sp_td_int_fmt(elem: *const u8) -> *mut SpStringHeader {
    // SAFETY: pointer refers to an `i64` value.
    let val = unsafe { ptr::read_unaligned(elem.cast::<i64>()) };
    sp_string_from_int(val)
}

/// `SpTypeDesc` equality callback for `float` (`f64`).
///
/// # Safety
/// `lhs` and `rhs` must be readable for `size_of::<f64>()` bytes.
#[no_mangle]
pub unsafe extern "C" fn sp_td_float_eq(lhs: *const u8, rhs: *const u8) -> bool {
    // SAFETY: pointers refer to `f64` values.
    let a = unsafe { ptr::read_unaligned(lhs.cast::<f64>()) };
    let b = unsafe { ptr::read_unaligned(rhs.cast::<f64>()) };
    a == b
}

pub(crate) fn float_hash_or_err(val: f64) -> Result<u64, &'static str> {
    if val.is_nan() {
        return Err("Map key cannot be NaN");
    }
    let bits = if val == 0.0 {
        0.0_f64.to_bits()
    } else {
        val.to_bits()
    };
    Ok(siphash_bytes(&bits.to_ne_bytes()))
}

/// `SpTypeDesc` hash callback for `float` (`f64`), normalizing `-0.0` to `+0.0`.
///
/// # Safety
/// `elem` must be readable for `size_of::<f64>()` bytes.
#[no_mangle]
pub unsafe extern "C" fn sp_td_float_hash(elem: *const u8) -> u64 {
    // SAFETY: pointer refers to an `f64` value.
    let val = unsafe { ptr::read_unaligned(elem.cast::<f64>()) };
    float_hash_or_err(val).unwrap_or_else(|msg| panic_with_str(msg))
}

/// `SpTypeDesc` compare callback for `float` (`f64`) with canonical `NaN`-last order.
///
/// # Safety
/// `lhs` and `rhs` must be readable for `size_of::<f64>()` bytes.
#[no_mangle]
pub unsafe extern "C" fn sp_td_float_cmp(lhs: *const u8, rhs: *const u8) -> i64 {
    // SAFETY: pointers refer to `f64` values.
    let a = unsafe { ptr::read_unaligned(lhs.cast::<f64>()) };
    let b = unsafe { ptr::read_unaligned(rhs.cast::<f64>()) };
    match (a.is_nan(), b.is_nan()) {
        (true, true) => 0,
        (true, false) => 1,
        (false, true) => -1,
        (false, false) => {
            if a < b {
                -1
            } else {
                i64::from(a > b)
            }
        }
    }
}

/// `SpTypeDesc` format callback for `float` (`f64`).
///
/// # Safety
/// `elem` must be readable for `size_of::<f64>()` bytes.
#[no_mangle]
pub unsafe extern "C" fn sp_td_float_fmt(elem: *const u8) -> *mut SpStringHeader {
    // SAFETY: pointer refers to an `f64` value.
    let val = unsafe { ptr::read_unaligned(elem.cast::<f64>()) };
    sp_string_from_float(val)
}

/// `SpTypeDesc` equality callback for `bool` (`u8`).
///
/// # Safety
/// `lhs` and `rhs` must be readable for 1 byte.
#[no_mangle]
pub const unsafe extern "C" fn sp_td_bool_eq(lhs: *const u8, rhs: *const u8) -> bool {
    // SAFETY: pointers refer to `u8` boolean slots.
    unsafe { (*lhs != 0) == (*rhs != 0) }
}

/// `SpTypeDesc` hash callback for `bool` (`u8`).
///
/// # Safety
/// `elem` must be readable for 1 byte.
#[no_mangle]
pub unsafe extern "C" fn sp_td_bool_hash(elem: *const u8) -> u64 {
    // SAFETY: pointer refers to a `u8` boolean slot.
    let byte = u8::from(unsafe { *elem != 0 });
    siphash_bytes(&[byte])
}

/// `SpTypeDesc` compare callback for `bool` (`false < true`).
///
/// # Safety
/// `lhs` and `rhs` must be readable for 1 byte.
#[no_mangle]
pub unsafe extern "C" fn sp_td_bool_cmp(lhs: *const u8, rhs: *const u8) -> i64 {
    // SAFETY: pointers refer to `u8` boolean slots (`false < true`).
    let a = unsafe { *lhs != 0 };
    let b = unsafe { *rhs != 0 };
    i64::from(a) - i64::from(b)
}

/// `SpTypeDesc` format callback for `bool` (`u8`).
///
/// # Safety
/// `elem` must be readable for 1 byte.
#[no_mangle]
pub unsafe extern "C" fn sp_td_bool_fmt(elem: *const u8) -> *mut SpStringHeader {
    // SAFETY: pointer refers to a `u8` boolean slot.
    let val = unsafe { *elem != 0 };
    sp_string_from_bool(val)
}

/// `SpTypeDesc` retain callback for `String` (`*mut SpStringHeader`).
///
/// # Safety
/// `elem` must point to a valid `*mut SpStringHeader` slot.
#[no_mangle]
pub unsafe extern "C" fn sp_td_str_retain(elem: *const u8) {
    // SAFETY: pointer refers to a `*mut SpStringHeader` slot.
    let handle = unsafe { ptr::read_unaligned(elem.cast::<*mut SpStringHeader>()) };
    let _ = unsafe { sp_string_retain(handle) };
}

/// `SpTypeDesc` release callback for `String` (`*mut SpStringHeader`).
///
/// # Safety
/// `elem` must point to a valid `*mut SpStringHeader` slot.
#[no_mangle]
pub unsafe extern "C" fn sp_td_str_release(elem: *mut u8) {
    // SAFETY: pointer refers to a `*mut SpStringHeader` slot.
    let handle = unsafe { ptr::read_unaligned(elem.cast::<*mut SpStringHeader>()) };
    unsafe { sp_string_release(handle) };
}

/// `SpTypeDesc` equality callback for `String` and string-backed enums.
///
/// # Safety
/// `lhs` and `rhs` must point to valid `*const SpStringHeader` slots.
#[no_mangle]
pub unsafe extern "C" fn sp_td_str_eq(lhs: *const u8, rhs: *const u8) -> bool {
    // SAFETY: pointers refer to `*const SpStringHeader` slots.
    let a = unsafe { ptr::read_unaligned(lhs.cast::<*const SpStringHeader>()) };
    let b = unsafe { ptr::read_unaligned(rhs.cast::<*const SpStringHeader>()) };
    unsafe { sp_string_eq(a, b) }
}

/// `SpTypeDesc` hash callback for `String` and string-backed enums.
///
/// # Safety
/// `elem` must point to a valid `*const SpStringHeader` slot.
#[no_mangle]
pub unsafe extern "C" fn sp_td_str_hash(elem: *const u8) -> u64 {
    // SAFETY: pointer refers to a `*const SpStringHeader` slot.
    let handle = unsafe { ptr::read_unaligned(elem.cast::<*const SpStringHeader>()) };
    let text = unsafe { sp_string_as_str(handle) };
    siphash_bytes(text.as_bytes())
}

/// `SpTypeDesc` compare callback for `String` and string-backed enums.
///
/// # Safety
/// `lhs` and `rhs` must point to valid `*const SpStringHeader` slots.
#[no_mangle]
pub unsafe extern "C" fn sp_td_str_cmp(lhs: *const u8, rhs: *const u8) -> i64 {
    // SAFETY: pointers refer to `*const SpStringHeader` slots.
    let a = unsafe { ptr::read_unaligned(lhs.cast::<*const SpStringHeader>()) };
    let b = unsafe { ptr::read_unaligned(rhs.cast::<*const SpStringHeader>()) };
    unsafe { sp_string_cmp(a, b) }
}

/// `SpTypeDesc` repr-format callback for `String` (single-quoted).
///
/// # Safety
/// `elem` must point to a valid `*const SpStringHeader` slot.
#[no_mangle]
pub unsafe extern "C" fn sp_td_str_fmt_repr(elem: *const u8) -> *mut SpStringHeader {
    // SAFETY: pointer refers to a `*const SpStringHeader` slot.
    let handle = unsafe { ptr::read_unaligned(elem.cast::<*const SpStringHeader>()) };
    unsafe { sp_format_repr_string(handle) }
}

/// `SpTypeDesc` plain-format callback for `String` (unquoted retained handle).
///
/// # Safety
/// `elem` must point to a valid `*mut SpStringHeader` slot.
#[no_mangle]
pub unsafe extern "C" fn sp_td_str_fmt_str(elem: *const u8) -> *mut SpStringHeader {
    // SAFETY: pointer refers to a `*mut SpStringHeader` slot.
    let handle = unsafe { ptr::read_unaligned(elem.cast::<*mut SpStringHeader>()) };
    unsafe { sp_string_retain(handle) }
}

/// `SpTypeDesc` retain callback for `SpArray` (`*mut SpArrayHeader`).
///
/// # Safety
/// `elem` must point to a valid `*mut SpArrayHeader` slot.
#[no_mangle]
pub unsafe extern "C" fn sp_td_array_retain(elem: *const u8) {
    // SAFETY: pointer refers to a `*mut SpArrayHeader` slot.
    let handle = unsafe { ptr::read_unaligned(elem.cast::<*mut SpArrayHeader>()) };
    let _ = unsafe { sp_array_retain(handle) };
}

/// `SpTypeDesc` release callback for `SpArray` (`*mut SpArrayHeader`).
///
/// # Safety
/// `elem` must point to a valid `*mut SpArrayHeader` slot.
#[no_mangle]
pub unsafe extern "C" fn sp_td_array_release(elem: *mut u8) {
    // SAFETY: pointer refers to a `*mut SpArrayHeader` slot.
    let handle = unsafe { ptr::read_unaligned(elem.cast::<*mut SpArrayHeader>()) };
    unsafe { sp_array_release(handle) };
}

/// `SpTypeDesc` equality callback for `SpArray`.
///
/// # Safety
/// `lhs` and `rhs` must point to valid `*const SpArrayHeader` slots.
#[no_mangle]
pub unsafe extern "C" fn sp_td_array_eq(lhs: *const u8, rhs: *const u8) -> bool {
    // SAFETY: pointers refer to `*const SpArrayHeader` slots.
    let a = unsafe { ptr::read_unaligned(lhs.cast::<*const SpArrayHeader>()) };
    let b = unsafe { ptr::read_unaligned(rhs.cast::<*const SpArrayHeader>()) };
    unsafe { sp_array_eq(a, b) }
}

/// `SpTypeDesc` format callback for `SpArray`.
///
/// # Safety
/// `elem` must point to a valid `*const SpArrayHeader` slot.
#[no_mangle]
pub unsafe extern "C" fn sp_td_array_fmt(elem: *const u8) -> *mut SpStringHeader {
    // SAFETY: pointer refers to a `*const SpArrayHeader` slot.
    let handle = unsafe { ptr::read_unaligned(elem.cast::<*const SpArrayHeader>()) };
    unsafe { sp_array_format(handle) }
}

/// `SpTypeDesc` retain callback for `SpMap` (`*mut SpMapHeader`).
///
/// # Safety
/// `elem` must point to a valid `*mut SpMapHeader` slot.
#[no_mangle]
pub unsafe extern "C" fn sp_td_map_retain(elem: *const u8) {
    // SAFETY: pointer refers to a `*mut SpMapHeader` slot.
    let handle = unsafe { ptr::read_unaligned(elem.cast::<*mut SpMapHeader>()) };
    let _ = unsafe { sp_map_retain(handle) };
}

/// `SpTypeDesc` release callback for `SpMap` (`*mut SpMapHeader`).
///
/// # Safety
/// `elem` must point to a valid `*mut SpMapHeader` slot.
#[no_mangle]
pub unsafe extern "C" fn sp_td_map_release(elem: *mut u8) {
    // SAFETY: pointer refers to a `*mut SpMapHeader` slot.
    let handle = unsafe { ptr::read_unaligned(elem.cast::<*mut SpMapHeader>()) };
    unsafe { sp_map_release(handle) };
}

/// `SpTypeDesc` equality callback for `SpMap`.
///
/// # Safety
/// `lhs` and `rhs` must point to valid `*const SpMapHeader` slots.
#[no_mangle]
pub unsafe extern "C" fn sp_td_map_eq(lhs: *const u8, rhs: *const u8) -> bool {
    // SAFETY: pointers refer to `*const SpMapHeader` slots.
    let a = unsafe { ptr::read_unaligned(lhs.cast::<*const SpMapHeader>()) };
    let b = unsafe { ptr::read_unaligned(rhs.cast::<*const SpMapHeader>()) };
    unsafe { sp_map_eq(a, b) }
}

/// `SpTypeDesc` format callback for `SpMap`.
///
/// # Safety
/// `elem` must point to a valid `*const SpMapHeader` slot.
#[no_mangle]
pub unsafe extern "C" fn sp_td_map_fmt(elem: *const u8) -> *mut SpStringHeader {
    // SAFETY: pointer refers to a `*const SpMapHeader` slot.
    let handle = unsafe { ptr::read_unaligned(elem.cast::<*const SpMapHeader>()) };
    unsafe { sp_map_format(handle) }
}

#[cfg(test)]
#[path = "type_desc_test.rs"]
mod tests;
