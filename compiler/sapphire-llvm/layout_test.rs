use sapphire_mir::{FieldDef, MirProgram, MirType, MirTypeDef, TypeDefKind, MIR_SCHEMA_VERSION};

use super::*;

fn build_layout_program() -> MirProgram {
    // 0: int, 1: bool, 2: float, 3: void, 4: borrow int,
    // 5: Struct Mixed { flag: bool, value: int }, 6: Optional<int>, 7: Empty {}
    MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![
            MirType::Int,
            MirType::Bool,
            MirType::Float,
            MirType::Void,
            MirType::Borrow {
                inner: 0,
                mutable: false,
            },
            MirType::Struct { def_id: 0 },
            MirType::Optional { inner: 0 },
            MirType::Struct { def_id: 1 },
        ],
        type_defs: vec![
            MirTypeDef {
                id: 0,
                name: "Mixed".to_string(),
                kind: TypeDefKind::Struct {
                    fields: vec![
                        FieldDef {
                            name: "flag".to_string(),
                            type_id: 1,
                            mutable: true,
                        },
                        FieldDef {
                            name: "value".to_string(),
                            type_id: 0,
                            mutable: true,
                        },
                    ],
                    destructor: None,
                    copy_hook: None,
                    has_diamond_destructor: false,
                    parent_destructors: vec![],
                    traits: vec![],
                },
            },
            MirTypeDef {
                id: 1,
                name: "Empty".to_string(),
                kind: TypeDefKind::Struct {
                    fields: vec![],
                    destructor: None,
                    copy_hook: None,
                    has_diamond_destructor: false,
                    parent_destructors: vec![],
                    traits: vec![],
                },
            },
        ],
        ..Default::default()
    }
}

#[test]
fn computes_aligned_layouts_for_primitives_structs_and_optionals() {
    let program = build_layout_program();

    assert_eq!(
        compute_type_layout(&program, 0).expect("int"),
        TypeLayout { size: 8, align: 8 }
    );
    assert_eq!(
        compute_type_layout(&program, 1).expect("bool"),
        TypeLayout { size: 1, align: 1 }
    );
    assert_eq!(
        compute_type_layout(&program, 3).expect("void"),
        TypeLayout { size: 0, align: 1 }
    );
    assert_eq!(
        compute_type_layout(&program, 4).expect("borrow"),
        TypeLayout { size: 8, align: 8 }
    );
    // bool (1) + 7 padding + int (8) = 16, align 8
    assert_eq!(
        compute_type_layout(&program, 5).expect("struct"),
        TypeLayout { size: 16, align: 8 }
    );
    // tag (1) + 7 padding + int (8) = 16, align 8
    assert_eq!(
        compute_type_layout(&program, 6).expect("optional"),
        TypeLayout { size: 16, align: 8 }
    );
    assert_eq!(
        compute_type_layout(&program, 7).expect("empty struct"),
        TypeLayout { size: 0, align: 1 }
    );

    let mut defs_ir = String::new();
    emit_struct_type_defs(&program, TargetDataLayout::lp64(), &mut defs_ir)
        .expect("emit struct defs");
    assert!(defs_ir.contains("%sp.s_0_Mixed = type { i8, i64 }"));
    assert!(defs_ir.contains("%sp.s_1_Empty = type {}"));
}

#[test]
fn rejects_non_struct_and_missing_typedef_ids() {
    let program = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![MirType::Struct { def_id: 99 }],
        ..Default::default()
    };
    let error = compute_type_layout(&program, 0).unwrap_err();
    assert!(matches!(error, LlvmCodegenError::InvalidMirRef(_)));
}

#[test]
fn rejects_cyclic_struct_and_fixed_array_size_overflow() {
    let cyclic = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![MirType::Struct { def_id: 0 }],
        type_defs: vec![MirTypeDef {
            id: 0,
            name: "Loop".to_string(),
            kind: TypeDefKind::Struct {
                fields: vec![FieldDef {
                    name: "self_ref".to_string(),
                    type_id: 0,
                    mutable: true,
                }],
                destructor: None,
                copy_hook: None,
                has_diamond_destructor: false,
                parent_destructors: vec![],
                traits: vec![],
            },
        }],
        ..Default::default()
    };
    assert!(matches!(
        compute_type_layout(&cyclic, 0),
        Err(LlvmCodegenError::InvalidMirRef(_))
    ));

    let overflow = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![
            MirType::Int,
            MirType::FixedArray {
                elem: 0,
                length: i64::MAX,
            },
        ],
        ..Default::default()
    };
    assert!(matches!(
        compute_type_layout(&overflow, 1),
        Err(LlvmCodegenError::InvalidMirRef(_))
    ));
}

#[test]
fn target_data_layout_distinguishes_lp64_and_wasm32_pointers() {
    use sapphire_mir::EnumVariantDef;

    let program = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![
            MirType::Int,
            MirType::String,
            MirType::Function {
                params: vec![0],
                return_type: 0,
            },
            MirType::Optional { inner: 1 },
            MirType::Enum { def_id: 0 },
            MirType::Enum { def_id: 1 },
        ],
        type_defs: vec![
            MirTypeDef {
                id: 0,
                name: "IntKind".to_string(),
                kind: TypeDefKind::Enum {
                    is_string_backed: false,
                    variants: vec![EnumVariantDef {
                        name: "A".to_string(),
                        value: sapphire_mir::ConstValue::Int { value: 1 },
                    }],
                },
            },
            MirTypeDef {
                id: 1,
                name: "StrKind".to_string(),
                kind: TypeDefKind::Enum {
                    is_string_backed: true,
                    variants: vec![EnumVariantDef {
                        name: "A".to_string(),
                        value: sapphire_mir::ConstValue::String {
                            value: "a".to_string(),
                        },
                    }],
                },
            },
        ],
        ..Default::default()
    };

    let lp64 = TargetDataLayout::from_triple(Some("aarch64-unknown-linux-gnu"));
    assert_eq!(lp64, TargetDataLayout::lp64());
    assert_eq!(
        compute_type_layout_with_target(&program, 2, lp64).expect("fn lp64"),
        TypeLayout { size: 16, align: 8 }
    );
    assert_eq!(
        compute_type_layout_with_target(&program, 3, lp64).expect("opt str lp64"),
        TypeLayout { size: 16, align: 8 }
    );

    let wasm32 = TargetDataLayout::from_triple(Some("wasm32-unknown-unknown"));
    assert_eq!(
        compute_type_layout_with_target(&program, 1, wasm32).expect("str wasm32"),
        TypeLayout { size: 4, align: 4 }
    );
    assert_eq!(
        compute_type_layout_with_target(&program, 2, wasm32).expect("fn wasm32"),
        TypeLayout { size: 8, align: 4 }
    );
    assert_eq!(
        compute_type_layout_with_target(&program, 3, wasm32).expect("opt str wasm32"),
        TypeLayout { size: 8, align: 4 }
    );
    assert_eq!(
        compute_type_layout_with_target(&program, 4, wasm32).expect("int enum wasm32"),
        TypeLayout { size: 8, align: 8 }
    );
    assert_eq!(
        compute_type_layout_with_target(&program, 5, wasm32).expect("str enum wasm32"),
        TypeLayout { size: 4, align: 4 }
    );
}
