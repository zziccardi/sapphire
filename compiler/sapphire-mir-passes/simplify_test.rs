use sapphire_mir::{
    assert_valid_mir, BasicBlock, ConstValue, FuncKind, LocalDecl, Lvalue, MirFunction, MirProgram,
    MirSpan, MirType, Operand, Rvalue, Statement, SwitchTarget, Terminator, VerifyOptions,
};

use super::MirSimplifyPass;
use crate::MirPass;

#[test]
fn strips_noops_threads_empty_gotos_and_prunes_unreachable_blocks() {
    let mut program = MirProgram {
        types: vec![MirType::Int, MirType::Bool],
        functions: vec![MirFunction {
            id: 0,
            name: "simplify_me".to_string(),
            kind: FuncKind::Normal,
            params: vec![1],
            return_type: 0,
            locals: vec![LocalDecl::temp(0, 0), LocalDecl::named(1, "flag", 1, false)],
            blocks: vec![
                BasicBlock {
                    id: 0,
                    statements: vec![Statement::NoOp],
                    terminator: Terminator::Switch {
                        value: Operand::Copy {
                            lvalue: Lvalue::local(1),
                        },
                        targets: vec![SwitchTarget {
                            value: 1,
                            target: 1,
                        }],
                        otherwise: 3,
                    },
                },
                // Empty trampoline -> bb2 -> bb3
                BasicBlock {
                    id: 1,
                    statements: vec![Statement::NoOp],
                    terminator: Terminator::Goto { target: 2 },
                },
                BasicBlock {
                    id: 2,
                    statements: Vec::new(),
                    terminator: Terminator::Goto { target: 3 },
                },
                BasicBlock {
                    id: 3,
                    statements: vec![
                        Statement::NoOp,
                        Statement::Assign {
                            lvalue: Lvalue::local(0),
                            rvalue: Rvalue::Use {
                                operand: Operand::Const {
                                    value: ConstValue::Int { value: 42 },
                                    type_id: 0,
                                },
                            },
                            span: MirSpan::empty(),
                        },
                    ],
                    terminator: Terminator::Return,
                },
                // Dead unreachable block
                BasicBlock {
                    id: 4,
                    statements: Vec::new(),
                    terminator: Terminator::Unreachable,
                },
            ],
            span: MirSpan::empty(),
        }],
        ..Default::default()
    };

    MirSimplifyPass.run(&mut program).unwrap();
    assert_valid_mir(&program, VerifyOptions::default()).unwrap();

    let func = &program.functions[0];
    assert_eq!(func.blocks.len(), 2);
    assert!(func.blocks.iter().all(|block| !block
        .statements
        .iter()
        .any(|s| matches!(s, Statement::NoOp))));
    assert!(matches!(
        &func.blocks[0].terminator,
        Terminator::Switch { otherwise: 1, .. }
    ));
}
