use sapphire_mir::{
    BasicBlock, ConstValue, FuncKind, LocalDecl, Lvalue, MirFunction, MirProgram, MirSpan, MirType,
    Operand, Rvalue, Statement, Terminator, TypeId, MIR_SCHEMA_VERSION,
};

use crate::emitter::{IrEmitter, TextLlvmEmitter};
use crate::error::LlvmCodegenError;

fn const_returning_fn(
    id: u32,
    name: &str,
    kind: FuncKind,
    return_type: TypeId,
    value: Option<ConstValue>,
) -> MirFunction {
    let statements = value.map_or_else(Vec::new, |const_val| {
        vec![Statement::Assign {
            lvalue: Lvalue::local(0),
            rvalue: Rvalue::Use {
                operand: Operand::Const {
                    value: const_val,
                    type_id: return_type,
                },
            },
            span: MirSpan::default(),
        }]
    });
    MirFunction {
        id,
        name: name.to_string(),
        kind,
        params: vec![],
        return_type,
        locals: vec![LocalDecl::temp(0, return_type)],
        blocks: vec![BasicBlock {
            id: 0,
            statements,
            terminator: Terminator::Return,
        }],
        span: MirSpan::default(),
    }
}

#[test]
fn emits_json_test_harness_for_all_scalar_types_and_entry_main() {
    let program = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![MirType::Int, MirType::Void, MirType::Float, MirType::Bool],
        functions: vec![
            const_returning_fn(
                0,
                "test_answer",
                FuncKind::Test,
                0,
                Some(ConstValue::Int { value: 42 }),
            ),
            const_returning_fn(
                1,
                "test_ratio",
                FuncKind::Test,
                2,
                Some(ConstValue::Float { value: 2.5 }),
            ),
            const_returning_fn(
                2,
                "test_ok",
                FuncKind::Test,
                3,
                Some(ConstValue::Bool { value: true }),
            ),
            const_returning_fn(3, "test_void", FuncKind::Test, 1, None),
            const_returning_fn(
                4,
                "main",
                FuncKind::Normal,
                0,
                Some(ConstValue::Int { value: 0 }),
            ),
        ],
        entry_point: Some(4),
        ..Default::default()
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
    assert!(app_ir.contains("define i32 @main(i32 %argc, ptr %argv)"));
    assert!(app_ir.contains("call void @sp_os_set_args(i32 %argc, ptr %argv)"));
    assert!(app_ir.contains("%ret64 = call i64 @sp_f_4_main()"));
    assert!(app_ir.contains("%ret32 = trunc i64 %ret64 to i32"));
}

#[test]
fn rejects_unsupported_entry_and_test_return_types() {
    let bad_entry = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![MirType::Float],
        functions: vec![const_returning_fn(
            0,
            "main",
            FuncKind::Normal,
            0,
            Some(ConstValue::Float { value: 1.0 }),
        )],
        entry_point: Some(0),
        ..Default::default()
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
        functions: vec![const_returning_fn(0, "test_pair", FuncKind::Test, 1, None)],
        ..Default::default()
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
