use super::*;
use crate::PassManager;
use sapphire_mir::{assert_valid_mir, BinOp, Callee, MirSpan, VerifyOptions};

fn make_counter_coro_fn() -> MirFunction {
    let span = MirSpan::empty();
    MirFunction {
        id: 0,
        name: "counter".to_string(),
        kind: FuncKind::Coroutine {
            yield_type: 0,
            state_def: None,
        },
        params: vec![1],
        return_type: 3,
        locals: vec![
            LocalDecl::temp(0, 3),
            LocalDecl::named(1, "start", 0, false),
            LocalDecl::named(2, "x", 0, true),
            LocalDecl::temp(3, 0),
        ],
        blocks: vec![
            BasicBlock {
                id: 0,
                statements: vec![Statement::Assign {
                    lvalue: Lvalue::local(2),
                    rvalue: Rvalue::Use {
                        operand: Operand::Copy {
                            lvalue: Lvalue::local(1),
                        },
                    },
                    span: span.clone(),
                }],
                terminator: Terminator::Yield {
                    value: Operand::Copy {
                        lvalue: Lvalue::local(2),
                    },
                    resume: 1,
                    span: span.clone(),
                },
            },
            BasicBlock {
                id: 1,
                statements: vec![
                    Statement::Assign {
                        lvalue: Lvalue::local(3),
                        rvalue: Rvalue::BinaryOp {
                            op: BinOp::Add,
                            lhs: Operand::Copy {
                                lvalue: Lvalue::local(2),
                            },
                            rhs: Operand::Const {
                                value: ConstValue::Int { value: 1 },
                                type_id: 0,
                            },
                        },
                        span: span.clone(),
                    },
                    Statement::Assign {
                        lvalue: Lvalue::local(2),
                        rvalue: Rvalue::Use {
                            operand: Operand::Copy {
                                lvalue: Lvalue::local(3),
                            },
                        },
                        span: span.clone(),
                    },
                ],
                terminator: Terminator::Yield {
                    value: Operand::Copy {
                        lvalue: Lvalue::local(2),
                    },
                    resume: 2,
                    span: span.clone(),
                },
            },
            BasicBlock {
                id: 2,
                statements: Vec::new(),
                terminator: Terminator::Return,
            },
        ],
        span,
    }
}

fn intrinsic_call_block(
    id: u32,
    name: &str,
    arg: Operand,
    dest_local: u32,
    next_block: u32,
) -> BasicBlock {
    BasicBlock {
        id,
        statements: Vec::new(),
        terminator: Terminator::Call {
            callee: Callee::Intrinsic {
                name: name.to_string(),
            },
            args: vec![arg],
            dest: Lvalue::local(dest_local),
            next_block,
            span: MirSpan::empty(),
        },
    }
}

fn make_coro_caller_fn() -> MirFunction {
    let span = MirSpan::empty();
    MirFunction {
        id: 1,
        name: "main".to_string(),
        kind: FuncKind::Normal,
        params: Vec::new(),
        return_type: 0,
        locals: vec![
            LocalDecl::temp(0, 0),
            LocalDecl::named(1, "co", 3, true),
            LocalDecl::temp(2, 4),
            LocalDecl::temp(3, 1),
            LocalDecl::temp(4, 2),
        ],
        blocks: vec![
            BasicBlock {
                id: 0,
                statements: Vec::new(),
                terminator: Terminator::Call {
                    callee: Callee::Direct { func_id: 0 },
                    args: vec![Operand::Const {
                        value: ConstValue::Int { value: 10 },
                        type_id: 0,
                    }],
                    dest: Lvalue::local(1),
                    next_block: 1,
                    span: span.clone(),
                },
            },
            intrinsic_call_block(
                1,
                "Coroutine.step",
                Operand::BorrowVar {
                    lvalue: Lvalue::local(1),
                },
                2,
                2,
            ),
            intrinsic_call_block(
                2,
                "Coroutine.is_done",
                Operand::Borrow {
                    lvalue: Lvalue::local(1),
                },
                3,
                3,
            ),
            intrinsic_call_block(
                3,
                "Coroutine.reset",
                Operand::BorrowVar {
                    lvalue: Lvalue::local(1),
                },
                4,
                4,
            ),
            BasicBlock {
                id: 4,
                statements: vec![Statement::Assign {
                    lvalue: Lvalue::local(0),
                    rvalue: Rvalue::Use {
                        operand: Operand::Const {
                            value: ConstValue::Int { value: 0 },
                            type_id: 0,
                        },
                    },
                    span,
                }],
                terminator: Terminator::Return,
            },
        ],
        span: MirSpan::empty(),
    }
}

fn make_two_yield_program() -> MirProgram {
    MirProgram {
        types: vec![
            MirType::Int,
            MirType::Bool,
            MirType::Void,
            MirType::Coroutine {
                coroutine_id: 0,
                yield_type: 0,
            },
            MirType::Optional { inner: 0 },
        ],
        functions: vec![make_counter_coro_fn(), make_coro_caller_fn()],
        entry_point: Some(1),
        ..Default::default()
    }
}

#[test]
fn coroutine_transform_lowers_yields_and_intrinsics_to_valid_mir() {
    let mut program = make_two_yield_program();
    let pipeline = PassManager::standard_pipeline();
    pipeline
        .run_all(&mut program)
        .expect("standard pipeline should succeed on coroutine program");

    assert_valid_mir(
        &program,
        VerifyOptions {
            post_trait_lowering: true,
            post_coroutine_transform: true,
        },
    )
    .expect("post-coroutine MIR should verify");

    assert!(
        !program
            .types
            .iter()
            .any(|ty| matches!(ty, MirType::Coroutine { .. })),
        "all MirType::Coroutine entries must be lowered"
    );
    assert!(program
        .functions
        .iter()
        .any(|f| f.name == "__coro_step_counter"));
    assert!(program
        .functions
        .iter()
        .any(|f| f.name == "__coro_is_done_counter"));
    assert!(program
        .functions
        .iter()
        .any(|f| f.name == "__coro_reset_counter"));
    assert!(program
        .type_defs
        .iter()
        .any(|td| td.name == "__CoroState_counter"));
    assert!(program
        .type_defs
        .iter()
        .any(|td| td.name.starts_with("__CoroUnion_")));
}

#[test]
fn liveness_excludes_intra_step_temporaries_from_frame() {
    let program = make_two_yield_program();
    let liveness = analyze_coroutine_liveness(&program.functions[0]);
    assert!(liveness.live_across_yield.contains(&2));
    assert!(!liveness.live_across_yield.contains(&3));
}

#[test]
fn reset_clears_direct_scalars_and_rejects_live_borrow_across_yield() {
    let mut program = make_two_yield_program();
    PassManager::standard_pipeline()
        .run_all(&mut program)
        .unwrap();
    let reset_fn = program
        .functions
        .iter()
        .find(|f| f.name == "__coro_reset_counter")
        .unwrap();
    // DirectScalar `x` (field 2) must be reset to 0 alongside `__state` (field 0).
    let zero_writes = reset_fn.blocks[0]
        .statements
        .iter()
        .filter(|s| matches!(s, Statement::Assign { .. }))
        .count();
    assert!(
        zero_writes >= 2,
        "expected __coro_reset to zero both DirectScalar fields and __state"
    );

    // Non-param Borrow local live across yield must be rejected.
    let mut bad = make_two_yield_program();
    let borrow_int_tid = u32::try_from(bad.types.len()).unwrap();
    bad.types.push(MirType::Borrow {
        inner: 0,
        mutable: false,
    });
    bad.functions[0]
        .locals
        .push(LocalDecl::named(4, "b", borrow_int_tid, false));
    bad.functions[0].blocks[0]
        .statements
        .push(Statement::Assign {
            lvalue: Lvalue::local(4),
            rvalue: Rvalue::Use {
                operand: Operand::Borrow {
                    lvalue: Lvalue::local(2),
                },
            },
            span: MirSpan::empty(),
        });
    bad.functions[0].blocks[1]
        .statements
        .push(Statement::Assign {
            lvalue: Lvalue::local(3),
            rvalue: Rvalue::Use {
                operand: Operand::Copy {
                    lvalue: Lvalue {
                        local: 4,
                        projections: vec![sapphire_mir::Projection::Deref],
                        global_id: None,
                    },
                },
            },
            span: MirSpan::empty(),
        });
    let err = CoroutineTransformPass
        .run(&mut bad)
        .expect_err("live Borrow local across yield must be rejected");
    assert!(err
        .errors
        .iter()
        .any(|e| e.contains("Borrow type live across yield")));
}
