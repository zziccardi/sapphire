use sapphire_mir::{
    BasicBlock, ConstValue, FuncKind, LocalDecl, Lvalue, MirFunction, MirProgram, MirSpan, MirType,
    Operand, Rvalue, Statement, Terminator, MIR_SCHEMA_VERSION,
};

use crate::emitter::{IrEmitter, TextLlvmEmitter};

#[test]
fn emits_json_test_harness_and_entry_main() {
    let t_int = MirFunction {
        id: 0,
        name: "test_answer".to_string(),
        kind: FuncKind::Test,
        params: vec![],
        return_type: 0,
        locals: vec![LocalDecl {
            id: 0,
            name: None,
            type_id: 0,
            mutable: true,
            is_borrowed_local: false,
            needs_drop: false,
            span: MirSpan::default(),
        }],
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
    let main_fn = MirFunction {
        id: 1,
        name: "main".to_string(),
        kind: FuncKind::Normal,
        params: vec![],
        return_type: 1,
        locals: vec![LocalDecl {
            id: 0,
            name: None,
            type_id: 1,
            mutable: true,
            is_borrowed_local: false,
            needs_drop: false,
            span: MirSpan::default(),
        }],
        blocks: vec![BasicBlock {
            id: 0,
            statements: vec![],
            terminator: Terminator::Return,
        }],
        span: MirSpan::default(),
    };

    let prog = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![MirType::Int, MirType::Void],
        type_defs: vec![],
        globals: vec![],
        init_globals: None,
        functions: vec![t_int, main_fn],
        entry_point: Some(1),
    };

    let test_ir = TextLlvmEmitter {
        target_triple: None,
        emit_test_harness: true,
    }
    .emit_module(&prog, "harness_test")
    .expect("emit test harness");
    assert!(test_ir.contains("define i32 @main(i32 %argc, ptr %argv)"));
    assert!(test_ir.contains("call i64 @sp_f_0_test_answer()"));
    assert!(test_ir.contains("call i32 @strcmp(ptr %filter"));

    let app_ir = TextLlvmEmitter {
        target_triple: None,
        emit_test_harness: false,
    }
    .emit_module(&prog, "app_test")
    .expect("emit entry main");
    assert!(app_ir.contains("define i32 @main()"));
    assert!(app_ir.contains("call void @sp_f_1_main()"));
}
