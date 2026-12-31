use sapphire_mir::{
    AggregateKind, BasicBlock, BinOp, Callee, ConstValue, EnumVariantDef, FuncKind, LocalDecl,
    Lvalue, MirFunction, MirGlobal, MirProgram, MirSpan, MirType, MirTypeDef, Operand, Projection,
    Rvalue, Statement, SwitchTarget, Terminator, TypeDefKind, UnOp, MIR_SCHEMA_VERSION,
};

use crate::emitter::{IrEmitter, TextLlvmEmitter};
use crate::error::LlvmCodegenError;

fn assign(lvalue: Lvalue, rvalue: Rvalue) -> Statement {
    Statement::Assign {
        lvalue,
        rvalue,
        span: MirSpan::default(),
    }
}

fn copy_local(local: u32) -> Operand {
    Operand::Copy {
        lvalue: Lvalue::local(local),
    }
}

fn build_make_pair_fn() -> MirFunction {
    MirFunction {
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
                assign(
                    Lvalue::local(3),
                    Rvalue::Cast {
                        operand: copy_local(2),
                        target_type: 0,
                    },
                ),
                assign(
                    Lvalue::local(4),
                    Rvalue::BinaryOp {
                        op: BinOp::Div,
                        lhs: copy_local(1),
                        rhs: copy_local(3),
                    },
                ),
                assign(
                    Lvalue::global(0),
                    Rvalue::Use {
                        operand: copy_local(4),
                    },
                ),
                assign(
                    Lvalue::local(0),
                    Rvalue::Aggregate {
                        aggregate_kind: AggregateKind::MultiReturn,
                        fields: vec![
                            copy_local(4),
                            Operand::Const {
                                value: ConstValue::Bool { value: true },
                                type_id: 2,
                            },
                        ],
                    },
                ),
            ],
            terminator: Terminator::Return,
        }],
        span: MirSpan::default(),
    }
}

fn build_use_pair_fn() -> MirFunction {
    MirFunction {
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
                statements: vec![assign(
                    Lvalue::local(0),
                    Rvalue::Use {
                        operand: Operand::Copy {
                            lvalue: Lvalue {
                                local: 1,
                                projections: vec![Projection::Field { index: 0 }],
                                global_id: None,
                            },
                        },
                    },
                )],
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
    }
}

#[test]
fn emits_checked_div_checked_fptosi_and_multi_return() {
    let program = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![
            MirType::Int,
            MirType::Float,
            MirType::Bool,
            MirType::MultiReturn { types: vec![0, 2] },
        ],
        globals: vec![MirGlobal {
            id: 0,
            name: "last_q".to_string(),
            type_id: 0,
            mutable: true,
            initializer: Some(ConstValue::Int { value: 0 }),
            span: MirSpan::default(),
        }],
        functions: vec![build_make_pair_fn(), build_use_pair_fn()],
        ..Default::default()
    };

    let ir = TextLlvmEmitter::default()
        .emit_module(&program, "codegen_demo")
        .expect("emit module");
    for expected in [
        "fcmp uno double",
        "fptosi double",
        "icmp eq i64",
        "sdiv i64",
        "insertvalue { i64, i8 }",
        "getelementptr inbounds { i64, i8 }",
        "store i64",
        "@sp_g_0_last_q",
    ] {
        assert!(ir.contains(expected), "missing `{expected}` in:\n{ir}");
    }
    crate::verify_test_util::assert_valid_llvm_ir(&ir);
}

fn build_scalar_ops_statements() -> Vec<Statement> {
    let enum_one = || Operand::Const {
        value: ConstValue::EnumVariant {
            def_id: 0,
            variant: "One".to_string(),
        },
        type_id: 4,
    };
    let cast = |dest: u32, src: u32, target_type: u32| {
        assign(
            Lvalue::local(dest),
            Rvalue::Cast {
                operand: copy_local(src),
                target_type,
            },
        )
    };
    vec![
        assign(
            Lvalue::local(0),
            Rvalue::UnaryOp {
                op: UnOp::Neg,
                operand: copy_local(1),
            },
        ),
        assign(
            Lvalue::local(4),
            Rvalue::UnaryOp {
                op: UnOp::Neg,
                operand: copy_local(2),
            },
        ),
        assign(
            Lvalue::local(5),
            Rvalue::UnaryOp {
                op: UnOp::Not,
                operand: copy_local(3),
            },
        ),
        assign(
            Lvalue::local(4),
            Rvalue::BinaryOp {
                op: BinOp::Add,
                lhs: copy_local(4),
                rhs: Operand::Const {
                    value: ConstValue::Float { value: 1.0 },
                    type_id: 2,
                },
            },
        ),
        assign(
            Lvalue::local(5),
            Rvalue::BinaryOp {
                op: BinOp::Eq,
                lhs: copy_local(5),
                rhs: Operand::Const {
                    value: ConstValue::Bool { value: false },
                    type_id: 3,
                },
            },
        ),
        assign(
            Lvalue::local(5),
            Rvalue::BinaryOp {
                op: BinOp::Ne,
                lhs: enum_one(),
                rhs: enum_one(),
            },
        ),
        cast(4, 1, 2),
        cast(0, 3, 1),
        cast(5, 0, 3),
    ]
}

fn build_all_ops_fn() -> MirFunction {
    MirFunction {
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
                statements: build_scalar_ops_statements(),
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
                    value: copy_local(0),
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
    }
}

#[test]
fn emits_unary_float_bool_enum_casts_switches_and_void_calls() {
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
        functions: vec![noop_fn, build_all_ops_fn()],
        ..Default::default()
    };

    let ir = TextLlvmEmitter::default()
        .emit_module(&program, "ops_demo")
        .expect("emit module");
    for expected in [
        "sub i64 0,",
        "fneg double",
        "xor i1",
        "fadd double",
        "icmp eq i1",
        "icmp ne i64",
        "sitofp i64",
        "zext i1",
        "call void @sp_f_0_noop_helper()",
        "switch i64",
        "call void @sp_panic(ptr",
        "unreachable",
    ] {
        assert!(ir.contains(expected), "missing `{expected}` in:\n{ir}");
    }
}

fn single_stmt_program(statement: Statement) -> MirProgram {
    MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![MirType::Void, MirType::Int, MirType::Float],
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
        ..Default::default()
    }
}

#[test]
fn rejects_unsupported_constructs_with_typed_errors() {
    let int_one = Operand::Const {
        value: ConstValue::Int { value: 1 },
        type_id: 1,
    };
    let cases = [
        assign(
            Lvalue {
                local: 1,
                projections: vec![Projection::Index { local: 1 }],
                global_id: None,
            },
            Rvalue::Use { operand: int_one },
        ),
        Statement::ArenaRegister {
            arena: Lvalue::local(1),
            value: Lvalue::local(1),
            destructor: None,
        },
        assign(
            Lvalue::local(1),
            Rvalue::MakeDynamicTrait {
                value: copy_local(1),
                trait_def: 0,
                concrete_def: 0,
            },
        ),
        assign(
            Lvalue::local(0),
            Rvalue::Cast {
                operand: Operand::Const {
                    value: ConstValue::Float { value: 1.5 },
                    type_id: 2,
                },
                target_type: 0,
            },
        ),
    ];
    for statement in cases {
        let error = TextLlvmEmitter::default()
            .emit_module(&single_stmt_program(statement), "bad")
            .unwrap_err();
        assert!(matches!(error, LlvmCodegenError::UnsupportedConstruct(_)));
    }
}

#[test]
fn rejects_invalid_mir_references_with_typed_errors() {
    let bad_global = single_stmt_program(assign(
        Lvalue::global(99),
        Rvalue::Use {
            operand: Operand::Const {
                value: ConstValue::Int { value: 1 },
                type_id: 1,
            },
        },
    ));
    let global_err = TextLlvmEmitter::default()
        .emit_module(&bad_global, "bad_global")
        .unwrap_err();
    assert!(matches!(global_err, LlvmCodegenError::InvalidMirRef(_)));

    let bad_call = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![MirType::Void],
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
        ..Default::default()
    };
    let call_err = TextLlvmEmitter::default()
        .emit_module(&bad_call, "bad_call")
        .unwrap_err();
    assert!(matches!(call_err, LlvmCodegenError::InvalidMirRef(_)));
}

#[test]
fn rejects_missing_intrinsic_args_without_panicking() {
    let make_call_prog = |name: &str, args: Vec<Operand>, dest_type: MirType| MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![MirType::Void, MirType::Int, dest_type],
        functions: vec![MirFunction {
            id: 0,
            name: "bad_intrinsic".to_string(),
            kind: FuncKind::Normal,
            params: vec![],
            return_type: 0,
            locals: vec![LocalDecl::temp(0, 0), LocalDecl::temp(1, 2)],
            blocks: vec![
                BasicBlock {
                    id: 0,
                    statements: vec![],
                    terminator: Terminator::Call {
                        callee: Callee::Intrinsic {
                            name: name.to_string(),
                        },
                        args,
                        dest: Lvalue::local(1),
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
        ..Default::default()
    };

    for intrinsic in [
        "Array.push",
        "Array.sort_by",
        "Map.get",
        "Map.insert",
        "String.eq",
        "String.find",
        "RefInit",
        "SharedRefShare",
        "ArenaReset",
        "ProtoSetField",
        "StdMath.min",
        "StdFs.write_file",
        "StdOs.get_env",
        "StdTime.sleep",
        "StdUtf8.sub",
        "StdTesting.fail",
    ] {
        let prog = make_call_prog(intrinsic, vec![], MirType::Int);
        let err = TextLlvmEmitter::default()
            .emit_module(&prog, "bad_intrinsic")
            .unwrap_err();
        assert!(
            matches!(err, LlvmCodegenError::InvalidMirRef(_)),
            "expected InvalidMirRef for {intrinsic}, got {err:?}"
        );
    }

    let odd_map = make_call_prog(
        "Map.init",
        vec![Operand::Const {
            value: ConstValue::Int { value: 1 },
            type_id: 1,
        }],
        MirType::Map { key: 1, value: 1 },
    );
    let odd_err = TextLlvmEmitter::default()
        .emit_module(&odd_map, "odd_map")
        .unwrap_err();
    assert!(matches!(odd_err, LlvmCodegenError::InvalidMirRef(_)));
}
