//! Native C-ABI static runtime library (`libsapphire_runtime.a`).
//!
//! Phase 0 scaffold exposing the runtime ABI version probe. String, `CoW`
//! collection, `Arena`, `proto`, smart-reference, panic, and `std.*`
//! implementations land in Phases 4 and 5.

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
