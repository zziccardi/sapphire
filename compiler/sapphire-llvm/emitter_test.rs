use sapphire_mir::{
    ConstValue, EnumVariantDef, MirGlobal, MirProgram, MirSpan, MirType, MirTypeDef, TypeDefKind,
    MIR_SCHEMA_VERSION,
};

use super::*;

#[test]
fn string_pool_deduplicates_and_escapes() {
    let mut pool = StringPool::new();
    let first = pool.intern("hi\n\"x\"");
    let second = pool.intern("hi\n\"x\"");
    assert_eq!(first, second);
    let mut out = String::new();
    pool.emit_definitions(&mut out);
    assert!(out.contains("c\"hi\\0A\\22x\\22\\00\""));
}

#[test]
fn sanitizes_header_metadata_against_ir_injection() {
    let program = MirProgram {
        schema_version: "0.1.0\ndefine void @pwned() { ret void }".to_string(),
        ..Default::default()
    };
    let emitter = TextLlvmEmitter {
        target_triple: Some("x86_64\"\ndefine void @evil() {}".to_string()),
        emit_test_harness: false,
    };
    let ir = emitter
        .emit_module(&program, "bad\nname\"with\\slash")
        .expect("emit module");
    assert!(ir.starts_with("; ModuleID = \"bad name_with_slash\"\n"));
    assert!(ir.contains("; sapphire_mir_version = \"0.1.0 define void @pwned() { ret void }\"\n"));
    assert!(ir.contains("target triple = \"x86_64_ define void @evil() {}\"\n"));
    assert!(!ir.contains("\ndefine void @pwned"));
    assert!(!ir.contains("\ndefine void @evil"));
}

#[test]
fn emits_globals_and_runtime_panic_helper() {
    let program = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![
            MirType::Int,
            MirType::Float,
            MirType::Bool,
            MirType::Enum { def_id: 0 },
        ],
        type_defs: vec![MirTypeDef {
            id: 0,
            name: "Dir".to_string(),
            kind: TypeDefKind::Enum {
                is_string_backed: false,
                variants: vec![EnumVariantDef {
                    name: "South".to_string(),
                    value: ConstValue::Int { value: 2 },
                }],
            },
        }],
        globals: vec![
            MirGlobal {
                id: 0,
                name: "LIMIT".to_string(),
                type_id: 0,
                mutable: false,
                initializer: Some(ConstValue::Int { value: 100 }),
                span: MirSpan::default(),
            },
            MirGlobal {
                id: 1,
                name: "RATIO".to_string(),
                type_id: 1,
                mutable: false,
                initializer: Some(ConstValue::Float { value: 1.5 }),
                span: MirSpan::default(),
            },
            MirGlobal {
                id: 2,
                name: "ACTIVE".to_string(),
                type_id: 2,
                mutable: true,
                initializer: Some(ConstValue::Bool { value: true }),
                span: MirSpan::default(),
            },
            MirGlobal {
                id: 3,
                name: "DIR".to_string(),
                type_id: 3,
                mutable: false,
                initializer: Some(ConstValue::EnumVariant {
                    def_id: 0,
                    variant: "South".to_string(),
                }),
                span: MirSpan::default(),
            },
        ],
        init_globals: None,
        functions: vec![],
        entry_point: None,
    };

    let ir = TextLlvmEmitter::default()
        .emit_module(&program, "globals_demo")
        .expect("emit module");
    assert!(ir.contains("@sp_g_0_LIMIT = internal constant i64 100"));
    assert!(ir.contains("@sp_g_1_RATIO = internal constant double 0x3FF8000000000000"));
    assert!(ir.contains("@sp_g_2_ACTIVE = internal global i8 1"));
    assert!(ir.contains("@sp_g_3_DIR = internal constant i64 2"));
    assert!(ir.contains("define internal void @sp_panic(ptr %msg) noreturn"));
}

#[test]
fn rejects_invalid_type_id_string_enum_unknown_variant_and_unsupported_global_init() {
    let empty_program = MirProgram::default();
    let bad_type = llvm_ssa_type(&empty_program, 99).unwrap_err();
    assert!(matches!(bad_type, LlvmCodegenError::InvalidMirRef(_)));

    let enum_program = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![MirType::Int],
        type_defs: vec![
            MirTypeDef {
                id: 0,
                name: "Color".to_string(),
                kind: TypeDefKind::Enum {
                    is_string_backed: true,
                    variants: vec![EnumVariantDef {
                        name: "Red".to_string(),
                        value: ConstValue::String {
                            value: "red".to_string(),
                        },
                    }],
                },
            },
            MirTypeDef {
                id: 1,
                name: "Dir".to_string(),
                kind: TypeDefKind::Enum {
                    is_string_backed: false,
                    variants: vec![EnumVariantDef {
                        name: "North".to_string(),
                        value: ConstValue::Int { value: 0 },
                    }],
                },
            },
        ],
        globals: vec![MirGlobal {
            id: 0,
            name: "BAD".to_string(),
            type_id: 0,
            mutable: false,
            initializer: Some(ConstValue::FuncItem { func_id: 0 }),
            span: MirSpan::default(),
        }],
        init_globals: None,
        functions: vec![],
        entry_point: None,
    };

    let str_enum_err = resolve_enum_int_value(&enum_program, 0, "Red").unwrap_err();
    assert!(matches!(
        str_enum_err,
        LlvmCodegenError::UnsupportedConstruct(_)
    ));

    let missing_variant_err = resolve_enum_int_value(&enum_program, 1, "West").unwrap_err();
    assert!(matches!(
        missing_variant_err,
        LlvmCodegenError::InvalidMirRef(_)
    ));

    let global_init_err = TextLlvmEmitter::default()
        .emit_module(&enum_program, "bad_global")
        .unwrap_err();
    assert!(matches!(
        global_init_err,
        LlvmCodegenError::UnsupportedConstruct(_)
    ));
}

#[test]
fn void_fixed_array_maps_to_zero_byte_array() {
    let program = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![MirType::Void, MirType::FixedArray { elem: 0, length: 0 }],
        type_defs: vec![],
        globals: vec![],
        init_globals: None,
        functions: vec![],
        entry_point: None,
    };
    let ssa_type = llvm_ssa_type(&program, 1).expect("void fixed array type");
    assert_eq!(ssa_type, "[0 x i8]");
}

fn build_wasm32_layout_program() -> MirProgram {
    use sapphire_mir::{
        BasicBlock, Callee, FieldDef, FuncKind, LocalDecl, Lvalue, MirFunction, Terminator,
    };

    MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![
            MirType::Void,
            MirType::String,
            MirType::Struct { def_id: 0 },
            MirType::Borrow {
                inner: 2,
                mutable: false,
            },
            MirType::Array { elem: 1 },
        ],
        type_defs: vec![MirTypeDef {
            id: 0,
            name: "Pair".to_string(),
            kind: TypeDefKind::Struct {
                fields: vec![FieldDef {
                    name: "label".to_string(),
                    type_id: 1,
                    mutable: false,
                }],
                destructor: None,
                copy_hook: None,
                has_diamond_destructor: false,
                parent_destructors: vec![],
                traits: vec![],
            },
        }],
        globals: vec![],
        init_globals: None,
        functions: vec![MirFunction {
            id: 0,
            name: "inspect".to_string(),
            kind: FuncKind::Normal,
            params: vec![1],
            return_type: 0,
            locals: vec![
                LocalDecl::temp(0, 0),
                LocalDecl::named(1, "pair", 3, false),
                LocalDecl::temp(2, 4),
            ],
            blocks: vec![
                BasicBlock {
                    id: 0,
                    statements: vec![],
                    terminator: Terminator::Call {
                        callee: Callee::Intrinsic {
                            name: "Array.init".to_string(),
                        },
                        args: vec![],
                        dest: Lvalue::local(2),
                        next_block: 1,
                        span: MirSpan::default(),
                    },
                },
                BasicBlock {
                    id: 1,
                    statements: vec![],
                    terminator: Terminator::Return,
                },
            ],
            span: MirSpan::default(),
        }],
        entry_point: None,
    }
}

#[test]
fn emits_wasm32_target_layout_for_structs_params_and_type_descs() {
    let program = build_wasm32_layout_program();
    let emitter = TextLlvmEmitter {
        target_triple: Some("wasm32-unknown-unknown".to_string()),
        emit_test_harness: false,
    };
    let ir = emitter
        .emit_module(&program, "wasm32_layout")
        .expect("emit wasm32 IR");
    assert!(
        ir.contains("%sp.s_0_Pair = type { ptr } ; size=4 align=4"),
        "expected 4-byte wasm32 struct layout:\n{ir}"
    );
    assert!(
        ir.contains("dereferenceable(4)"),
        "expected dereferenceable(4) on wasm32 borrow param:\n{ir}"
    );
    assert!(
        ir.contains("@sp.td.1 = private unnamed_addr constant { i64, i64, ptr, ptr, ptr, ptr, ptr, ptr, ptr } { i64 4, i64 4,"),
        "expected 4-byte wasm32 String SpTypeDesc:\n{ir}"
    );
}
