//! Colocated LLVM codegen tests for Phase 5A closures, indirect calls, and `Array.sort_by`.

use sapphire_mir::{
    AggregateKind, BasicBlock, Callee, ConstValue, FieldDef, FuncKind, LocalDecl, Lvalue,
    MirFunction, MirProgram, MirSpan, MirType, MirTypeDef, Operand, Projection, Rvalue, Statement,
    Terminator, TypeDefKind,
};

use crate::{IrEmitter, TextLlvmEmitter};

fn build_closures_program() -> MirProgram {
    MirProgram {
        types: vec![
            MirType::Int,
            MirType::Void,
            MirType::Bool,
            MirType::Struct { def_id: 0 },
            MirType::Borrow {
                inner: 3,
                mutable: true,
            },
            MirType::Struct { def_id: 1 },
            MirType::Borrow {
                inner: 5,
                mutable: true,
            },
            MirType::Function {
                params: vec![0],
                return_type: 0,
            },
            MirType::Borrow {
                inner: 7,
                mutable: false,
            },
            MirType::Array { elem: 0 },
            MirType::Borrow {
                inner: 9,
                mutable: false,
            },
            MirType::Function {
                params: vec![0, 0],
                return_type: 0,
            },
            MirType::Borrow {
                inner: 11,
                mutable: false,
            },
        ],
        type_defs: vec![
            MirTypeDef {
                id: 0,
                name: "__Env_0".to_string(),
                kind: TypeDefKind::Struct {
                    fields: Vec::new(),
                    destructor: None,
                    copy_hook: None,
                    parent_destructors: Vec::new(),
                    has_diamond_destructor: false,
                    traits: Vec::new(),
                },
            },
            MirTypeDef {
                id: 1,
                name: "__Env_1".to_string(),
                kind: TypeDefKind::Struct {
                    fields: vec![FieldDef {
                        name: "offset".to_string(),
                        type_id: 0,
                        mutable: false,
                    }],
                    destructor: None,
                    copy_hook: None,
                    parent_destructors: Vec::new(),
                    has_diamond_destructor: false,
                    traits: Vec::new(),
                },
            },
        ],
        functions: vec![
            build_empty_closure(),
            build_cmp_closure(),
            build_caller_function(),
        ],
        ..MirProgram::default()
    }
}

fn build_empty_closure() -> MirFunction {
    MirFunction {
        id: 0,
        name: "__closure_0".to_string(),
        kind: FuncKind::Closure { env_def: 0 },
        params: vec![1, 2],
        return_type: 0,
        locals: vec![
            LocalDecl::temp(0, 0),
            LocalDecl::temp(1, 4),
            LocalDecl::temp(2, 0),
        ],
        blocks: vec![BasicBlock {
            id: 0,
            statements: vec![Statement::Assign {
                lvalue: Lvalue::local(0),
                rvalue: Rvalue::Use {
                    operand: Operand::Copy {
                        lvalue: Lvalue::local(2),
                    },
                },
                span: MirSpan::empty(),
            }],
            terminator: Terminator::Return,
        }],
        span: MirSpan::empty(),
    }
}

fn build_cmp_closure() -> MirFunction {
    MirFunction {
        id: 1,
        name: "__closure_1".to_string(),
        kind: FuncKind::Closure { env_def: 1 },
        params: vec![1, 2, 3],
        return_type: 0,
        locals: vec![
            LocalDecl::temp(0, 0),
            LocalDecl::temp(1, 6),
            LocalDecl::temp(2, 0),
            LocalDecl::temp(3, 0),
        ],
        blocks: vec![BasicBlock {
            id: 0,
            statements: vec![Statement::Assign {
                lvalue: Lvalue::local(0),
                rvalue: Rvalue::Use {
                    operand: Operand::Copy {
                        lvalue: Lvalue {
                            local: 1,
                            projections: vec![Projection::Deref, Projection::Field { index: 0 }],
                            global_id: None,
                        },
                    },
                },
                span: MirSpan::empty(),
            }],
            terminator: Terminator::Return,
        }],
        span: MirSpan::empty(),
    }
}

fn build_caller_entry_block() -> BasicBlock {
    BasicBlock {
        id: 0,
        statements: vec![
            Statement::Assign {
                lvalue: Lvalue::local(1),
                rvalue: Rvalue::Aggregate {
                    aggregate_kind: AggregateKind::Struct { def_id: 0 },
                    fields: Vec::new(),
                },
                span: MirSpan::empty(),
            },
            Statement::Assign {
                lvalue: Lvalue::local(2),
                rvalue: Rvalue::MakeClosure {
                    func_id: 0,
                    env: Operand::Move {
                        lvalue: Lvalue::local(1),
                    },
                },
                span: MirSpan::empty(),
            },
            Statement::Assign {
                lvalue: Lvalue::local(3),
                rvalue: Rvalue::Aggregate {
                    aggregate_kind: AggregateKind::Struct { def_id: 1 },
                    fields: vec![Operand::Const {
                        value: ConstValue::Int { value: 7 },
                        type_id: 0,
                    }],
                },
                span: MirSpan::empty(),
            },
            Statement::Assign {
                lvalue: Lvalue::local(4),
                rvalue: Rvalue::MakeClosure {
                    func_id: 1,
                    env: Operand::Move {
                        lvalue: Lvalue::local(3),
                    },
                },
                span: MirSpan::empty(),
            },
        ],
        terminator: Terminator::Call {
            callee: Callee::Indirect {
                operand: Operand::Borrow {
                    lvalue: Lvalue::local(2),
                },
            },
            args: vec![Operand::Const {
                value: ConstValue::Int { value: 42 },
                type_id: 0,
            }],
            dest: Lvalue::local(0),
            next_block: 1,
            span: MirSpan::empty(),
        },
    }
}

fn build_caller_tail_blocks() -> Vec<BasicBlock> {
    vec![
        BasicBlock {
            id: 1,
            statements: Vec::new(),
            terminator: Terminator::Call {
                callee: Callee::Intrinsic {
                    name: "Array.init".to_string(),
                },
                args: Vec::new(),
                dest: Lvalue::local(5),
                next_block: 2,
                span: MirSpan::empty(),
            },
        },
        BasicBlock {
            id: 2,
            statements: Vec::new(),
            terminator: Terminator::Call {
                callee: Callee::Intrinsic {
                    name: "Array.sort_by".to_string(),
                },
                args: vec![
                    Operand::Borrow {
                        lvalue: Lvalue::local(5),
                    },
                    Operand::Borrow {
                        lvalue: Lvalue::local(4),
                    },
                    Operand::Const {
                        value: ConstValue::Bool { value: false },
                        type_id: 2,
                    },
                    Operand::Const {
                        value: ConstValue::Bool { value: false },
                        type_id: 2,
                    },
                ],
                dest: Lvalue::local(6),
                next_block: 3,
                span: MirSpan::empty(),
            },
        },
        BasicBlock {
            id: 3,
            statements: vec![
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
        },
    ]
}

fn build_caller_function() -> MirFunction {
    let mut blocks = vec![build_caller_entry_block()];
    blocks.extend(build_caller_tail_blocks());
    MirFunction {
        id: 2,
        name: "caller".to_string(),
        kind: FuncKind::Normal,
        params: Vec::new(),
        return_type: 0,
        locals: vec![
            LocalDecl::temp(0, 0),
            LocalDecl::temp(1, 3),
            LocalDecl::temp(2, 7),
            LocalDecl::temp(3, 5),
            LocalDecl::temp(4, 11),
            LocalDecl::temp(5, 9),
            LocalDecl::temp(6, 9),
        ],
        blocks,
        span: MirSpan::empty(),
    }
}

#[test]
fn emits_captureless_and_capturing_closures_indirect_calls_and_sort_by() {
    let program = build_closures_program();
    let ir = TextLlvmEmitter::default()
        .emit_module(&program, "closures_unit")
        .expect("closure module should emit");

    assert!(ir.contains("store ptr null, ptr %cl_envp_"));
    assert!(ir.contains("call ptr @sp_closure_env_alloc(ptr @sp.td.5"));
    assert!(ir.contains("call ptr @sp_closure_env_data(ptr"));
    assert!(ir.contains("call i64 %ic_fn_"));
    assert!(ir.contains("call ptr @sp_array_sort_by("));
    assert!(ir.contains("define internal i64 @sp.sort_cmp_11("));
    assert!(ir.contains("call void @sp_closure_env_release("));
    // Captureless closure `__Env_0` (size 0) must not mark `%arg_0` `nonnull`,
    // and RC-shared closure environments must not be marked `noalias`.
    assert!(ir.contains("define internal i64 @sp_f_0___closure_0(ptr noundef %arg_0,"));
}
