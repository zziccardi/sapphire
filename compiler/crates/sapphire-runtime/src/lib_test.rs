use super::*;

#[test]
fn abi_version_is_nonzero() {
    assert_eq!(sp_runtime_abi_version(), SAPPHIRE_RUNTIME_ABI_VERSION);
    assert!(sp_runtime_abi_version() >= 1);
}
