use sapphire_mir::{
    AggregateKind, BasicBlock, BinOp, Callee, ConstValue, EnumVariantDef, FuncKind, LocalDecl,
    Lvalue, MirFunction, MirGlobal, MirProgram, MirSpan, MirType, MirTypeDef, Operand, Projection,
    Rvalue, Statement, SwitchTarget, Terminator, TypeDefKind, UnOp, MIR_SCHEMA_VERSION,
};

use crate::emitter::{IrEmitter, TextLlvmEmitter};
use crate::error::LlvmCodegenError;

#[test]
fn emits_checked_div_checked_fptosi_and_multi_return() {
    // types: 0=int, 1=float, 2=bool, 3=(int, bool)
    let pair_fn = MirFunction {
        id: 0,
        name: "make_pair".to_string(),
        kind: FuncKind::Normal,
        params: vec![1, 2],
        return_type: 3,
        locals: vec![
            LocalDecl::temp(0, 3),
            LocalDecl::named(1, "left", 0, false),
            LocalDecl::named(2, "right", 1, false),
            LocalDecl::temp(3, 0),
            LocalDecl::temp(4, 0),
        ],
        blocks: vec![BasicBlock {
            id: 0,
            statements: vec![
                Statement::Assign {
                    lvalue: Lvalue::local(3),
                    rvalue: Rvalue::Cast {
                        operand: Operand::Copy {
                            lvalue: Lvalue::local(2),
                        },
                        target_type: 0,
                    },
                    span: MirSpan::default(),
                },
                Statement::Assign {
                    lvalue: Lvalue::local(4),
                    rvalue: Rvalue::BinaryOp {
                        op: BinOp::Div,
                        lhs: Operand::Copy {
                            lvalue: Lvalue::local(1),
                        },
                        rhs: Operand::Copy {
                            lvalue: Lvalue::local(3),
                        },
                    },
                    span: MirSpan::default(),
                },
                Statement::Assign {
                    lvalue: Lvalue::global(0),
                    rvalue: Rvalue::Use {
                        operand: Operand::Copy {
                            lvalue: Lvalue::local(4),
                        },
                    },
                    span: MirSpan::default(),
                },
                Statement::Assign {
                    lvalue: Lvalue::local(0),
                    rvalue: Rvalue::Aggregate {
                        aggregate_kind: AggregateKind::MultiReturn,
                        fields: vec![
                            Operand::Copy {
                                lvalue: Lvalue::local(4),
                            },
                            Operand::Const {
                                value: ConstValue::Bool { value: true },
                                type_id: 2,
                            },
                        ],
                    },
                    span: MirSpan::default(),
                },
            ],
            terminator: Terminator::Return,
        }],
        span: MirSpan::default(),
    };

    let caller_fn = MirFunction {
        id: 1,
        name: "use_pair".to_string(),
        kind: FuncKind::Test,
        params: vec![],
        return_type: 0,
        locals: vec![LocalDecl::temp(0, 0), LocalDecl::temp(1, 3)],
        blocks: vec![
            BasicBlock {
                id: 0,
                statements: vec![],
                terminator: Terminator::Call {
                    callee: Callee::Direct { func_id: 0 },
                    args: vec![
                        Operand::Const {
                            value: ConstValue::Int { value: 20 },
                            type_id: 0,
                        },
                        Operand::Const {
                            value: ConstValue::Float { value: 4.5 },
                            type_id: 1,
                        },
                    ],
                    dest: Lvalue::local(1),
                    next_block: 1,
                    span: MirSpan::default(),
                },
            },
            BasicBlock {
                id: 1,
                statements: vec![Statement::Assign {
                    lvalue: Lvalue::local(0),
                    rvalue: Rvalue::Use {
                        operand: Operand::Copy {
                            lvalue: Lvalue {
                                local: 1,
                                projections: vec![Projection::Field { index: 0 }],
                                global_id: None,
                            },
                        },
                    },
                    span: MirSpan::default(),
                }],
                terminator: Terminator::Switch {
                    value: Operand::Copy {
                        lvalue: Lvalue {
                            local: 1,
                            projections: vec![Projection::Field { index: 1 }],
                            global_id: None,
                        },
                    },
                    targets: vec![SwitchTarget {
                        value: 1,
                        target: 2,
                    }],
                    otherwise: 2,
                },
            },
            BasicBlock {
                id: 2,
                statements: vec![],
                terminator: Terminator::Return,
            },
        ],
        span: MirSpan::default(),
    };

    let program = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![
            MirType::Int,
            MirType::Float,
            MirType::Bool,
            MirType::MultiReturn { types: vec![0, 2] },
        ],
        type_defs: vec![],
        globals: vec![MirGlobal {
            id: 0,
            name: "last_q".to_string(),
            type_id: 0,
            mutable: true,
            initializer: Some(ConstValue::Int { value: 0 }),
            span: MirSpan::default(),
        }],
        init_globals: None,
        functions: vec![pair_fn, caller_fn],
        entry_point: None,
    };

    let ir = TextLlvmEmitter::default()
        .emit_module(&program, "codegen_demo")
        .expect("emit module");
    assert!(ir.contains("fcmp uno double"));
    assert!(ir.contains("fptosi double"));
    assert!(ir.contains("icmp eq i64"));
    assert!(ir.contains("sdiv i64"));
    assert!(ir.contains("insertvalue { i64, i8 }"));
    assert!(ir.contains("getelementptr inbounds { i64, i8 }"));
    assert!(ir.contains("store i64"));
    assert!(ir.contains("@sp_g_0_last_q"));
}

#[test]
fn emits_unary_float_bool_enum_casts_switches_and_void_calls() {
    // types: 0=void, 1=int, 2=float, 3=bool, 4=Enum(0)
    let noop_fn = MirFunction {
        id: 0,
        name: "noop_helper".to_string(),
        kind: FuncKind::Normal,
        params: vec![],
        return_type: 0,
        locals: vec![LocalDecl::temp(0, 0)],
        blocks: vec![BasicBlock {
            id: 0,
            statements: vec![Statement::StartLocal { local: 0 }, Statement::NoOp],
            terminator: Terminator::Return,
        }],
        span: MirSpan::default(),
    };

    let ops_fn = MirFunction {
        id: 1,
        name: "all_ops".to_string(),
        kind: FuncKind::Normal,
        params: vec![1, 2, 3],
        return_type: 1,
        locals: vec![
            LocalDecl::temp(0, 1),
            LocalDecl::named(1, "num", 1, false),
            LocalDecl::named(2, "flt", 2, false),
            LocalDecl::named(3, "flag", 3, false),
            LocalDecl::temp(4, 2),
            LocalDecl::temp(5, 3),
            LocalDecl::temp(6, 0),
        ],
        blocks: vec![
            BasicBlock {
                id: 0,
                statements: vec![
                    Statement::Assign {
                        lvalue: Lvalue::local(0),
                        rvalue: Rvalue::UnaryOp {
                            op: UnOp::Neg,
                            operand: Operand::Copy {
                                lvalue: Lvalue::local(1),
                            },
                        },
                        span: MirSpan::default(),
                    },
                    Statement::Assign {
                        lvalue: Lvalue::local(4),
                        rvalue: Rvalue::UnaryOp {
                            op: UnOp::Neg,
                            operand: Operand::Copy {
                                lvalue: Lvalue::local(2),
                            },
                        },
                        span: MirSpan::default(),
                    },
                    Statement::Assign {
                        lvalue: Lvalue::local(5),
                        rvalue: Rvalue::UnaryOp {
                            op: UnOp::Not,
                            operand: Operand::Copy {
                                lvalue: Lvalue::local(3),
                            },
                        },
                        span: MirSpan::default(),
                    },
                    Statement::Assign {
                        lvalue: Lvalue::local(4),
                        rvalue: Rvalue::BinaryOp {
                            op: BinOp::Add,
                            lhs: Operand::Copy {
                                lvalue: Lvalue::local(4),
                            },
                            rhs: Operand::Const {
                                value: ConstValue::Float { value: 1.0 },
                                type_id: 2,
                            },
                        },
                        span: MirSpan::default(),
                    },
                    Statement::Assign {
                        lvalue: Lvalue::local(5),
                        rvalue: Rvalue::BinaryOp {
                            op: BinOp::Eq,
                            lhs: Operand::Copy {
                                lvalue: Lvalue::local(5),
                            },
                            rhs: Operand::Const {
                                value: ConstValue::Bool { value: false },
                                type_id: 3,
                            },
                        },
                        span: MirSpan::default(),
                    },
                    Statement::Assign {
                        lvalue: Lvalue::local(5),
                        rvalue: Rvalue::BinaryOp {
                            op: BinOp::Ne,
                            lhs: Operand::Const {
                                value: ConstValue::EnumVariant {
                                    def_id: 0,
                                    variant: "One".to_string(),
                                },
                                type_id: 4,
                            },
                            rhs: Operand::Const {
                                value: ConstValue::EnumVariant {
                                    def_id: 0,
                                    variant: "One".to_string(),
                                },
                                type_id: 4,
                            },
                        },
                        span: MirSpan::default(),
                    },
                    Statement::Assign {
                        lvalue: Lvalue::local(4),
                        rvalue: Rvalue::Cast {
                            operand: Operand::Copy {
                                lvalue: Lvalue::local(1),
                            },
                            target_type: 2,
                        },
                        span: MirSpan::default(),
                    },
                    Statement::Assign {
                        lvalue: Lvalue::local(0),
                        rvalue: Rvalue::Cast {
                            operand: Operand::Copy {
                                lvalue: Lvalue::local(3),
                            },
                            target_type: 1,
                        },
                        span: MirSpan::default(),
                    },
                    Statement::Assign {
                        lvalue: Lvalue::local(5),
                        rvalue: Rvalue::Cast {
                            operand: Operand::Copy {
                                lvalue: Lvalue::local(0),
                            },
                            target_type: 3,
                        },
                        span: MirSpan::default(),
                    },
                ],
                terminator: Terminator::Call {
                    callee: Callee::Direct { func_id: 0 },
                    args: vec![],
                    dest: Lvalue::local(6),
                    next_block: 1,
                    span: MirSpan::default(),
                },
            },
            BasicBlock {
                id: 1,
                statements: vec![],
                terminator: Terminator::Switch {
                    value: Operand::Copy {
                        lvalue: Lvalue::local(0),
                    },
                    targets: vec![SwitchTarget {
                        value: 1,
                        target: 2,
                    }],
                    otherwise: 3,
                },
            },
            BasicBlock {
                id: 2,
                statements: vec![],
                terminator: Terminator::Goto { target: 4 },
            },
            BasicBlock {
                id: 3,
                statements: vec![],
                terminator: Terminator::Panic {
                    message: "boom".to_string(),
                    span: MirSpan::default(),
                },
            },
            BasicBlock {
                id: 4,
                statements: vec![],
                terminator: Terminator::Return,
            },
            BasicBlock {
                id: 5,
                statements: vec![],
                terminator: Terminator::Unreachable,
            },
        ],
        span: MirSpan::default(),
    };

    let program = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![
            MirType::Void,
            MirType::Int,
            MirType::Float,
            MirType::Bool,
            MirType::Enum { def_id: 0 },
        ],
        type_defs: vec![MirTypeDef {
            id: 0,
            name: "Kind".to_string(),
            kind: TypeDefKind::Enum {
                is_string_backed: false,
                variants: vec![EnumVariantDef {
                    name: "One".to_string(),
                    value: ConstValue::Int { value: 1 },
                }],
            },
        }],
        globals: vec![],
        init_globals: None,
        functions: vec![noop_fn, ops_fn],
        entry_point: None,
    };

    let ir = TextLlvmEmitter::default()
        .emit_module(&program, "ops_demo")
        .expect("emit module");
    assert!(ir.contains("sub i64 0,"));
    assert!(ir.contains("fneg double"));
    assert!(ir.contains("xor i1"));
    assert!(ir.contains("fadd double"));
    assert!(ir.contains("icmp eq i1"));
    assert!(ir.contains("icmp ne i64"));
    assert!(ir.contains("sitofp i64"));
    assert!(ir.contains("zext i1"));
    assert!(ir.contains("call void @sp_f_0_noop_helper()"));
    assert!(ir.contains("switch i64"));
    assert!(ir.contains("call void @sp_panic(ptr"));
    assert!(ir.contains("unreachable"));
}

#[test]
fn rejects_unsupported_constructs_and_invalid_refs_with_typed_errors() {
    let make_single_stmt_program = |statement: Statement| MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![MirType::Void, MirType::Int, MirType::Float],
        type_defs: vec![],
        globals: vec![],
        init_globals: None,
        functions: vec![MirFunction {
            id: 0,
            name: "f".to_string(),
            kind: FuncKind::Normal,
            params: vec![],
            return_type: 0,
            locals: vec![LocalDecl::temp(0, 0), LocalDecl::temp(1, 1)],
            blocks: vec![BasicBlock {
                id: 0,
                statements: vec![statement],
                terminator: Terminator::Return,
            }],
            span: MirSpan::default(),
        }],
        entry_point: None,
    };

    // Unsupported projection (`Deref`).
    let proj_err = TextLlvmEmitter::default()
        .emit_module(
            &make_single_stmt_program(Statement::Assign {
                lvalue: Lvalue {
                    local: 1,
                    projections: vec![Projection::Deref],
                    global_id: None,
                },
                rvalue: Rvalue::Use {
                    operand: Operand::Const {
                        value: ConstValue::Int { value: 1 },
                        type_id: 1,
                    },
                },
                span: MirSpan::default(),
            }),
            "bad_proj",
        )
        .unwrap_err();
    assert!(matches!(
        proj_err,
        LlvmCodegenError::UnsupportedConstruct(_)
    ));

    // Unsupported operand (`Borrow`).
    let op_err = TextLlvmEmitter::default()
        .emit_module(
            &make_single_stmt_program(Statement::Assign {
                lvalue: Lvalue::local(1),
                rvalue: Rvalue::Use {
                    operand: Operand::Borrow {
                        lvalue: Lvalue::local(1),
                    },
                },
                span: MirSpan::default(),
            }),
            "bad_op",
        )
        .unwrap_err();
    assert!(matches!(op_err, LlvmCodegenError::UnsupportedConstruct(_)));

    // Unsupported statement (`Drop`).
    let stmt_err = TextLlvmEmitter::default()
        .emit_module(
            &make_single_stmt_program(Statement::Drop {
                lvalue: Lvalue::local(1),
                flag: None,
                span: MirSpan::default(),
            }),
            "bad_stmt",
        )
        .unwrap_err();
    assert!(matches!(
        stmt_err,
        LlvmCodegenError::UnsupportedConstruct(_)
    ));

    // Unsupported rvalue (`ExplicitCopy`).
    let rv_err = TextLlvmEmitter::default()
        .emit_module(
            &make_single_stmt_program(Statement::Assign {
                lvalue: Lvalue::local(1),
                rvalue: Rvalue::ExplicitCopy {
                    lvalue: Lvalue::local(1),
                },
                span: MirSpan::default(),
            }),
            "bad_rv",
        )
        .unwrap_err();
    assert!(matches!(rv_err, LlvmCodegenError::UnsupportedConstruct(_)));

    // Unsupported cast (`Float -> Void`).
    let cast_err = TextLlvmEmitter::default()
        .emit_module(
            &make_single_stmt_program(Statement::Assign {
                lvalue: Lvalue::local(0),
                rvalue: Rvalue::Cast {
                    operand: Operand::Const {
                        value: ConstValue::Float { value: 1.5 },
                        type_id: 2,
                    },
                    target_type: 0,
                },
                span: MirSpan::default(),
            }),
            "bad_cast",
        )
        .unwrap_err();
    assert!(matches!(
        cast_err,
        LlvmCodegenError::UnsupportedConstruct(_)
    ));

    // Invalid GlobalId reference.
    let ref_err = TextLlvmEmitter::default()
        .emit_module(
            &make_single_stmt_program(Statement::Assign {
                lvalue: Lvalue::global(99),
                rvalue: Rvalue::Use {
                    operand: Operand::Const {
                        value: ConstValue::Int { value: 1 },
                        type_id: 1,
                    },
                },
                span: MirSpan::default(),
            }),
            "bad_ref",
        )
        .unwrap_err();
    assert!(matches!(ref_err, LlvmCodegenError::InvalidMirRef(_)));

    // Invalid callee FuncId.
    let bad_call_prog = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![MirType::Void],
        type_defs: vec![],
        globals: vec![],
        init_globals: None,
        functions: vec![MirFunction {
            id: 0,
            name: "bad_call".to_string(),
            kind: FuncKind::Normal,
            params: vec![],
            return_type: 0,
            locals: vec![LocalDecl::temp(0, 0)],
            blocks: vec![BasicBlock {
                id: 0,
                statements: vec![],
                terminator: Terminator::Call {
                    callee: Callee::Direct { func_id: 42 },
                    args: vec![],
                    dest: Lvalue::local(0),
                    next_block: 0,
                    span: MirSpan::default(),
                },
            }],
            span: MirSpan::default(),
        }],
        entry_point: None,
    };
    let call_err = TextLlvmEmitter::default()
        .emit_module(&bad_call_prog, "bad_call")
        .unwrap_err();
    assert!(matches!(call_err, LlvmCodegenError::InvalidMirRef(_)));
}
