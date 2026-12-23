use super::format_panic_message;

#[test]
fn formats_canonical_sapphire_panic_prefix() {
    assert_eq!(
        format_panic_message("index out of bounds"),
        "Sapphire panic: index out of bounds\n"
    );
    assert_eq!(format_panic_message(""), "Sapphire panic: \n");
}
