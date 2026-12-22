use sapphire_mir::{
    AggregateKind, BasicBlock, BinOp, Callee, ConstValue, FuncKind, LocalDecl, Lvalue, MirFunction,
    MirGlobal, MirProgram, MirSpan, MirType, Operand, Projection, Rvalue, Statement, SwitchTarget,
    Terminator, MIR_SCHEMA_VERSION,
};

use crate::emitter::{IrEmitter, TextLlvmEmitter};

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
            LocalDecl {
                id: 0,
                name: None,
                type_id: 3,
                mutable: true,
                is_borrowed_local: false,
                needs_drop: false,
                span: MirSpan::default(),
            },
            LocalDecl {
                id: 1,
                name: Some("a".to_string()),
                type_id: 0,
                mutable: false,
                is_borrowed_local: false,
                needs_drop: false,
                span: MirSpan::default(),
            },
            LocalDecl {
                id: 2,
                name: Some("b".to_string()),
                type_id: 1,
                mutable: false,
                is_borrowed_local: false,
                needs_drop: false,
                span: MirSpan::default(),
            },
            LocalDecl {
                id: 3,
                name: None,
                type_id: 0,
                mutable: true,
                is_borrowed_local: false,
                needs_drop: false,
                span: MirSpan::default(),
            },
            LocalDecl {
                id: 4,
                name: None,
                type_id: 0,
                mutable: true,
                is_borrowed_local: false,
                needs_drop: false,
                span: MirSpan::default(),
            },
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
                name: None,
                type_id: 3,
                mutable: true,
                is_borrowed_local: false,
                needs_drop: false,
                span: MirSpan::default(),
            },
        ],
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

    let prog = MirProgram {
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
        .emit_module(&prog, "codegen_demo")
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
