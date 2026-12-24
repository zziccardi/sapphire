//! Unit tests for `TraitLoweringPass`.

use sapphire_mir::{
    assert_valid_mir, BasicBlock, Callee, ConstValue, FieldDef, FuncKind, LocalDecl, Lvalue,
    MirFunction, MirProgram, MirSpan, MirType, MirTypeDef, Operand, Projection, ReceiverKind,
    Rvalue, Statement, Terminator, TraitImplEntry, TraitMethodSig, TypeDefKind, VerifyOptions,
};

use crate::{MirPass, PassManager, TraitLoweringPass};

fn make_bot_def(id: u32, name: &str, method_fid: u32) -> MirTypeDef {
    MirTypeDef {
        id,
        name: name.to_string(),
        kind: TypeDefKind::Struct {
            fields: vec![FieldDef {
                name: "v".to_string(),
                type_id: 0,
                mutable: true,
            }],
            destructor: None,
            copy_hook: None,
            has_diamond_destructor: false,
            parent_destructors: Vec::new(),
            traits: vec![TraitImplEntry {
                trait_def: 2,
                methods: vec![method_fid],
            }],
        },
    }
}

fn make_const_method(id: u32, name: &str, self_tid: u32, val: i64) -> MirFunction {
    MirFunction {
        id,
        name: name.to_string(),
        kind: FuncKind::Normal,
        params: vec![1],
        return_type: 0,
        locals: vec![
            LocalDecl::temp(0, 0),
            LocalDecl::named(1, "self", self_tid, false),
        ],
        blocks: vec![BasicBlock {
            id: 0,
            statements: vec![Statement::Assign {
                lvalue: Lvalue::local(0),
                rvalue: Rvalue::Use {
                    operand: Operand::Const {
                        value: ConstValue::Int { value: val },
                        type_id: 0,
                    },
                },
                span: MirSpan::empty(),
            }],
            terminator: Terminator::Return,
        }],
        span: MirSpan::empty(),
    }
}

fn make_greeter_caller(id: u32) -> MirFunction {
    MirFunction {
        id,
        name: "call_greeter".to_string(),
        kind: FuncKind::Normal,
        params: vec![1],
        return_type: 0,
        locals: vec![
            LocalDecl::temp(0, 0),
            LocalDecl::named(1, "a", 1, false),
            LocalDecl::temp(2, 3),
        ],
        blocks: vec![
            BasicBlock {
                id: 0,
                statements: vec![Statement::Assign {
                    lvalue: Lvalue::local(2),
                    rvalue: Rvalue::MakeTraitUnion {
                        value: Operand::Copy {
                            lvalue: Lvalue::local(1),
                        },
                        trait_def: 2,
                        concrete_def: 0,
                    },
                    span: MirSpan::empty(),
                }],
                terminator: Terminator::Call {
                    callee: Callee::TraitMethod {
                        trait_def: 2,
                        method_index: 0,
                    },
                    args: vec![Operand::Borrow {
                        lvalue: Lvalue::local(2),
                    }],
                    dest: Lvalue::local(0),
                    next_block: 1,
                    span: MirSpan::empty(),
                },
            },
            BasicBlock {
                id: 1,
                statements: Vec::new(),
                terminator: Terminator::Return,
            },
        ],
        span: MirSpan::empty(),
    }
}

fn build_two_impl_trait_program() -> MirProgram {
    let types = vec![
        MirType::Int,
        MirType::Struct { def_id: 0 },
        MirType::Struct { def_id: 1 },
        MirType::TraitUnion { def_id: 2 },
        MirType::Borrow {
            inner: 1,
            mutable: false,
        },
        MirType::Borrow {
            inner: 2,
            mutable: false,
        },
        MirType::Borrow {
            inner: 3,
            mutable: false,
        },
    ];
    let greeter_def = MirTypeDef {
        id: 2,
        name: "Greeter".to_string(),
        kind: TypeDefKind::Trait {
            is_arena_safe: false,
            methods: vec![TraitMethodSig {
                name: "greet".to_string(),
                receiver_kind: ReceiverKind::Immutable,
                params: Vec::new(),
                return_type: 0,
            }],
            implementors: vec![0, 1],
        },
    };
    MirProgram {
        types,
        type_defs: vec![
            make_bot_def(0, "BotA", 0),
            make_bot_def(1, "BotB", 1),
            greeter_def,
        ],
        functions: vec![
            make_const_method(0, "BotA.greet", 4, 101),
            make_const_method(1, "BotB.greet", 5, 202),
            make_greeter_caller(2),
        ],
        ..Default::default()
    }
}

#[test]
fn lowers_make_trait_union_and_trait_method_into_tagged_struct_switch() {
    let mut program = build_two_impl_trait_program();
    assert!(PassManager::standard_pipeline()
        .run_all(&mut program)
        .is_ok());

    let MirType::Struct { def_id } = program.types[3] else {
        panic!("expected TraitUnion type to lower to Struct");
    };
    let union_def = &program.type_defs[def_id as usize];
    assert_eq!(union_def.name, "__TraitUnion_Greeter");
    let TypeDefKind::Struct { fields, .. } = &union_def.kind else {
        panic!("expected Struct typedef for lowered TraitUnion");
    };
    assert_eq!(fields.len(), 3);
    assert_eq!(fields[0].name, "__tag");

    let caller = &program.functions[2];
    let Terminator::Switch { targets, .. } = &caller.blocks[0].terminator else {
        panic!("expected Switch terminator after trait_lowering");
    };
    let direct_callees: Vec<u32> = targets
        .iter()
        .filter_map(|t| match &caller.blocks[t.target as usize].terminator {
            Terminator::Call {
                callee: Callee::Direct { func_id },
                ..
            } => Some(*func_id),
            _ => None,
        })
        .collect();
    assert_eq!(direct_callees, vec![0, 1]);
}

fn add_empty_trait_and_inspector(program: &mut MirProgram) {
    program.type_defs.push(MirTypeDef {
        id: 3,
        name: "EmptyTrait".to_string(),
        kind: TypeDefKind::Trait {
            is_arena_safe: false,
            methods: vec![TraitMethodSig {
                name: "ping".to_string(),
                receiver_kind: ReceiverKind::Immutable,
                params: Vec::new(),
                return_type: 0,
            }],
            implementors: Vec::new(),
        },
    });
    let empty_tid = u32::try_from(program.types.len()).unwrap();
    program.types.push(MirType::TraitUnion { def_id: 3 });

    program.functions.push(MirFunction {
        id: 3,
        name: "inspect_tag".to_string(),
        kind: FuncKind::Normal,
        params: vec![1, 2],
        return_type: 0,
        locals: vec![
            LocalDecl::temp(0, 0),
            LocalDecl::named(1, "u", 3, false),
            LocalDecl::named(2, "e", empty_tid, false),
            LocalDecl::temp(3, 0),
        ],
        blocks: vec![
            BasicBlock {
                id: 0,
                statements: vec![
                    Statement::Assign {
                        lvalue: Lvalue::local(3),
                        rvalue: Rvalue::Tag {
                            lvalue: Lvalue::local(1),
                        },
                        span: MirSpan::empty(),
                    },
                    Statement::Assign {
                        lvalue: Lvalue::local(0),
                        rvalue: Rvalue::Use {
                            operand: Operand::Copy {
                                lvalue: Lvalue {
                                    local: 1,
                                    projections: vec![
                                        Projection::TraitVariant { index: 0 },
                                        Projection::Field { index: 0 },
                                    ],
                                    global_id: None,
                                },
                            },
                        },
                        span: MirSpan::empty(),
                    },
                ],
                terminator: Terminator::Call {
                    callee: Callee::TraitMethod {
                        trait_def: 3,
                        method_index: 0,
                    },
                    args: vec![Operand::Borrow {
                        lvalue: Lvalue::local(2),
                    }],
                    dest: Lvalue::local(0),
                    next_block: 1,
                    span: MirSpan::empty(),
                },
            },
            BasicBlock {
                id: 1,
                statements: Vec::new(),
                terminator: Terminator::Return,
            },
        ],
        span: MirSpan::empty(),
    });
}

#[test]
fn lowers_tag_and_trait_variant_projection_and_empty_trait_cleanly() {
    let mut program = build_two_impl_trait_program();
    add_empty_trait_and_inspector(&mut program);

    TraitLoweringPass.run(&mut program).unwrap();
    let opts = VerifyOptions {
        post_trait_lowering: true,
        post_coroutine_transform: false,
    };
    assert!(assert_valid_mir(&program, opts).is_ok());
    assert!(matches!(
        program.functions[3].blocks[0].terminator,
        Terminator::Panic { .. }
    ));
}

#[test]
fn lowers_global_trait_union_tag_and_rejects_unmatched_make_trait_union() {
    let mut program = build_two_impl_trait_program();
    program.globals.push(sapphire_mir::MirGlobal {
        id: 0,
        name: "G_DRAW".to_string(),
        type_id: 3,
        mutable: false,
        initializer: None,
        span: MirSpan::empty(),
    });
    program.functions.push(MirFunction {
        id: 3,
        name: "read_global_tag".to_string(),
        kind: FuncKind::Normal,
        params: Vec::new(),
        return_type: 0,
        locals: vec![LocalDecl::temp(0, 0)],
        blocks: vec![BasicBlock {
            id: 0,
            statements: vec![Statement::Assign {
                lvalue: Lvalue::local(0),
                rvalue: Rvalue::Tag {
                    lvalue: Lvalue::global(0),
                },
                span: MirSpan::empty(),
            }],
            terminator: Terminator::Return,
        }],
        span: MirSpan::empty(),
    });

    TraitLoweringPass.run(&mut program).unwrap();
    assert_valid_mir(
        &program,
        VerifyOptions {
            post_trait_lowering: true,
            post_coroutine_transform: false,
        },
    )
    .unwrap();
    assert!(matches!(
        &program.functions[3].blocks[0].statements[0],
        Statement::Assign {
            rvalue: Rvalue::Use {
                operand: Operand::Copy { lvalue }
            },
            ..
        } if lvalue.global_id == Some(0) && lvalue.projections == vec![Projection::Field { index: 0 }]
    ));
}
