use sapphire_mir::{
    BasicBlock, Callee, ConstValue, EnumVariantDef, FuncKind, LocalDecl, Lvalue, MirFunction,
    MirGlobal, MirProgram, MirSpan, MirType, MirTypeDef, Operand, Rvalue, Statement, Terminator,
    TypeDefKind,
};

use crate::{IrEmitter, TextLlvmEmitter};

fn build_string_test_blocks(str_type: u32, enum_type: u32) -> Vec<BasicBlock> {
    vec![
        BasicBlock {
            id: 0,
            statements: vec![
                Statement::Assign {
                    lvalue: Lvalue::local(1),
                    rvalue: Rvalue::Use {
                        operand: Operand::Const {
                            value: ConstValue::EnumVariant {
                                def_id: 0,
                                variant: "Red".to_string(),
                            },
                            type_id: enum_type,
                        },
                    },
                    span: MirSpan::empty(),
                },
                Statement::Assign {
                    lvalue: Lvalue::local(2),
                    rvalue: Rvalue::Cast {
                        operand: Operand::Copy {
                            lvalue: Lvalue::local(1),
                        },
                        target_type: str_type,
                    },
                    span: MirSpan::empty(),
                },
            ],
            terminator: Terminator::Call {
                callee: Callee::Intrinsic {
                    name: "StringConcat".to_string(),
                },
                args: vec![
                    Operand::Borrow {
                        lvalue: Lvalue::global(0),
                    },
                    Operand::Borrow {
                        lvalue: Lvalue::local(2),
                    },
                ],
                dest: Lvalue::local(0),
                next_block: 1,
                span: MirSpan::empty(),
            },
        },
        BasicBlock {
            id: 1,
            statements: vec![Statement::Drop {
                lvalue: Lvalue::local(2),
                flag: None,
                span: MirSpan::empty(),
            }],
            terminator: Terminator::Return,
        },
    ]
}

fn build_string_concat_and_enum_program() -> MirProgram {
    let (str_type, enum_type, int_type) = (0, 1, 2);
    MirProgram {
        types: vec![MirType::String, MirType::Enum { def_id: 0 }, MirType::Int],
        type_defs: vec![MirTypeDef {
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
        }],
        globals: vec![MirGlobal {
            id: 0,
            name: "PREFIX".to_string(),
            type_id: str_type,
            mutable: false,
            initializer: Some(ConstValue::String {
                value: "hi:".to_string(),
            }),
            span: MirSpan::empty(),
        }],
        functions: vec![MirFunction {
            id: 0,
            name: "test_str".to_string(),
            kind: FuncKind::Test,
            params: Vec::new(),
            return_type: str_type,
            locals: vec![
                LocalDecl::temp(0, str_type),
                LocalDecl::temp(1, enum_type),
                LocalDecl::temp(2, str_type),
                LocalDecl::temp(3, int_type),
            ],
            blocks: build_string_test_blocks(str_type, enum_type),
            span: MirSpan::empty(),
        }],
        ..Default::default()
    }
}

#[test]
fn emits_static_sp_string_literals_concat_enum_cast_release_and_json_harness() {
    let program = build_string_concat_and_enum_program();
    let emitter = TextLlvmEmitter {
        target_triple: None,
        emit_test_harness: true,
    };
    let ir = emitter.emit_module(&program, "strings.smir.json").unwrap();
    assert!(ir.contains("private unnamed_addr constant { i64, i64, [4 x i8] } { i64 0, i64 3, [4 x i8] c\"hi:\\00\" }, align 8"));
    assert!(ir.contains("private unnamed_addr constant { i64, i64, [4 x i8] } { i64 0, i64 3, [4 x i8] c\"red\\00\" }, align 8"));
    assert!(ir.contains("call ptr @sp_string_retain(ptr"));
    assert!(ir.contains("call ptr @sp_string_concat(ptr"));
    assert!(ir.contains("call void @sp_string_release(ptr"));
    assert!(ir.contains("call void @sp_test_print_json_string(ptr"));
}
