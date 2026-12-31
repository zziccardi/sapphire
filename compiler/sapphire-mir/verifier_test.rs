use super::*;
use crate::ir::{
    BasicBlock, Callee, FuncKind, LocalDecl, Lvalue, MirFunction, MirGlobal, MirProgram, MirSpan,
    Operand, Projection, Rvalue, Statement, SwitchTarget, Terminator, MIR_SCHEMA_VERSION,
};
use crate::types::{
    ConstValue, FieldDef, MirType, MirTypeDef, ReceiverKind, TraitImplEntry, TraitMethodSig,
    TypeDefKind,
};

#[test]
fn rejects_invalid_semver_and_major_mismatch() {
    let bad_format = MirProgram {
        schema_version: "v1".to_string(),
        ..Default::default()
    };
    let errors = verify_mir(&bad_format, VerifyOptions::default());
    assert!(errors.iter().any(|error| error.contains("invalid SemVer")));

    let bad_major = MirProgram {
        schema_version: "2.0.0".to_string(),
        ..Default::default()
    };
    let errors = verify_mir(&bad_major, VerifyOptions::default());
    assert!(errors
        .iter()
        .any(|error| error.contains("incompatible schema_version")));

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
    let program = MirProgram {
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
                    name: "pair".to_string(),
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
    let errors = verify_mir(&program, VerifyOptions::default());
    assert!(errors.iter().any(|error| error.contains("array element")));
    assert!(errors.iter().any(|error| error.contains("Ref/SharedRef")));
    assert!(errors.iter().any(|error| error.contains("struct field")));
    assert!(errors.iter().any(|error| error.contains("global type")));
}

#[test]
fn rejects_arena_safe_and_proto_boxing_violations() {
    let program = MirProgram {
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
    let errors = verify_mir(&program, VerifyOptions::default());
    assert!(errors
        .iter()
        .any(|error| error.contains("Proto cannot be boxed")));
    assert!(errors
        .iter()
        .any(|error| error.contains("arena_safe trait 'ArenaTrait'")));
    assert!(errors
        .iter()
        .any(|error| error.contains("non-arena_safe trait 'HeapTrait'")));
    assert!(errors
        .iter()
        .any(|error| error.contains("lists proto implementor 'Mob'")));
}

#[test]
fn enforces_definite_assignment_of_return_local_zero() {
    let program = MirProgram {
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
            locals: vec![LocalDecl::temp(0, 0), LocalDecl::named(1, "flag", 1, false)],
            blocks: vec![
                BasicBlock {
                    id: 0,
                    statements: vec![],
                    terminator: Terminator::Switch {
                        value: Operand::Copy {
                            lvalue: Lvalue::local(1),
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
                        lvalue: Lvalue::local(0),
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
    let error = assert_valid_mir(&program, VerifyOptions::default()).unwrap_err();
    assert!(error
        .errors
        .iter()
        .any(|message| message.contains("without definite assignment")));
    assert!(error.to_string().contains("MIR verification failed:"));
}

#[test]
fn assigning_global_zero_does_not_satisfy_return_local_zero() {
    let program = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![MirType::Int],
        type_defs: vec![],
        globals: vec![MirGlobal {
            id: 0,
            name: "COUNTER".to_string(),
            type_id: 0,
            mutable: true,
            initializer: Some(ConstValue::Int { value: 0 }),
            span: MirSpan::default(),
        }],
        init_globals: None,
        functions: vec![MirFunction {
            id: 0,
            name: "writes_global_only".to_string(),
            kind: FuncKind::Normal,
            params: vec![],
            return_type: 0,
            locals: vec![LocalDecl::temp(0, 0)],
            blocks: vec![BasicBlock {
                id: 0,
                statements: vec![Statement::Assign {
                    lvalue: Lvalue::global(0),
                    rvalue: Rvalue::Use {
                        operand: Operand::Const {
                            value: ConstValue::Int { value: 7 },
                            type_id: 0,
                        },
                    },
                    span: MirSpan::default(),
                }],
                terminator: Terminator::Return,
            }],
            span: MirSpan::default(),
        }],
        entry_point: None,
    };
    let errors = verify_mir(&program, VerifyOptions::default());
    assert!(errors
        .iter()
        .any(|error| error.contains("without definite assignment")));
}

#[test]
fn rejects_post_pass_trait_union_and_trait_method() {
    let program = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![MirType::Void, MirType::TraitUnion { def_id: 0 }],
        type_defs: vec![MirTypeDef {
            id: 0,
            name: "Greeter".to_string(),
            kind: TypeDefKind::Trait {
                is_arena_safe: false,
                methods: vec![TraitMethodSig {
                    name: "hi".to_string(),
                    receiver_kind: ReceiverKind::Immutable,
                    params: vec![],
                    return_type: 0,
                }],
                implementors: vec![],
            },
        }],
        globals: vec![],
        init_globals: None,
        functions: vec![MirFunction {
            id: 0,
            name: "call_trait".to_string(),
            kind: FuncKind::Normal,
            params: vec![1],
            return_type: 0,
            locals: vec![LocalDecl::temp(0, 0), LocalDecl::named(1, "g", 1, false)],
            blocks: vec![
                BasicBlock {
                    id: 0,
                    statements: vec![],
                    terminator: Terminator::Call {
                        callee: Callee::TraitMethod {
                            trait_def: 0,
                            method_index: 0,
                        },
                        args: vec![Operand::Borrow {
                            lvalue: Lvalue::local(1),
                        }],
                        dest: Lvalue::local(0),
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
    };
    assert_eq!(
        verify_mir(&program, VerifyOptions::default()),
        Vec::<String>::new()
    );

    let errors = verify_mir(
        &program,
        VerifyOptions {
            post_trait_lowering: true,
            post_coroutine_transform: false,
        },
    );
    assert!(errors
        .iter()
        .any(|error| error.contains("TraitUnion remains after trait_lowering")));
    assert!(errors
        .iter()
        .any(|error| error.contains("TraitMethod call remains after trait_lowering")));
}

#[test]
fn rejects_yield_outside_coroutine_and_post_coroutine_transform() {
    let make_program = |kind: FuncKind| MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![MirType::Void, MirType::Int],
        type_defs: vec![],
        globals: vec![],
        init_globals: None,
        functions: vec![MirFunction {
            id: 0,
            name: "gen".to_string(),
            kind,
            params: vec![],
            return_type: 0,
            locals: vec![LocalDecl::temp(0, 0)],
            blocks: vec![
                BasicBlock {
                    id: 0,
                    statements: vec![],
                    terminator: Terminator::Yield {
                        value: Operand::Const {
                            value: ConstValue::Int { value: 1 },
                            type_id: 1,
                        },
                        resume: 1,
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
    };

    let normal_errors = verify_mir(&make_program(FuncKind::Normal), VerifyOptions::default());
    assert!(normal_errors
        .iter()
        .any(|error| error.contains("Yield only allowed in Coroutine functions")));

    let coro_program = make_program(FuncKind::Coroutine {
        yield_type: 1,
        state_def: None,
    });
    assert_eq!(
        verify_mir(&coro_program, VerifyOptions::default()),
        Vec::<String>::new()
    );
    let post_errors = verify_mir(
        &coro_program,
        VerifyOptions {
            post_trait_lowering: false,
            post_coroutine_transform: true,
        },
    );
    assert!(post_errors
        .iter()
        .any(|error| error.contains("Yield remains after coroutine_transform")));
}

fn assign_zero(local: u32, projections: Vec<Projection>) -> Statement {
    Statement::Assign {
        lvalue: Lvalue {
            local,
            projections,
            global_id: None,
        },
        rvalue: Rvalue::Use {
            operand: Operand::Const {
                value: ConstValue::Int { value: 0 },
                type_id: 1,
            },
        },
        span: MirSpan::default(),
    }
}

#[test]
fn rejects_invalid_projections() {
    let program = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![
            MirType::Void,
            MirType::Int,
            MirType::Bool,
            MirType::Struct { def_id: 0 },
            MirType::Array { elem: 1 },
            MirType::TraitUnion { def_id: 1 },
        ],
        type_defs: vec![
            MirTypeDef {
                id: 0,
                name: "Point".to_string(),
                kind: TypeDefKind::Struct {
                    fields: vec![FieldDef {
                        name: "x".to_string(),
                        type_id: 1,
                        mutable: true,
                    }],
                    destructor: None,
                    copy_hook: None,
                    has_diamond_destructor: false,
                    parent_destructors: vec![],
                    traits: vec![],
                },
            },
            MirTypeDef {
                id: 1,
                name: "Drawable".to_string(),
                kind: TypeDefKind::Trait {
                    is_arena_safe: false,
                    methods: vec![],
                    implementors: vec![0],
                },
            },
        ],
        globals: vec![],
        init_globals: None,
        functions: vec![MirFunction {
            id: 0,
            name: "bad_projs".to_string(),
            kind: FuncKind::Normal,
            params: vec![],
            return_type: 0,
            locals: vec![
                LocalDecl::temp(0, 0),
                LocalDecl::named(1, "num", 1, true),
                LocalDecl::named(2, "flag", 2, false),
                LocalDecl::named(3, "pt", 3, true),
                LocalDecl::named(4, "arr", 4, true),
                LocalDecl::named(5, "obj", 5, true),
            ],
            blocks: vec![BasicBlock {
                id: 0,
                statements: vec![
                    assign_zero(1, vec![Projection::Deref]),
                    assign_zero(3, vec![Projection::Field { index: 5 }]),
                    assign_zero(4, vec![Projection::Index { local: 2 }]),
                    assign_zero(1, vec![Projection::UnwrapOptional]),
                    assign_zero(5, vec![Projection::TraitVariant { index: 3 }]),
                ],
                terminator: Terminator::Return,
            }],
            span: MirSpan::default(),
        }],
        entry_point: None,
    };
    let errors = verify_mir(&program, VerifyOptions::default());
    for needle in [
        "Deref applied to non-reference",
        "field index 5 out of range for Point",
        "Index projection local _2 must be Int",
        "UnwrapOptional requires Optional",
        "TraitVariant index 3 out of bounds for Drawable",
    ] {
        assert!(errors.iter().any(|error| error.contains(needle)));
    }
}

#[test]
fn rejects_bad_drop_flags_arena_switch_and_intrinsic() {
    let program = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![MirType::Void, MirType::Int],
        functions: vec![MirFunction {
            id: 0,
            name: "bad_ops".to_string(),
            kind: FuncKind::Normal,
            params: vec![],
            return_type: 0,
            locals: vec![LocalDecl::temp(0, 0), LocalDecl::named(1, "num", 1, true)],
            blocks: vec![
                BasicBlock {
                    id: 0,
                    statements: vec![
                        Statement::Drop {
                            lvalue: Lvalue::local(1),
                            flag: Some(99),
                            span: MirSpan::default(),
                        },
                        Statement::SetDropFlag {
                            flag: 1,
                            active: true,
                        },
                        Statement::ArenaRegister {
                            arena: Lvalue::local(1),
                            value: Lvalue::local(1),
                            destructor: None,
                        },
                    ],
                    terminator: Terminator::Switch {
                        value: Operand::Copy {
                            lvalue: Lvalue::local(1),
                        },
                        targets: vec![
                            SwitchTarget {
                                value: 1,
                                target: 1,
                            },
                            SwitchTarget {
                                value: 1,
                                target: 1,
                            },
                        ],
                        otherwise: 1,
                    },
                },
                BasicBlock {
                    id: 1,
                    statements: vec![],
                    terminator: Terminator::Call {
                        callee: Callee::Intrinsic {
                            name: "NotARealIntrinsic".to_string(),
                        },
                        args: vec![],
                        dest: Lvalue::local(0),
                        next_block: 2,
                        span: MirSpan::default(),
                    },
                },
                BasicBlock {
                    id: 2,
                    statements: vec![],
                    terminator: Terminator::Return,
                },
            ],
            span: MirSpan::default(),
        }],
        ..Default::default()
    };
    let errors = verify_mir(&program, VerifyOptions::default());
    for needle in [
        "invalid drop flag LocalId _99",
        "drop flag _1 must have Bool type",
        "ArenaRegister arena must be Arena",
        "duplicate switch case value 1",
        "unknown intrinsic 'NotARealIntrinsic'",
    ] {
        assert!(errors.iter().any(|error| error.contains(needle)));
    }
}

#[test]
fn rejects_extern_c_function_with_basic_blocks() {
    let program = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![MirType::Void],
        functions: vec![MirFunction {
            id: 0,
            name: "bad_extern".to_string(),
            kind: FuncKind::ExternC {
                symbol: "puts".to_string(),
            },
            params: vec![],
            return_type: 0,
            locals: vec![],
            blocks: vec![BasicBlock {
                id: 0,
                statements: vec![],
                terminator: Terminator::Return,
            }],
            span: MirSpan::default(),
        }],
        ..Default::default()
    };
    let errors = verify_mir(&program, VerifyOptions::default());
    assert!(errors
        .iter()
        .any(|error| error.contains("ExternC function must not have basic blocks")));
}

fn build_malformed_cycle_program() -> MirProgram {
    let mut types = vec![
        MirType::Void,
        MirType::Optional { inner: 1 }, // cycle
        MirType::Proto { def_id: 0 },
        MirType::Optional { inner: 2 },
        MirType::Ref { inner: 3 },     // Ref<Optional<Proto>>
        MirType::WeakRef { inner: 0 }, // WeakRef<Void>
    ];
    let dag_base = u32::try_from(types.len()).unwrap();
    types.push(MirType::Int);
    for i in 0..33_u32 {
        let prev = dag_base + i;
        types.push(MirType::Map {
            key: prev,
            value: prev,
        });
    }
    MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types,
        type_defs: vec![
            MirTypeDef {
                id: 0,
                name: "BadProto".to_string(),
                kind: TypeDefKind::Proto {
                    fields: vec![],
                    parent: Some(0),
                    destructor: None,
                    traits: vec![],
                },
            },
            MirTypeDef {
                id: 1,
                name: "CyclicStruct".to_string(),
                kind: TypeDefKind::Struct {
                    fields: vec![FieldDef {
                        name: "self_val".to_string(),
                        type_id: 1,
                        mutable: false,
                    }],
                    destructor: None,
                    copy_hook: None,
                    has_diamond_destructor: false,
                    parent_destructors: vec![],
                    traits: vec![],
                },
            },
        ],
        functions: vec![MirFunction {
            id: 0,
            name: "weak_deref".to_string(),
            kind: FuncKind::Normal,
            params: vec![1],
            return_type: 0,
            locals: vec![LocalDecl::temp(0, 0), LocalDecl::named(1, "w", 5, false)],
            blocks: vec![BasicBlock {
                id: 0,
                statements: vec![Statement::Assign {
                    lvalue: Lvalue::local(0),
                    rvalue: Rvalue::Use {
                        operand: Operand::Copy {
                            lvalue: Lvalue {
                                local: 1,
                                projections: vec![Projection::Deref],
                                global_id: None,
                            },
                        },
                    },
                    span: MirSpan::default(),
                }],
                terminator: Terminator::Return,
            }],
            span: MirSpan::default(),
        }],
        ..Default::default()
    }
}

#[test]
fn rejects_cyclic_types_dag_explosion_recursive_ref_proto_and_weak_deref() {
    let program = build_malformed_cycle_program();
    let errors = verify_mir(&program, VerifyOptions::default());
    for needle in [
        "cyclic MirType definition",
        "DAG node limit",
        "Proto cannot be boxed in Ref/SharedRef",
        "cyclic Proto parent chain",
        "Deref cannot be applied directly to WeakRef",
    ] {
        assert!(
            errors.iter().any(|e| e.contains(needle)),
            "expected '{needle}' in {errors:?}"
        );
    }
    // Printing cyclic/DAG MIR must terminate cleanly without stack overflow or OOM.
    let printed = crate::print_mir(&program);
    assert!(printed.contains("mir_version"));
}

fn build_strict_mismatch_program() -> MirProgram {
    MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![
            MirType::Int,
            MirType::Float,
            MirType::Bool,
            MirType::String,
            MirType::Map { key: 1, value: 0 },
            MirType::Map { key: 2, value: 0 },
            MirType::Map { key: 3, value: 0 },
            MirType::MultiReturn { types: vec![0, 0] },
            MirType::Optional { inner: 7 },
        ],
        globals: vec![
            MirGlobal {
                id: 0,
                name: "BAD_NAN".to_string(),
                type_id: 1,
                mutable: false,
                initializer: Some(ConstValue::Float { value: f64::NAN }),
                span: MirSpan::default(),
            },
            MirGlobal {
                id: 1,
                name: "BAD_TYPE".to_string(),
                type_id: 0,
                mutable: false,
                initializer: Some(ConstValue::Bool { value: true }),
                span: MirSpan::default(),
            },
        ],
        functions: vec![build_strict_mismatch_fn()],
        ..Default::default()
    }
}

fn build_strict_mismatch_fn() -> MirFunction {
    MirFunction {
        id: 0,
        name: "bad_fn".to_string(),
        kind: FuncKind::Normal,
        params: vec![0, 1, 1],
        return_type: 0,
        locals: vec![
            LocalDecl::temp(0, 0),
            LocalDecl::named(1, "x", 0, true),
            LocalDecl::named(2, "f", 1, true),
        ],
        blocks: vec![BasicBlock {
            id: 0,
            statements: vec![
                Statement::StartLocal { local: 1 },
                Statement::Assign {
                    lvalue: Lvalue::local(0),
                    rvalue: Rvalue::Use {
                        operand: Operand::Const {
                            value: ConstValue::Int { value: 1 },
                            type_id: 0,
                        },
                    },
                    span: MirSpan::default(),
                },
                Statement::Assign {
                    lvalue: Lvalue::local(1),
                    rvalue: Rvalue::Use {
                        operand: Operand::Move {
                            lvalue: Lvalue::local(0),
                        },
                    },
                    span: MirSpan::default(),
                },
                Statement::Assign {
                    lvalue: Lvalue::local(1),
                    rvalue: Rvalue::BinaryOp {
                        op: crate::ir::BinOp::Add,
                        lhs: Operand::Copy {
                            lvalue: Lvalue::local(1),
                        },
                        rhs: Operand::Copy {
                            lvalue: Lvalue::local(2),
                        },
                    },
                    span: MirSpan::default(),
                },
                Statement::EndLocal { local: 1 },
                Statement::Assign {
                    lvalue: Lvalue::local(2),
                    rvalue: Rvalue::Use {
                        operand: Operand::Copy {
                            lvalue: Lvalue::local(1),
                        },
                    },
                    span: MirSpan::default(),
                },
            ],
            terminator: Terminator::Return,
        }],
        span: MirSpan::default(),
    }
}

#[test]
fn rejects_strict_map_keys_params_types_and_dataflow() {
    let program = build_strict_mismatch_program();
    let errors = verify_mir(&program, VerifyOptions::default());
    for needle in [
        "Map key must be String, Int, or Enum",
        "MultiReturn cannot appear in Optional/WeakRef/Borrow",
        "non-finite FloatConst",
        "BoolConst requires Bool",
        "return local _0 cannot appear in params",
        "duplicate param LocalId _1",
        "BinaryOp Add operand type mismatch",
        "use of local _1 after EndLocal",
        "Assign type mismatch",
        "Return reached without definite assignment",
    ] {
        assert!(
            errors.iter().any(|e| e.contains(needle)),
            "expected '{needle}' in {errors:?}"
        );
    }
}

fn build_static_trait_method_defs() -> (Vec<MirType>, Vec<MirTypeDef>) {
    let types = vec![
        MirType::Int,
        MirType::Struct { def_id: 0 },
        MirType::TraitUnion { def_id: 1 },
        MirType::Borrow {
            inner: 2,
            mutable: false,
        },
    ];
    let type_defs = vec![
        MirTypeDef {
            id: 0,
            name: "Impl".to_string(),
            kind: TypeDefKind::Struct {
                fields: vec![],
                destructor: None,
                copy_hook: None,
                has_diamond_destructor: false,
                parent_destructors: vec![],
                traits: vec![TraitImplEntry {
                    trait_def: 1,
                    methods: vec![0],
                }],
            },
        },
        MirTypeDef {
            id: 1,
            name: "Api".to_string(),
            kind: TypeDefKind::Trait {
                is_arena_safe: false,
                methods: vec![TraitMethodSig {
                    name: "scale".to_string(),
                    receiver_kind: ReceiverKind::Static,
                    params: vec![0],
                    return_type: 0,
                }],
                implementors: vec![0],
            },
        },
    ];
    (types, type_defs)
}

fn build_static_trait_method_program(call_args: Vec<Operand>) -> MirProgram {
    let (types, type_defs) = build_static_trait_method_defs();
    let impl_fn = MirFunction {
        id: 0,
        name: "Impl.scale".to_string(),
        kind: FuncKind::Normal,
        params: vec![1],
        return_type: 0,
        locals: vec![LocalDecl::temp(0, 0), LocalDecl::named(1, "x", 0, false)],
        blocks: vec![BasicBlock {
            id: 0,
            statements: vec![Statement::Assign {
                lvalue: Lvalue::local(0),
                rvalue: Rvalue::Use {
                    operand: Operand::Copy {
                        lvalue: Lvalue::local(1),
                    },
                },
                span: MirSpan::default(),
            }],
            terminator: Terminator::Return,
        }],
        span: MirSpan::default(),
    };
    let caller_fn = MirFunction {
        id: 1,
        name: "caller".to_string(),
        kind: FuncKind::Normal,
        params: vec![1],
        return_type: 0,
        locals: vec![LocalDecl::temp(0, 0), LocalDecl::named(1, "api", 3, false)],
        blocks: vec![
            BasicBlock {
                id: 0,
                statements: vec![],
                terminator: Terminator::Call {
                    callee: Callee::TraitMethod {
                        trait_def: 1,
                        method_index: 0,
                    },
                    args: call_args,
                    dest: Lvalue::local(0),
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
    };
    MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types,
        type_defs,
        globals: vec![],
        init_globals: None,
        functions: vec![impl_fn, caller_fn],
        entry_point: None,
    }
}

#[test]
fn verifies_static_trait_method_receiver_arg_count() {
    let ok_program = build_static_trait_method_program(vec![
        Operand::Borrow {
            lvalue: Lvalue::local(1),
        },
        Operand::Const {
            value: ConstValue::Int { value: 7 },
            type_id: 0,
        },
    ]);
    assert_eq!(
        verify_mir(&ok_program, VerifyOptions::default()),
        Vec::<String>::new()
    );

    let bad_program = build_static_trait_method_program(vec![Operand::Const {
        value: ConstValue::Int { value: 7 },
        type_id: 0,
    }]);
    let errors = verify_mir(&bad_program, VerifyOptions::default());
    assert!(
        errors
            .iter()
            .any(|error| error.contains("TraitMethod Api.scale expects 2 args, got 1")),
        "unexpected errors: {errors:?}"
    );
}

#[test]
fn rejects_explicit_copy_of_trait_union() {
    let program = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![
            MirType::Void,
            MirType::Struct { def_id: 0 },
            MirType::TraitUnion { def_id: 1 },
        ],
        type_defs: vec![
            MirTypeDef {
                id: 0,
                name: "Item".to_string(),
                kind: TypeDefKind::Struct {
                    fields: vec![],
                    destructor: None,
                    copy_hook: None,
                    has_diamond_destructor: false,
                    parent_destructors: vec![],
                    traits: vec![TraitImplEntry {
                        trait_def: 1,
                        methods: vec![],
                    }],
                },
            },
            MirTypeDef {
                id: 1,
                name: "Token".to_string(),
                kind: TypeDefKind::Trait {
                    is_arena_safe: false,
                    methods: vec![],
                    implementors: vec![0],
                },
            },
        ],
        globals: vec![],
        init_globals: None,
        functions: vec![MirFunction {
            id: 0,
            name: "bad_copy".to_string(),
            kind: FuncKind::Normal,
            params: vec![1],
            return_type: 0,
            locals: vec![
                LocalDecl::temp(0, 0),
                LocalDecl::named(1, "t", 2, false),
                LocalDecl::temp(2, 2),
            ],
            blocks: vec![BasicBlock {
                id: 0,
                statements: vec![Statement::Assign {
                    lvalue: Lvalue::local(2),
                    rvalue: Rvalue::ExplicitCopy {
                        lvalue: Lvalue::local(1),
                    },
                    span: MirSpan::default(),
                }],
                terminator: Terminator::Return,
            }],
            span: MirSpan::default(),
        }],
        entry_point: None,
    };
    let errors = verify_mir(&program, VerifyOptions::default());
    assert!(
        errors
            .iter()
            .any(|error| error.contains("ExplicitCopy cannot copy move-only TraitUnion")),
        "unexpected errors: {errors:?}"
    );
}

#[test]
fn rejects_bad_intrinsic_arity_and_odd_map_init() {
    let int_const = Operand::Const {
        value: ConstValue::Int { value: 1 },
        type_id: 1,
    };
    let call_block = |id: u32, name: &str, args: Vec<Operand>, next: u32| BasicBlock {
        id,
        statements: vec![],
        terminator: Terminator::Call {
            callee: Callee::Intrinsic {
                name: name.to_string(),
            },
            args,
            dest: Lvalue::local(0),
            next_block: next,
            span: MirSpan::default(),
        },
    };
    let program = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![MirType::Void, MirType::Int],
        type_defs: vec![],
        globals: vec![],
        init_globals: None,
        functions: vec![MirFunction {
            id: 0,
            name: "bad_intrinsics".to_string(),
            kind: FuncKind::Normal,
            params: vec![],
            return_type: 0,
            locals: vec![LocalDecl::temp(0, 0)],
            blocks: vec![
                call_block(0, "String.size", vec![], 1),
                call_block(1, "ProtoAlloc", vec![], 2),
                call_block(
                    2,
                    "Assert",
                    vec![int_const.clone(), int_const.clone(), int_const.clone()],
                    3,
                ),
                call_block(3, "Map.init", vec![int_const], 4),
                BasicBlock {
                    id: 4,
                    statements: vec![],
                    terminator: Terminator::Return,
                },
            ],
            span: MirSpan::default(),
        }],
        entry_point: None,
    };
    let errors = verify_mir(&program, VerifyOptions::default());
    for needle in [
        "Intrinsic 'String.size' expects 1 arg(s), got 0",
        "Intrinsic 'ProtoAlloc' expects at least 1 arg(s), got 0",
        "Intrinsic 'Assert' expects 1..=2 args, got 3",
        "Intrinsic 'Map.init' expects an even number of key/value args, got 1",
    ] {
        assert!(
            errors.iter().any(|error| error.contains(needle)),
            "expected '{needle}' in {errors:?}"
        );
    }
}

#[test]
fn reports_mismatched_global_id_once() {
    let program = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![MirType::Int],
        type_defs: vec![],
        globals: vec![MirGlobal {
            id: 7,
            name: "bad_id".to_string(),
            type_id: 0,
            mutable: false,
            initializer: Some(ConstValue::Int { value: 1 }),
            span: MirSpan::default(),
        }],
        init_globals: None,
        functions: vec![],
        entry_point: None,
    };
    let errors = verify_mir(&program, VerifyOptions::default());
    let mismatch_count = errors
        .iter()
        .filter(|error| error.contains("id 7 does not match index 0"))
        .count();
    assert_eq!(mismatch_count, 1, "expected single error, got {errors:?}");
}
