use sapphire_mir::{
    AggregateKind, BasicBlock, ConstValue, FuncKind, LocalDecl, Lvalue, MirFunction, MirGlobal,
    MirProgram, MirSpan, MirType, Operand, Projection, Rvalue, Statement, SwitchTarget, Terminator,
    MIR_SCHEMA_VERSION,
};

use crate::emitter::{IrEmitter, TextLlvmEmitter};

fn assign(lvalue: Lvalue, rvalue: Rvalue) -> Statement {
    Statement::Assign {
        lvalue,
        rvalue,
        span: MirSpan::default(),
    }
}

fn build_optional_unwrap_blocks() -> Vec<BasicBlock> {
    vec![
        BasicBlock {
            id: 0,
            statements: vec![
                assign(
                    Lvalue::local(4),
                    Rvalue::Aggregate {
                        aggregate_kind: AggregateKind::Optional { inner_type: 0 },
                        fields: vec![Operand::Const {
                            value: ConstValue::Int { value: 9 },
                            type_id: 0,
                        }],
                    },
                ),
                assign(
                    Lvalue::local(2),
                    Rvalue::Tag {
                        lvalue: Lvalue::local(1),
                    },
                ),
                assign(
                    Lvalue::local(3),
                    Rvalue::Tag {
                        lvalue: Lvalue {
                            local: 1,
                            projections: vec![Projection::UnwrapOptional],
                            global_id: None,
                        },
                    },
                ),
            ],
            terminator: Terminator::Switch {
                value: Operand::Copy {
                    lvalue: Lvalue::local(2),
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
            statements: vec![assign(
                Lvalue::local(0),
                Rvalue::Use {
                    operand: Operand::Copy {
                        lvalue: Lvalue {
                            local: 1,
                            projections: vec![
                                Projection::UnwrapOptional,
                                Projection::UnwrapOptional,
                            ],
                            global_id: None,
                        },
                    },
                },
            )],
            terminator: Terminator::Return,
        },
        BasicBlock {
            id: 2,
            statements: vec![assign(
                Lvalue::local(0),
                Rvalue::Use {
                    operand: Operand::Const {
                        value: ConstValue::Int { value: -1 },
                        type_id: 0,
                    },
                },
            )],
            terminator: Terminator::Return,
        },
    ]
}

fn build_optional_unwrap_fn() -> MirFunction {
    MirFunction {
        id: 0,
        name: "unwrap_nested".to_string(),
        kind: FuncKind::Normal,
        params: vec![1],
        return_type: 0,
        locals: vec![
            LocalDecl::temp(0, 0),
            LocalDecl::named(1, "nested", 3, false),
            LocalDecl::temp(2, 0),
            LocalDecl::temp(3, 1),
            LocalDecl::temp(4, 2),
        ],
        blocks: build_optional_unwrap_blocks(),
        span: MirSpan::default(),
    }
}

#[test]
fn emits_optional_nested_tag_unwrap_and_none_global() {
    let program = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![
            MirType::Int,
            MirType::Bool,
            MirType::Optional { inner: 0 },
            MirType::Optional { inner: 2 },
        ],
        globals: vec![MirGlobal {
            id: 0,
            name: "EMPTY_OPT".to_string(),
            type_id: 2,
            mutable: false,
            initializer: Some(ConstValue::None),
            span: MirSpan::default(),
        }],
        functions: vec![build_optional_unwrap_fn()],
        ..Default::default()
    };

    let ir = TextLlvmEmitter::default()
        .emit_module(&program, "opt_demo")
        .expect("emit module");
    for expected in [
        "@sp_g_0_EMPTY_OPT = internal constant { i8, i64 } zeroinitializer",
        "getelementptr inbounds { i8, i64 }, ptr %loc_4, i32 0, i32 0",
        "store i8 1, ptr",
        "getelementptr inbounds { i8, { i8, i64 } }, ptr %loc_1, i32 0, i32 0",
        "zext i8",
        "icmp ne i8",
        "getelementptr inbounds { i8, { i8, i64 } }, ptr %loc_1, i32 0, i32 1",
        "getelementptr inbounds { i8, i64 }, ptr %opt_val_ptr_",
    ] {
        assert!(ir.contains(expected), "missing `{expected}` in:\n{ir}");
    }
}
