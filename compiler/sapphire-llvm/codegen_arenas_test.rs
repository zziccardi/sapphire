//! Colocated LLVM codegen tests for Phase 5C arenas, protos, `clone`, and
//! recursive `explicit_copy` (`@sp_array_deep_copy`).

use sapphire_mir::{
    BasicBlock, BinOp, Callee, ConstValue, FieldDef, FuncKind, LocalDecl, Lvalue, MirFunction,
    MirProgram, MirSpan, MirType, MirTypeDef, Operand, Rvalue, Statement, Terminator, TypeDefKind,
};

use crate::{IrEmitter, TextLlvmEmitter};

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

fn build_arenas_program() -> MirProgram {
    // Types:
    // 0: Int, 1: Void, 2: Arena, 3: Proto(0), 4: Borrow(Int), 5: BorrowMut(Int),
    // 6: Optional<Proto(0)>, 7: Bool, 8: String, 9: Struct(1 Token), 10: Array<Token>,
    // 11: Borrow(Token)
    MirProgram {
        types: vec![
            MirType::Int,
            MirType::Void,
            MirType::Arena,
            MirType::Proto { def_id: 0 },
            MirType::Borrow {
                inner: 0,
                mutable: false,
            },
            MirType::Borrow {
                inner: 0,
                mutable: true,
            },
            MirType::Optional { inner: 3 },
            MirType::Bool,
            MirType::String,
            MirType::Struct { def_id: 1 },
            MirType::Array { elem: 9 },
            MirType::Borrow {
                inner: 9,
                mutable: false,
            },
        ],
        type_defs: vec![
            MirTypeDef {
                id: 0,
                name: "Unit".to_string(),
                kind: TypeDefKind::Proto {
                    fields: vec![FieldDef {
                        name: "hp".to_string(),
                        type_id: 0,
                        mutable: true,
                    }],
                    parent: None,
                    destructor: None,
                    traits: Vec::new(),
                },
            },
            MirTypeDef {
                id: 1,
                name: "Token".to_string(),
                kind: TypeDefKind::Struct {
                    fields: vec![FieldDef {
                        name: "gen".to_string(),
                        type_id: 0,
                        mutable: true,
                    }],
                    destructor: None,
                    copy_hook: Some(1),
                    has_diamond_destructor: false,
                    parent_destructors: Vec::new(),
                    traits: Vec::new(),
                },
            },
        ],
        functions: vec![build_arena_demo_fn(), build_token_copy_fn()],
        ..MirProgram::default()
    }
}

fn build_proto_blocks() -> Vec<BasicBlock> {
    vec![
        intrinsic_block(0, Vec::new(), "ArenaInit", Vec::new(), 1),
        intrinsic_block(
            1,
            Vec::new(),
            "ProtoAlloc",
            vec![
                Operand::BorrowVar {
                    lvalue: Lvalue::local(1),
                },
                Operand::Const {
                    value: ConstValue::Int { value: 42 },
                    type_id: 0,
                },
            ],
            2,
        ),
        intrinsic_block(
            2,
            vec![Statement::Assign {
                lvalue: Lvalue::local(3),
                rvalue: Rvalue::CloneProto {
                    proto: Operand::Copy {
                        lvalue: Lvalue::local(2),
                    },
                    arena: Some(Lvalue::local(1)),
                    overrides: Vec::new(),
                },
                span: MirSpan::empty(),
            }],
            "ProtoFieldPtr",
            vec![
                Operand::Borrow {
                    lvalue: Lvalue::local(3),
                },
                Operand::Const {
                    value: ConstValue::Int { value: 0 },
                    type_id: 0,
                },
            ],
            4,
        ),
        intrinsic_block(
            3,
            Vec::new(),
            "ProtoFieldPtrMut",
            vec![
                Operand::BorrowVar {
                    lvalue: Lvalue::local(3),
                },
                Operand::Const {
                    value: ConstValue::Int { value: 0 },
                    type_id: 0,
                },
            ],
            5,
        ),
        intrinsic_block(
            4,
            Vec::new(),
            "ProtoSetField",
            vec![
                Operand::BorrowVar {
                    lvalue: Lvalue::local(3),
                },
                Operand::Const {
                    value: ConstValue::Int { value: 0 },
                    type_id: 0,
                },
                Operand::Const {
                    value: ConstValue::Int { value: 99 },
                    type_id: 0,
                },
            ],
            7,
        ),
    ]
}

fn build_tail_blocks() -> Vec<BasicBlock> {
    vec![
        intrinsic_block(
            5,
            Vec::new(),
            "ProtoGetParent",
            vec![Operand::Borrow {
                lvalue: Lvalue::local(3),
            }],
            6,
        ),
        intrinsic_block(
            6,
            vec![Statement::Assign {
                lvalue: Lvalue::local(8),
                rvalue: Rvalue::BinaryOp {
                    op: BinOp::Eq,
                    lhs: Operand::Copy {
                        lvalue: Lvalue::local(2),
                    },
                    rhs: Operand::Copy {
                        lvalue: Lvalue::local(3),
                    },
                },
                span: MirSpan::empty(),
            }],
            "FormatValue",
            vec![Operand::Copy {
                lvalue: Lvalue::local(2),
            }],
            9,
        ),
        intrinsic_block(
            7,
            vec![Statement::Assign {
                lvalue: Lvalue::local(11),
                rvalue: Rvalue::ExplicitCopy {
                    lvalue: Lvalue::local(10),
                },
                span: MirSpan::empty(),
            }],
            "ArenaReset",
            vec![Operand::BorrowVar {
                lvalue: Lvalue::local(1),
            }],
            7,
        ),
        BasicBlock {
            id: 8,
            statements: vec![
                Statement::Drop {
                    lvalue: Lvalue::local(1),
                    flag: None,
                    span: MirSpan::empty(),
                },
                Statement::Assign {
                    lvalue: Lvalue::local(0),
                    rvalue: Rvalue::Use {
                        operand: Operand::Const {
                            value: ConstValue::Int { value: 1 },
                            type_id: 0,
                        },
                    },
                    span: MirSpan::empty(),
                },
            ],
            terminator: Terminator::Return,
        },
    ]
}

fn build_arena_demo_fn() -> MirFunction {
    let mut blocks = build_proto_blocks();
    blocks.extend(build_tail_blocks());
    MirFunction {
        id: 0,
        name: "arenas_demo".to_string(),
        kind: FuncKind::Normal,
        params: Vec::new(),
        return_type: 0,
        locals: vec![
            LocalDecl::temp(0, 0),   // return
            LocalDecl::temp(1, 2),   // arena
            LocalDecl::temp(2, 3),   // root proto
            LocalDecl::temp(3, 3),   // clone proto
            LocalDecl::temp(4, 4),   // const field ptr
            LocalDecl::temp(5, 5),   // mut field ptr
            LocalDecl::temp(6, 6),   // parent opt
            LocalDecl::temp(7, 1),   // void dest
            LocalDecl::temp(8, 7),   // proto eq bool
            LocalDecl::temp(9, 8),   // proto fmt string
            LocalDecl::temp(10, 10), // Array<Token>
            LocalDecl::temp(11, 10), // deep-copied Array<Token>
        ],
        blocks,
        span: MirSpan::empty(),
    }
}

fn build_token_copy_fn() -> MirFunction {
    MirFunction {
        id: 1,
        name: "Token.__copy__".to_string(),
        kind: FuncKind::Normal,
        params: vec![1],
        return_type: 9,
        locals: vec![LocalDecl::temp(0, 9), LocalDecl::temp(1, 11)],
        blocks: vec![BasicBlock {
            id: 0,
            statements: Vec::new(),
            terminator: Terminator::Return,
        }],
        span: MirSpan::empty(),
    }
}

#[test]
fn emits_arena_proto_clone_descriptors_and_deep_array_copy() {
    let program = build_arenas_program();
    let ir = TextLlvmEmitter::default()
        .emit_module(&program, "arenas_test")
        .unwrap();

    for expected in [
        "@sp.pfields.0 =",
        "@sp.pdesc.0 =",
        "call ptr @sp_arena_init()",
        "call ptr @sp_proto_alloc(",
        "call ptr @sp_proto_clone(",
        "call ptr @sp_proto_field_ptr_const(",
        "call ptr @sp_proto_field_ptr_mut(",
        "call void @sp_proto_set_field(",
        "call ptr @sp_proto_get_parent(",
        "icmp eq ptr ",
        "call ptr @sp_array_deep_copy(",
        "define internal void @sp.copy_elem_9(",
        "call void @sp_arena_reset(",
        "call void @sp_arena_drop(",
    ] {
        assert!(ir.contains(expected), "missing `{expected}` in:\n{ir}");
    }
}
