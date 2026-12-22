use sapphire_mir::{
    ConstValue, EnumVariantDef, MirGlobal, MirProgram, MirSpan, MirType, MirTypeDef, TypeDefKind,
    MIR_SCHEMA_VERSION,
};

use super::*;

#[test]
fn string_pool_deduplicates_and_escapes() {
    let mut pool = StringPool::new();
    let a = pool.intern("hi\n\"x\"");
    let b = pool.intern("hi\n\"x\"");
    assert_eq!(a, b);
    let mut out = String::new();
    pool.emit_definitions(&mut out);
    assert!(out.contains("c\"hi\\0A\\22x\\22\\00\""));
}

#[test]
fn emits_globals_and_runtime_panic_helper() {
    let prog = MirProgram {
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
        .emit_module(&prog, "globals_demo")
        .expect("emit module");
    assert!(ir.contains("@sp_g_0_LIMIT = internal constant i64 100"));
    assert!(ir.contains("@sp_g_1_RATIO = internal constant double 0x3FF8000000000000"));
    assert!(ir.contains("@sp_g_2_ACTIVE = internal global i8 1"));
    assert!(ir.contains("@sp_g_3_DIR = internal constant i64 2"));
    assert!(ir.contains("define internal void @sp_panic(ptr %msg) noreturn"));
}
