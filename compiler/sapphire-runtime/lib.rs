//! Native C-ABI static runtime library (`libsapphire_runtime.a`).
//!
//! All `unsafe` memory management, FFI, reference counting, and OS/stdlib
//! runtime operations are isolated to this crate so every compiler crate
//! retains `#![forbid(unsafe_code)]`.

pub mod panic;
pub mod string;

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
