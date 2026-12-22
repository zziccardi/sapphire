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
            params: vec![],
            return_type: 0,
            locals: vec![LocalDecl::temp(0, 0)],
            blocks: vec![
                BasicBlock {
                    id: 0,
                    statements: vec![],
                    terminator: Terminator::Call {
                        callee: Callee::TraitMethod {
                            trait_def: 0,
                            method_index: 0,
                        },
                        args: vec![],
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
                    Statement::Assign {
                        lvalue: Lvalue {
                            local: 1,
                            projections: vec![Projection::Deref],
                            global_id: None,
                        },
                        rvalue: Rvalue::Use {
                            operand: Operand::Const {
                                value: ConstValue::Int { value: 0 },
                                type_id: 1,
                            },
                        },
                        span: MirSpan::default(),
                    },
                    Statement::Assign {
                        lvalue: Lvalue {
                            local: 3,
                            projections: vec![Projection::Field { index: 5 }],
                            global_id: None,
                        },
                        rvalue: Rvalue::Use {
                            operand: Operand::Const {
                                value: ConstValue::Int { value: 0 },
                                type_id: 1,
                            },
                        },
                        span: MirSpan::default(),
                    },
                    Statement::Assign {
                        lvalue: Lvalue {
                            local: 4,
                            projections: vec![Projection::Index { local: 2 }],
                            global_id: None,
                        },
                        rvalue: Rvalue::Use {
                            operand: Operand::Const {
                                value: ConstValue::Int { value: 0 },
                                type_id: 1,
                            },
                        },
                        span: MirSpan::default(),
                    },
                    Statement::Assign {
                        lvalue: Lvalue {
                            local: 1,
                            projections: vec![Projection::UnwrapOptional],
                            global_id: None,
                        },
                        rvalue: Rvalue::Use {
                            operand: Operand::Const {
                                value: ConstValue::Int { value: 0 },
                                type_id: 1,
                            },
                        },
                        span: MirSpan::default(),
                    },
                    Statement::Assign {
                        lvalue: Lvalue {
                            local: 5,
                            projections: vec![Projection::TraitVariant { index: 3 }],
                            global_id: None,
                        },
                        rvalue: Rvalue::Use {
                            operand: Operand::Const {
                                value: ConstValue::Int { value: 0 },
                                type_id: 1,
                            },
                        },
                        span: MirSpan::default(),
                    },
                ],
                terminator: Terminator::Return,
            }],
            span: MirSpan::default(),
        }],
        entry_point: None,
    };
    let errors = verify_mir(&program, VerifyOptions::default());
    assert!(errors
        .iter()
        .any(|error| error.contains("Deref applied to non-reference")));
    assert!(errors
        .iter()
        .any(|error| error.contains("field index 5 out of range for Point")));
    assert!(errors
        .iter()
        .any(|error| error.contains("Index projection local _2 must be Int")));
    assert!(errors
        .iter()
        .any(|error| error.contains("UnwrapOptional requires Optional")));
    assert!(errors
        .iter()
        .any(|error| error.contains("TraitVariant index 3 out of bounds for Drawable")));
}

#[test]
fn rejects_bad_drop_flags_arena_switch_intrinsic_and_extern_blocks() {
    let program = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![MirType::Void, MirType::Int],
        type_defs: vec![],
        globals: vec![],
        init_globals: None,
        functions: vec![
            MirFunction {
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
            },
            MirFunction {
                id: 1,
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
            },
        ],
        entry_point: None,
    };
    let errors = verify_mir(&program, VerifyOptions::default());
    assert!(errors
        .iter()
        .any(|error| error.contains("invalid drop flag LocalId _99")));
    assert!(errors
        .iter()
        .any(|error| error.contains("drop flag _1 must have Bool type")));
    assert!(errors
        .iter()
        .any(|error| error.contains("ArenaRegister arena must be Arena")));
    assert!(errors
        .iter()
        .any(|error| error.contains("duplicate switch case value 1")));
    assert!(errors
        .iter()
        .any(|error| error.contains("unknown intrinsic 'NotARealIntrinsic'")));
    assert!(errors
        .iter()
        .any(|error| error.contains("ExternC function must not have basic blocks")));
}
