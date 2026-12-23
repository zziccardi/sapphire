//! Colocated LLVM codegen tests for Phase 5B `Ref<T>`, `SharedRef<T>`, and `WeakRef<T>`.

use sapphire_mir::{
    BasicBlock, Callee, ConstValue, FuncKind, LocalDecl, Lvalue, MirFunction, MirProgram, MirSpan,
    MirType, Operand, Projection, Rvalue, Statement, Terminator,
};

use crate::{IrEmitter, TextLlvmEmitter};

fn build_refs_program() -> MirProgram {
    // 0: Int, 1: Ref<Int>, 2: SharedRef<Int>, 3: WeakRef<Int>,
    // 4: Optional<SharedRef<Int>>, 5: Borrow(2), 6: Borrow(3)
    MirProgram {
        types: vec![
            MirType::Int,
            MirType::Ref { inner: 0 },
            MirType::SharedRef { inner: 0 },
            MirType::WeakRef { inner: 0 },
            MirType::Optional { inner: 2 },
            MirType::Borrow {
                inner: 2,
                mutable: false,
            },
            MirType::Borrow {
                inner: 3,
                mutable: false,
            },
        ],
        functions: vec![MirFunction {
            id: 0,
            name: "refs_demo".to_string(),
            kind: FuncKind::Normal,
            params: Vec::new(),
            return_type: 0,
            locals: vec![
                LocalDecl::temp(0, 0),
                LocalDecl::temp(1, 1),
                LocalDecl::temp(2, 1),
                LocalDecl::temp(3, 2),
                LocalDecl::temp(4, 2),
                LocalDecl::temp(5, 3),
                LocalDecl::temp(6, 4),
            ],
            blocks: build_refs_blocks(),
            span: MirSpan::empty(),
        }],
        ..MirProgram::default()
    }
}

fn intrinsic_block(
    id: u32,
    statements: Vec<Statement>,
    name: &str,
    args: Vec<Operand>,
    dest_local: u32,
) -> BasicBlock {
    BasicBlock {
        id,
        statements,
        terminator: Terminator::Call {
            callee: Callee::Intrinsic {
                name: name.to_string(),
            },
            args,
            dest: Lvalue::local(dest_local),
            next_block: id + 1,
            span: MirSpan::empty(),
        },
    }
}

fn build_refs_blocks() -> Vec<BasicBlock> {
    vec![
        intrinsic_block(
            0,
            Vec::new(),
            "RefInit",
            vec![Operand::Const {
                value: ConstValue::Int { value: 21 },
                type_id: 0,
            }],
            1,
        ),
        intrinsic_block(
            1,
            vec![Statement::Assign {
                lvalue: Lvalue::local(2),
                rvalue: Rvalue::ExplicitCopy {
                    lvalue: Lvalue::local(1),
                },
                span: MirSpan::empty(),
            }],
            "SharedRefInit",
            vec![Operand::Move {
                lvalue: Lvalue::local(1),
            }],
            3,
        ),
        intrinsic_block(
            2,
            Vec::new(),
            "SharedRefShare",
            vec![Operand::Borrow {
                lvalue: Lvalue::local(3),
            }],
            4,
        ),
        intrinsic_block(
            3,
            Vec::new(),
            "SharedRefDowngrade",
            vec![Operand::Borrow {
                lvalue: Lvalue::local(3),
            }],
            5,
        ),
        intrinsic_block(
            4,
            Vec::new(),
            "WeakRefUpgrade",
            vec![Operand::Borrow {
                lvalue: Lvalue::local(5),
            }],
            6,
        ),
        build_refs_exit_block(),
    ]
}

fn build_refs_exit_block() -> BasicBlock {
    BasicBlock {
        id: 5,
        statements: vec![
            Statement::Assign {
                lvalue: Lvalue::local(0),
                rvalue: Rvalue::Use {
                    operand: Operand::Copy {
                        lvalue: Lvalue {
                            local: 4,
                            projections: vec![Projection::Deref],
                            global_id: None,
                        },
                    },
                },
                span: MirSpan::empty(),
            },
            Statement::Drop {
                lvalue: Lvalue::local(5),
                flag: None,
                span: MirSpan::empty(),
            },
            Statement::Drop {
                lvalue: Lvalue::local(4),
                flag: None,
                span: MirSpan::empty(),
            },
            Statement::Drop {
                lvalue: Lvalue::local(2),
                flag: None,
                span: MirSpan::empty(),
            },
        ],
        terminator: Terminator::Return,
    }
}

#[test]
fn emits_ref_shared_weak_intrinsics_deref_copy_and_drops() {
    let program = build_refs_program();
    let ir = TextLlvmEmitter::default()
        .emit_module(&program, "refs_unit")
        .expect("refs module should emit");

    assert!(ir.contains("call ptr @sp_ref_init("));
    assert!(ir.contains("call ptr @sp_ref_copy("));
    assert!(ir.contains("call ptr @sp_shared_from_ref("));
    assert!(ir.contains("call ptr @sp_shared_retain("));
    assert!(ir.contains("call ptr @sp_shared_downgrade("));
    assert!(ir.contains("call ptr @sp_weak_upgrade("));
    assert!(ir.contains("call ptr @sp_shared_data("));
    assert!(ir.contains("call void @sp_ref_drop("));
    assert!(ir.contains("call void @sp_shared_release("));
    assert!(ir.contains("call void @sp_weak_release("));
}
