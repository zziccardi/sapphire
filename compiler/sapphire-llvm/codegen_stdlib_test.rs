use sapphire_mir::{
    BasicBlock, Callee, ConstValue, FuncKind, LocalDecl, Lvalue, MirFunction, MirProgram, MirSpan,
    MirType, Operand, Statement, Terminator,
};

use crate::{IrEmitter, TextLlvmEmitter};

fn build_stdlib_program() -> MirProgram {
    // 0: Int, 1: Float, 2: Bool, 3: String, 4: Void, 5: Optional<Float>,
    // 6: Optional<Int>, 7: Optional<String>, 8: Array<String>
    MirProgram {
        types: vec![
            MirType::Int,
            MirType::Float,
            MirType::Bool,
            MirType::String,
            MirType::Void,
            MirType::Optional { inner: 1 },
            MirType::Optional { inner: 0 },
            MirType::Optional { inner: 3 },
            MirType::Array { elem: 3 },
        ],
        functions: vec![MirFunction {
            id: 0,
            name: "test_stdlib_ir".to_string(),
            kind: FuncKind::Test,
            params: Vec::new(),
            return_type: 0,
            locals: vec![
                LocalDecl::temp(0, 0),
                LocalDecl::temp(1, 5),
                LocalDecl::temp(2, 6),
                LocalDecl::temp(3, 7),
                LocalDecl::temp(4, 8),
                LocalDecl::temp(5, 1),
                LocalDecl::temp(6, 3),
                LocalDecl::temp(7, 4),
            ],
            blocks: build_stdlib_blocks(),
            span: MirSpan::empty(),
        }],
        ..Default::default()
    }
}

fn call_block(id: u32, name: &str, args: Vec<Operand>, dest: u32, next_block: u32) -> BasicBlock {
    BasicBlock {
        id,
        statements: Vec::new(),
        terminator: Terminator::Call {
            callee: Callee::Intrinsic {
                name: name.to_string(),
            },
            args,
            dest: Lvalue::local(dest),
            next_block,
            span: MirSpan::empty(),
        },
    }
}

fn build_stdlib_blocks() -> Vec<BasicBlock> {
    let mut entry = call_block(
        0,
        "StdMath.sqrt",
        vec![Operand::Const {
            value: ConstValue::Float { value: 16.0 },
            type_id: 1,
        }],
        1,
        1,
    );
    entry.statements.push(Statement::Assign {
        lvalue: Lvalue::local(6),
        rvalue: sapphire_mir::Rvalue::Use {
            operand: Operand::Const {
                value: ConstValue::String {
                    value: "path".to_string(),
                },
                type_id: 3,
            },
        },
        span: MirSpan::empty(),
    });
    vec![
        entry,
        call_block(
            1,
            "StdFs.read_file",
            vec![Operand::Borrow {
                lvalue: Lvalue::local(6),
            }],
            3,
            2,
        ),
        call_block(2, "StdOs.args", Vec::new(), 4, 3),
        call_block(3, "StdTime.now", Vec::new(), 5, 4),
        call_block(
            4,
            "StdUtf8.size",
            vec![Operand::Borrow {
                lvalue: Lvalue::local(6),
            }],
            2,
            5,
        ),
        call_block(
            5,
            "StdMath.ceil",
            vec![Operand::Copy {
                lvalue: Lvalue::local(5),
            }],
            0,
            6,
        ),
        BasicBlock {
            id: 6,
            statements: Vec::new(),
            terminator: Terminator::Return,
        },
    ]
}

#[test]
fn emits_stdlib_runtime_calls_across_math_fs_os_time_and_utf8() {
    let program = build_stdlib_program();
    let emitter = TextLlvmEmitter {
        target_triple: None,
        emit_test_harness: true,
    };
    let ir = emitter.emit_module(&program, "stdlib.smir.json").unwrap();
    assert!(ir.contains("call void @sp_os_set_args(i32 %argc, ptr %argv)"));
    assert!(ir.contains("call i1 @sp_math_sqrt("));
    assert!(ir.contains("call ptr @sp_fs_read_file("));
    assert!(ir.contains("call ptr @sp_os_args()"));
    assert!(ir.contains("call double @sp_time_now()"));
    assert!(ir.contains("call i1 @sp_utf8_size("));
    assert!(ir.contains("call i64 @sp_math_ceil("));
}
