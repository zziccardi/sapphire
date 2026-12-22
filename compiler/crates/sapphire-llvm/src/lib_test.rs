use super::*;

#[test]
fn emits_module_header_with_optional_triple() {
    let emitter = TextLlvmEmitter {
        target_triple: Some("x86_64-unknown-linux-gnu".to_string()),
    };
    let ir = emitter
        .emit_module(&MirProgram::default(), "demo")
        .expect("emit module");
    assert!(ir.contains("; ModuleID = \"demo\""));
    assert!(ir.contains("target triple = \"x86_64-unknown-linux-gnu\""));
}
