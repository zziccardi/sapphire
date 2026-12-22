use sapphire_mir::{
    BasicBlock, ConstValue, FuncKind, LocalDecl, Lvalue, MirFunction, MirProgram, MirSpan, MirType,
    Operand, Rvalue, Statement, Terminator, MIR_SCHEMA_VERSION,
};

use crate::emitter::{IrEmitter, TextLlvmEmitter};
use crate::error::LlvmCodegenError;

#[test]
fn emits_json_test_harness_for_all_scalar_types_and_entry_main() {
    let test_int = MirFunction {
        id: 0,
        name: "test_answer".to_string(),
        kind: FuncKind::Test,
        params: vec![],
        return_type: 0,
        locals: vec![LocalDecl::temp(0, 0)],
        blocks: vec![BasicBlock {
            id: 0,
            statements: vec![Statement::Assign {
                lvalue: Lvalue::local(0),
                rvalue: Rvalue::Use {
                    operand: Operand::Const {
                        value: ConstValue::Int { value: 42 },
                        type_id: 0,
                    },
                },
                span: MirSpan::default(),
            }],
            terminator: Terminator::Return,
        }],
        span: MirSpan::default(),
    };
    let test_float = MirFunction {
        id: 1,
        name: "test_ratio".to_string(),
        kind: FuncKind::Test,
        params: vec![],
        return_type: 2,
        locals: vec![LocalDecl::temp(0, 2)],
        blocks: vec![BasicBlock {
            id: 0,
            statements: vec![Statement::Assign {
                lvalue: Lvalue::local(0),
                rvalue: Rvalue::Use {
                    operand: Operand::Const {
                        value: ConstValue::Float { value: 2.5 },
                        type_id: 2,
                    },
                },
                span: MirSpan::default(),
            }],
            terminator: Terminator::Return,
        }],
        span: MirSpan::default(),
    };
    let test_bool = MirFunction {
        id: 2,
        name: "test_ok".to_string(),
        kind: FuncKind::Test,
        params: vec![],
        return_type: 3,
        locals: vec![LocalDecl::temp(0, 3)],
        blocks: vec![BasicBlock {
            id: 0,
            statements: vec![Statement::Assign {
                lvalue: Lvalue::local(0),
                rvalue: Rvalue::Use {
                    operand: Operand::Const {
                        value: ConstValue::Bool { value: true },
                        type_id: 3,
                    },
                },
                span: MirSpan::default(),
            }],
            terminator: Terminator::Return,
        }],
        span: MirSpan::default(),
    };
    let test_void = MirFunction {
        id: 3,
        name: "test_void".to_string(),
        kind: FuncKind::Test,
        params: vec![],
        return_type: 1,
        locals: vec![LocalDecl::temp(0, 1)],
        blocks: vec![BasicBlock {
            id: 0,
            statements: vec![],
            terminator: Terminator::Return,
        }],
        span: MirSpan::default(),
    };
    let main_int = MirFunction {
        id: 4,
        name: "main".to_string(),
        kind: FuncKind::Normal,
        params: vec![],
        return_type: 0,
        locals: vec![LocalDecl::temp(0, 0)],
        blocks: vec![BasicBlock {
            id: 0,
            statements: vec![Statement::Assign {
                lvalue: Lvalue::local(0),
                rvalue: Rvalue::Use {
                    operand: Operand::Const {
                        value: ConstValue::Int { value: 0 },
                        type_id: 0,
                    },
                },
                span: MirSpan::default(),
            }],
            terminator: Terminator::Return,
        }],
        span: MirSpan::default(),
    };

    let program = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![MirType::Int, MirType::Void, MirType::Float, MirType::Bool],
        type_defs: vec![],
        globals: vec![],
        init_globals: None,
        functions: vec![test_int, test_float, test_bool, test_void, main_int],
        entry_point: Some(4),
    };

    let test_ir = TextLlvmEmitter {
        target_triple: None,
        emit_test_harness: true,
    }
    .emit_module(&program, "harness_test")
    .expect("emit test harness");
    assert!(test_ir.contains("define i32 @main(i32 %argc, ptr %argv)"));
    assert!(test_ir.contains("call i64 @sp_f_0_test_answer()"));
    assert!(test_ir.contains("call double @sp_f_1_test_ratio()"));
    assert!(test_ir.contains("call i1 @sp_f_2_test_ok()"));
    assert!(test_ir.contains("call void @sp_f_3_test_void()"));
    assert!(test_ir.contains("call i32 @strcmp(ptr %filter"));

    let app_ir = TextLlvmEmitter {
        target_triple: None,
        emit_test_harness: false,
    }
    .emit_module(&program, "app_test")
    .expect("emit entry main");
    assert!(app_ir.contains("define i32 @main()"));
    assert!(app_ir.contains("%ret64 = call i64 @sp_f_4_main()"));
    assert!(app_ir.contains("%ret32 = trunc i64 %ret64 to i32"));
}

#[test]
fn rejects_unsupported_entry_and_test_return_types() {
    let bad_entry = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![MirType::Float],
        type_defs: vec![],
        globals: vec![],
        init_globals: None,
        functions: vec![MirFunction {
            id: 0,
            name: "main".to_string(),
            kind: FuncKind::Normal,
            params: vec![],
            return_type: 0,
            locals: vec![LocalDecl::temp(0, 0)],
            blocks: vec![BasicBlock {
                id: 0,
                statements: vec![Statement::Assign {
                    lvalue: Lvalue::local(0),
                    rvalue: Rvalue::Use {
                        operand: Operand::Const {
                            value: ConstValue::Float { value: 1.0 },
                            type_id: 0,
                        },
                    },
                    span: MirSpan::default(),
                }],
                terminator: Terminator::Return,
            }],
            span: MirSpan::default(),
        }],
        entry_point: Some(0),
    };
    let entry_err = TextLlvmEmitter::default()
        .emit_module(&bad_entry, "bad_entry")
        .unwrap_err();
    assert!(matches!(
        entry_err,
        LlvmCodegenError::UnsupportedConstruct(_)
    ));

    let bad_test = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![MirType::Int, MirType::MultiReturn { types: vec![0, 0] }],
        type_defs: vec![],
        globals: vec![],
        init_globals: None,
        functions: vec![MirFunction {
            id: 0,
            name: "test_pair".to_string(),
            kind: FuncKind::Test,
            params: vec![],
            return_type: 1,
            locals: vec![LocalDecl::temp(0, 1)],
            blocks: vec![BasicBlock {
                id: 0,
                statements: vec![],
                terminator: Terminator::Return,
            }],
            span: MirSpan::default(),
        }],
        entry_point: None,
    };
    let test_err = TextLlvmEmitter {
        target_triple: None,
        emit_test_harness: true,
    }
    .emit_module(&bad_test, "bad_test")
    .unwrap_err();
    assert!(matches!(
        test_err,
        LlvmCodegenError::UnsupportedConstruct(_)
    ));
}
