use sapphire_mir::{
    assert_valid_mir, print_mir, AggregateKind, BasicBlock, Callee, ConstValue, FieldDef, FuncKind,
    LocalDecl, Lvalue, MirFunction, MirProgram, MirSpan, MirType, MirTypeDef, Operand, Projection,
    Rvalue, Statement, SwitchTarget, Terminator, TypeDefKind, VerifyOptions,
};

use super::DropElaborationPass;
use crate::MirPass;

/// Builds a minimal MIR program with one destructible `struct Res { id: int }`
/// and returns `(program, res_type_id, bool_type_id, int_type_id, borrow_var_res_id)`.
fn base_res_program() -> (MirProgram, u32, u32, u32, u32) {
    let int_tid = 0;
    let bool_tid = 1;
    let void_tid = 2;
    let res_tid = 3;
    let borrow_var_res_tid = 4;

    let dtor_fn = MirFunction {
        id: 0,
        name: "Res.__del__".to_string(),
        kind: FuncKind::Destructor { owner: 0 },
        params: vec![1],
        return_type: void_tid,
        locals: vec![
            LocalDecl::temp(0, void_tid),
            LocalDecl::named(1, "self", borrow_var_res_tid, false),
        ],
        blocks: vec![BasicBlock {
            id: 0,
            statements: Vec::new(),
            terminator: Terminator::Return,
        }],
        span: MirSpan::empty(),
    };

    let program = MirProgram {
        types: vec![
            MirType::Int,
            MirType::Bool,
            MirType::Void,
            MirType::Struct { def_id: 0 },
            MirType::Borrow {
                inner: res_tid,
                mutable: true,
            },
        ],
        type_defs: vec![MirTypeDef {
            id: 0,
            name: "Res".to_string(),
            kind: TypeDefKind::Struct {
                fields: vec![FieldDef {
                    name: "id".to_string(),
                    type_id: int_tid,
                    mutable: true,
                }],
                destructor: Some(0),
                copy_hook: None,
                has_diamond_destructor: false,
                parent_destructors: Vec::new(),
                traits: Vec::new(),
            },
        }],
        functions: vec![dtor_fn],
        ..Default::default()
    };
    (program, res_tid, bool_tid, int_tid, borrow_var_res_tid)
}

fn make_res_assign(local: u32, id_value: i64, int_tid: u32) -> Statement {
    Statement::Assign {
        lvalue: Lvalue::local(local),
        rvalue: Rvalue::Aggregate {
            aggregate_kind: AggregateKind::Struct { def_id: 0 },
            fields: vec![Operand::Const {
                value: ConstValue::Int { value: id_value },
                type_id: int_tid,
            }],
        },
        span: MirSpan::empty(),
    }
}

fn owned_res_local(id: u32, name: &str, res_tid: u32, mutable: bool) -> LocalDecl {
    LocalDecl {
        needs_drop: true,
        ..LocalDecl::named(id, name, res_tid, mutable)
    }
}

#[test]
fn unconditional_lifo_drops_and_live_var_reassignment_need_no_drop_flags() {
    let (mut program, res_tid, _bool_tid, int_tid, _bv) = base_res_program();
    let func = MirFunction {
        id: 1,
        name: "lifo_and_reassign".to_string(),
        kind: FuncKind::Normal,
        params: Vec::new(),
        return_type: int_tid,
        locals: vec![
            LocalDecl::temp(0, int_tid),
            owned_res_local(1, "first", res_tid, true),
            owned_res_local(2, "second", res_tid, false),
        ],
        blocks: vec![BasicBlock {
            id: 0,
            statements: vec![
                Statement::StartLocal { local: 1 },
                make_res_assign(1, 10, int_tid),
                Statement::StartLocal { local: 2 },
                make_res_assign(2, 20, int_tid),
                // Overwrite live `var first` -> must drop old value first.
                make_res_assign(1, 30, int_tid),
                Statement::Assign {
                    lvalue: Lvalue::local(0),
                    rvalue: Rvalue::Use {
                        operand: Operand::Const {
                            value: ConstValue::Int { value: 0 },
                            type_id: int_tid,
                        },
                    },
                    span: MirSpan::empty(),
                },
                Statement::EndLocal { local: 2 },
                Statement::EndLocal { local: 1 },
            ],
            terminator: Terminator::Return,
        }],
        span: MirSpan::empty(),
    };
    program.functions.push(func);

    DropElaborationPass.run(&mut program).unwrap();
    assert_valid_mir(&program, VerifyOptions::default()).unwrap();

    let text = print_mir(&program);
    assert!(!text.contains("drop_flag"));
    assert_eq!(text.matches("drop _1;").count(), 2);
    assert_eq!(text.matches("drop _2;").count(), 1);
    let drop_two_pos = text.find("drop _2;").unwrap();
    let final_drop_one_pos = text.rfind("drop _1;").unwrap();
    assert!(drop_two_pos < final_drop_one_pos);
}

#[test]
fn conditional_move_synthesizes_minimal_drop_flag() {
    let (mut program, res_tid, bool_tid, int_tid, _bv) = base_res_program();
    let func = MirFunction {
        id: 1,
        name: "cond_move".to_string(),
        kind: FuncKind::Normal,
        params: vec![1],
        return_type: int_tid,
        locals: vec![
            LocalDecl::temp(0, int_tid),
            LocalDecl::named(1, "take", bool_tid, false),
            owned_res_local(2, "res", res_tid, false),
            owned_res_local(3, "sink", res_tid, false),
        ],
        blocks: vec![
            BasicBlock {
                id: 0,
                statements: vec![
                    Statement::StartLocal { local: 2 },
                    make_res_assign(2, 7, int_tid),
                ],
                terminator: Terminator::Switch {
                    value: Operand::Copy {
                        lvalue: Lvalue::local(1),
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
                statements: vec![
                    Statement::StartLocal { local: 3 },
                    Statement::Assign {
                        lvalue: Lvalue::local(3),
                        rvalue: Rvalue::Use {
                            operand: Operand::Move {
                                lvalue: Lvalue::local(2),
                            },
                        },
                        span: MirSpan::empty(),
                    },
                    Statement::EndLocal { local: 3 },
                ],
                terminator: Terminator::Goto { target: 2 },
            },
            BasicBlock {
                id: 2,
                statements: vec![
                    Statement::Assign {
                        lvalue: Lvalue::local(0),
                        rvalue: Rvalue::Use {
                            operand: Operand::Const {
                                value: ConstValue::Int { value: 0 },
                                type_id: int_tid,
                            },
                        },
                        span: MirSpan::empty(),
                    },
                    Statement::EndLocal { local: 2 },
                ],
                terminator: Terminator::Return,
            },
        ],
        span: MirSpan::empty(),
    };
    program.functions.push(func);

    DropElaborationPass.run(&mut program).unwrap();
    assert_valid_mir(&program, VerifyOptions::default()).unwrap();

    let text = print_mir(&program);
    assert!(text.contains("drop_flag _4 = true;"));
    assert!(text.contains("drop_flag _4 = false;"));
    assert!(text.contains("drop _3;"));
    assert!(text.contains("drop _2 if _4;"));
}

#[test]
fn var_param_deref_overwrite_drops_old_value() {
    let (mut program, res_tid, _bool_tid, int_tid, bv_res_tid) = base_res_program();
    let void_tid = 2;
    let replace_fn = MirFunction {
        id: 1,
        name: "replace".to_string(),
        kind: FuncKind::Normal,
        params: vec![1],
        return_type: void_tid,
        locals: vec![
            LocalDecl::temp(0, void_tid),
            LocalDecl::named(1, "item", bv_res_tid, false),
            owned_res_local(2, "fresh", res_tid, false),
        ],
        blocks: vec![BasicBlock {
            id: 0,
            statements: vec![
                Statement::StartLocal { local: 2 },
                make_res_assign(2, 99, int_tid),
                Statement::Assign {
                    lvalue: Lvalue {
                        local: 1,
                        projections: vec![Projection::Deref],
                        global_id: None,
                    },
                    rvalue: Rvalue::Use {
                        operand: Operand::Move {
                            lvalue: Lvalue::local(2),
                        },
                    },
                    span: MirSpan::empty(),
                },
                Statement::EndLocal { local: 2 },
            ],
            terminator: Terminator::Return,
        }],
        span: MirSpan::empty(),
    };
    program.functions.push(replace_fn);

    DropElaborationPass.run(&mut program).unwrap();
    assert_valid_mir(&program, VerifyOptions::default()).unwrap();

    let text = print_mir(&program);
    assert!(text.contains("drop *_1;"));
}

#[test]
fn conditional_call_destination_activates_drop_flag_on_return_edge() {
    let (mut program, res_tid, bool_tid, int_tid, _bv) = base_res_program();
    let void_tid = 2;
    let factory_fn = MirFunction {
        id: 1,
        name: "make_res".to_string(),
        kind: FuncKind::Normal,
        params: Vec::new(),
        return_type: res_tid,
        locals: vec![LocalDecl::temp(0, res_tid)],
        blocks: vec![BasicBlock {
            id: 0,
            statements: vec![make_res_assign(0, 1, int_tid)],
            terminator: Terminator::Return,
        }],
        span: MirSpan::empty(),
    };
    let caller_fn = MirFunction {
        id: 2,
        name: "caller".to_string(),
        kind: FuncKind::Normal,
        params: vec![1],
        return_type: void_tid,
        locals: vec![
            LocalDecl::temp(0, void_tid),
            LocalDecl::named(1, "cond", bool_tid, false),
            owned_res_local(2, "r", res_tid, true),
        ],
        blocks: vec![
            BasicBlock {
                id: 0,
                statements: vec![Statement::StartLocal { local: 2 }],
                terminator: Terminator::Switch {
                    value: Operand::Copy {
                        lvalue: Lvalue::local(1),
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
                statements: Vec::new(),
                terminator: Terminator::Call {
                    callee: Callee::Direct { func_id: 1 },
                    args: Vec::new(),
                    dest: Lvalue::local(2),
                    next_block: 2,
                    span: MirSpan::empty(),
                },
            },
            BasicBlock {
                id: 2,
                statements: vec![Statement::EndLocal { local: 2 }],
                terminator: Terminator::Return,
            },
        ],
        span: MirSpan::empty(),
    };
    program.functions.extend([factory_fn, caller_fn]);

    DropElaborationPass.run(&mut program).unwrap();
    assert_valid_mir(&program, VerifyOptions::default()).unwrap();

    let text = print_mir(&program);
    assert!(text.contains("drop_flag _3 = true;"));
    assert!(text.contains("drop _2 if _3;"));
}

fn make_holder_init_fn(borrow_holder_tid: u32, bool_tid: u32, int_tid: u32) -> MirFunction {
    let self_r = Lvalue {
        local: 1,
        projections: vec![Projection::Deref, Projection::Field { index: 0 }],
        global_id: None,
    };
    let make_arm = |id: u32, val: i64| BasicBlock {
        id,
        statements: vec![Statement::Assign {
            lvalue: self_r.clone(),
            rvalue: Rvalue::Aggregate {
                aggregate_kind: AggregateKind::Struct { def_id: 0 },
                fields: vec![Operand::Const {
                    value: ConstValue::Int { value: val },
                    type_id: int_tid,
                }],
            },
            span: MirSpan::empty(),
        }],
        terminator: Terminator::Goto { target: 3 },
    };
    MirFunction {
        id: 1,
        name: "Holder.__init__".to_string(),
        kind: FuncKind::Normal,
        params: vec![1, 2],
        return_type: 2,
        locals: vec![
            LocalDecl::temp(0, 2),
            LocalDecl::named(1, "self", borrow_holder_tid, false),
            LocalDecl::named(2, "cond", bool_tid, false),
        ],
        blocks: vec![
            BasicBlock {
                id: 0,
                statements: Vec::new(),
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
            make_arm(1, 1),
            make_arm(2, 2),
            BasicBlock {
                id: 3,
                statements: Vec::new(),
                terminator: Terminator::Return,
            },
        ],
        span: MirSpan::empty(),
    }
}

#[test]
fn init_if_else_skips_uninitialized_field_drops() {
    let (mut program, res_tid, bool_tid, int_tid, _bv) = base_res_program();
    let holder_def_id = u32::try_from(program.type_defs.len()).unwrap();
    program.type_defs.push(MirTypeDef {
        id: holder_def_id,
        name: "Holder".to_string(),
        kind: TypeDefKind::Struct {
            fields: vec![FieldDef {
                name: "r".to_string(),
                type_id: res_tid,
                mutable: true,
            }],
            destructor: None,
            copy_hook: None,
            has_diamond_destructor: false,
            parent_destructors: Vec::new(),
            traits: Vec::new(),
        },
    });
    let holder_tid = u32::try_from(program.types.len()).unwrap();
    program.types.push(MirType::Struct {
        def_id: holder_def_id,
    });
    let borrow_holder_tid = u32::try_from(program.types.len()).unwrap();
    program.types.push(MirType::Borrow {
        inner: holder_tid,
        mutable: true,
    });
    program
        .functions
        .push(make_holder_init_fn(borrow_holder_tid, bool_tid, int_tid));

    DropElaborationPass.run(&mut program).unwrap();
    assert_valid_mir(&program, VerifyOptions::default()).unwrap();
    assert!(
        !program.functions[1]
            .blocks
            .iter()
            .flat_map(|b| &b.statements)
            .any(|s| matches!(s, Statement::Drop { .. })),
        "Holder.__init__ must not drop uninitialized self fields"
    );
}

#[test]
fn init_globals_skips_first_write_drop_and_defers_self_copy_drop() {
    let (mut program, res_tid, _bool_tid, int_tid, _bv) = base_res_program();
    program.globals.push(sapphire_mir::MirGlobal {
        id: 0,
        name: "G".to_string(),
        type_id: res_tid,
        mutable: true,
        initializer: None,
        span: MirSpan::empty(),
    });
    program.functions.push(MirFunction {
        id: 1,
        name: "__sapphire_init_globals".to_string(),
        kind: FuncKind::Normal,
        params: Vec::new(),
        return_type: 2,
        locals: vec![
            LocalDecl::temp(0, 2),
            owned_res_local(1, "x", res_tid, true),
        ],
        blocks: vec![BasicBlock {
            id: 0,
            statements: vec![
                Statement::Assign {
                    lvalue: Lvalue::global(0),
                    rvalue: Rvalue::Aggregate {
                        aggregate_kind: AggregateKind::Struct { def_id: 0 },
                        fields: vec![Operand::Const {
                            value: ConstValue::Int { value: 7 },
                            type_id: int_tid,
                        }],
                    },
                    span: MirSpan::empty(),
                },
                Statement::StartLocal { local: 1 },
                make_res_assign(1, 9, int_tid),
                Statement::Assign {
                    lvalue: Lvalue::local(1),
                    rvalue: Rvalue::ExplicitCopy {
                        lvalue: Lvalue::local(1),
                    },
                    span: MirSpan::empty(),
                },
                Statement::EndLocal { local: 1 },
            ],
            terminator: Terminator::Return,
        }],
        span: MirSpan::empty(),
    });
    program.init_globals = Some(1);

    DropElaborationPass.run(&mut program).unwrap();
    assert_valid_mir(&program, VerifyOptions::default()).unwrap();

    let stmts = &program.functions[1].blocks[0].statements;
    assert!(!stmts.iter().any(|s| matches!(
        s,
        Statement::Drop { lvalue, .. } if lvalue.global_id == Some(0)
    )));
    let copy_pos = stmts
        .iter()
        .position(|s| {
            matches!(
                s,
                Statement::Assign {
                    rvalue: Rvalue::ExplicitCopy { .. },
                    ..
                }
            )
        })
        .unwrap();
    let drop_pos = stmts
        .iter()
        .position(|s| matches!(s, Statement::Drop { lvalue, .. } if lvalue.local == 1))
        .unwrap();
    assert!(
        copy_pos < drop_pos,
        "self-copy must evaluate before dropping dest"
    );
}

fn push_plain_struct(program: &mut MirProgram, name: &str, fields: Vec<FieldDef>) -> u32 {
    let def_id = u32::try_from(program.type_defs.len()).unwrap();
    program.type_defs.push(MirTypeDef {
        id: def_id,
        name: name.to_string(),
        kind: TypeDefKind::Struct {
            fields,
            destructor: None,
            copy_hook: None,
            has_diamond_destructor: false,
            parent_destructors: Vec::new(),
            traits: Vec::new(),
        },
    });
    let tid = u32::try_from(program.types.len()).unwrap();
    program.types.push(MirType::Struct { def_id });
    tid
}

fn make_bucket_init_program() -> MirProgram {
    let (mut program, res_tid, _bool_tid, int_tid, _bv) = base_res_program();
    let arr_tid = u32::try_from(program.types.len()).unwrap();
    program.types.push(MirType::Array { elem: int_tid });
    let fixed_res_tid = u32::try_from(program.types.len()).unwrap();
    program.types.push(MirType::FixedArray {
        elem: res_tid,
        length: 1,
    });
    let wrap_tid = push_plain_struct(
        &mut program,
        "Wrap",
        vec![FieldDef {
            name: "inner".to_string(),
            type_id: fixed_res_tid,
            mutable: true,
        }],
    );
    let bucket_tid = push_plain_struct(
        &mut program,
        "Bucket",
        vec![
            FieldDef {
                name: "items".to_string(),
                type_id: arr_tid,
                mutable: true,
            },
            FieldDef {
                name: "wrap".to_string(),
                type_id: wrap_tid,
                mutable: true,
            },
        ],
    );
    let borrow_bucket_tid = u32::try_from(program.types.len()).unwrap();
    program.types.push(MirType::Borrow {
        inner: bucket_tid,
        mutable: true,
    });
    let assign_self_field = |field_idx: u32, src_local: u32| Statement::Assign {
        lvalue: Lvalue {
            local: 1,
            projections: vec![Projection::Deref, Projection::Field { index: field_idx }],
            global_id: None,
        },
        rvalue: Rvalue::Use {
            operand: Operand::Move {
                lvalue: Lvalue::local(src_local),
            },
        },
        span: MirSpan::empty(),
    };
    program.functions.push(MirFunction {
        id: 1,
        name: "Bucket.__init__".to_string(),
        kind: FuncKind::Normal,
        params: vec![1, 2, 3],
        return_type: 2,
        locals: vec![
            LocalDecl::temp(0, 2),
            LocalDecl::named(1, "self", borrow_bucket_tid, false),
            LocalDecl {
                needs_drop: true,
                ..LocalDecl::named(2, "new_items", arr_tid, false)
            },
            LocalDecl {
                needs_drop: true,
                ..LocalDecl::named(3, "new_wrap", wrap_tid, false)
            },
        ],
        blocks: vec![BasicBlock {
            id: 0,
            statements: vec![assign_self_field(0, 2), assign_self_field(1, 3)],
            terminator: Terminator::Return,
        }],
        span: MirSpan::empty(),
    });
    program
}

#[test]
fn init_drops_runtime_handle_fields_before_overwrite_but_skips_nested_dtor_fields() {
    let mut program = make_bucket_init_program();

    DropElaborationPass.run(&mut program).unwrap();
    assert_valid_mir(&program, VerifyOptions::default()).unwrap();

    let text = print_mir(&program);
    assert!(
        text.contains("drop *_1.items;"),
        "runtime handle field must drop eager default before __init__ overwrite"
    );
    assert!(
        !text.contains("drop *_1.wrap;"),
        "field with transitive custom __del__ must not drop uninitialized storage"
    );
}
