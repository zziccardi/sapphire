//! Native C-ABI static runtime library (`libsapphire_runtime.a`).
//!
//! All `unsafe` memory management, FFI, reference counting, and OS/stdlib
//! runtime operations are isolated to this crate so every compiler crate
//! retains `#![forbid(unsafe_code)]`.

pub mod arena;
pub mod array;
pub mod array_ops;
pub mod closure;
pub mod map;
pub mod map_ops;
pub mod panic;
pub mod proto;
pub mod refs;
pub mod std_fs;
pub mod std_math;
pub mod std_os;
pub mod std_testing;
pub mod std_time;
pub mod std_utf8;
pub mod string;
pub mod type_desc;

/// Current native runtime ABI version.
pub const SAPPHIRE_RUNTIME_ABI_VERSION: u32 = 1;

/// C-ABI entry point returning `SAPPHIRE_RUNTIME_ABI_VERSION`.
#[no_mangle]
pub const extern "C" fn sp_runtime_abi_version() -> u32 {
    SAPPHIRE_RUNTIME_ABI_VERSION
}

#[cfg(test)]
#[path = "lib_test.rs"]
mod tests;

#[cfg(test)]
#[path = "std_test.rs"]
mod std_tests;
