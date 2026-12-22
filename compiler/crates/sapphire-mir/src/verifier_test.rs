use super::*;
use crate::ir::{BasicBlock, LocalDecl, MirGlobal, MirSpan, SwitchTarget};
use crate::types::{FieldDef, TraitImplEntry};

#[test]
fn rejects_invalid_semver_and_major_mismatch() {
    let bad_fmt = MirProgram {
        schema_version: "v1".to_string(),
        ..Default::default()
    };
    let errs = verify_mir(&bad_fmt, VerifyOptions::default());
    assert!(errs.iter().any(|e| e.contains("invalid SemVer")));

    let bad_major = MirProgram {
        schema_version: "2.0.0".to_string(),
        ..Default::default()
    };
    let errs = verify_mir(&bad_major, VerifyOptions::default());
    assert!(errs
        .iter()
        .any(|e| e.contains("incompatible schema_version")));

    let minor_bump = MirProgram {
        schema_version: "0.2.0".to_string(),
        ..Default::default()
    };
    assert_eq!(
        verify_mir(&minor_bump, VerifyOptions::default()),
        Vec::<String>::new()
    );
}

#[test]
fn rejects_multi_return_in_forbidden_positions() {
    let prog = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![
            MirType::Int,
            MirType::MultiReturn { types: vec![0, 0] },
            MirType::Array { elem: 1 },
            MirType::Ref { inner: 1 },
        ],
        type_defs: vec![MirTypeDef {
            id: 0,
            name: "Bad".to_string(),
            kind: TypeDefKind::Struct {
                fields: vec![FieldDef {
                    name: "p".to_string(),
                    type_id: 1,
                    mutable: true,
                }],
                destructor: None,
                copy_hook: None,
                has_diamond_destructor: false,
                parent_destructors: vec![],
                traits: vec![],
            },
        }],
        globals: vec![MirGlobal {
            id: 0,
            name: "G".to_string(),
            type_id: 1,
            mutable: false,
            initializer: None,
            span: MirSpan::default(),
        }],
        init_globals: None,
        functions: vec![],
        entry_point: None,
    };
    let errs = verify_mir(&prog, VerifyOptions::default());
    assert!(errs.iter().any(|e| e.contains("array element")));
    assert!(errs.iter().any(|e| e.contains("Ref/SharedRef")));
    assert!(errs.iter().any(|e| e.contains("struct field")));
    assert!(errs.iter().any(|e| e.contains("global type")));
}

#[test]
fn rejects_arena_safe_and_proto_boxing_violations() {
    let prog = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![
            MirType::Proto { def_id: 0 },
            MirType::TraitUnion { def_id: 1 },
            MirType::Ref { inner: 0 },
            MirType::SharedRef { inner: 1 },
        ],
        type_defs: vec![
            MirTypeDef {
                id: 0,
                name: "Mob".to_string(),
                kind: TypeDefKind::Proto {
                    fields: vec![],
                    parent: None,
                    destructor: None,
                    traits: vec![TraitImplEntry {
                        trait_def: 2,
                        methods: vec![],
                    }],
                },
            },
            MirTypeDef {
                id: 1,
                name: "ArenaTrait".to_string(),
                kind: TypeDefKind::Trait {
                    is_arena_safe: true,
                    methods: vec![],
                    implementors: vec![0],
                },
            },
            MirTypeDef {
                id: 2,
                name: "HeapTrait".to_string(),
                kind: TypeDefKind::Trait {
                    is_arena_safe: false,
                    methods: vec![],
                    implementors: vec![0],
                },
            },
        ],
        globals: vec![],
        init_globals: None,
        functions: vec![],
        entry_point: None,
    };
    let errs = verify_mir(&prog, VerifyOptions::default());
    assert!(errs.iter().any(|e| e.contains("Proto cannot be boxed")));
    assert!(errs
        .iter()
        .any(|e| e.contains("arena_safe trait 'ArenaTrait'")));
    assert!(errs
        .iter()
        .any(|e| e.contains("non-arena_safe trait 'HeapTrait'")));
    assert!(errs
        .iter()
        .any(|e| e.contains("lists proto implementor 'Mob'")));
}

#[test]
fn enforces_definite_assignment_of_return_local_zero() {
    let prog = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![MirType::Int, MirType::Bool],
        type_defs: vec![],
        globals: vec![],
        init_globals: None,
        functions: vec![MirFunction {
            id: 0,
            name: "uninit_ret".to_string(),
            kind: FuncKind::Normal,
            params: vec![1],
            return_type: 0,
            locals: vec![
                LocalDecl {
                    id: 0,
                    name: None,
                    type_id: 0,
                    mutable: true,
                    is_borrowed_local: false,
                    needs_drop: false,
                    span: MirSpan::default(),
                },
                LocalDecl {
                    id: 1,
                    name: Some("flag".to_string()),
                    type_id: 1,
                    mutable: false,
                    is_borrowed_local: false,
                    needs_drop: false,
                    span: MirSpan::default(),
                },
            ],
            blocks: vec![
                BasicBlock {
                    id: 0,
                    statements: vec![],
                    terminator: Terminator::Switch {
                        value: Operand::Copy {
                            lvalue: Lvalue {
                                local: 1,
                                projections: vec![],
                            },
                        },
                        targets: vec![SwitchTarget {
                            value: 1,
                            target: 1,
                        }],
                        otherwise: 2,
                    },
                },
                BasicBlock {
                    id: 1,
                    statements: vec![Statement::Assign {
                        lvalue: Lvalue {
                            local: 0,
                            projections: vec![],
                        },
                        rvalue: Rvalue::Use {
                            operand: Operand::Const {
                                value: ConstValue::Int { value: 1 },
                                type_id: 0,
                            },
                        },
                        span: MirSpan::default(),
                    }],
                    terminator: Terminator::Goto { target: 2 },
                },
                BasicBlock {
                    id: 2,
                    statements: vec![],
                    terminator: Terminator::Return,
                },
            ],
            span: MirSpan::default(),
        }],
        entry_point: None,
    };
    let err = assert_valid_mir(&prog, VerifyOptions::default()).unwrap_err();
    assert!(err
        .errors
        .iter()
        .any(|e| e.contains("without definite assignment")));
}
