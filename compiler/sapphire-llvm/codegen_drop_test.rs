use sapphire_mir::{
    AggregateKind, BasicBlock, ConstValue, FieldDef, FuncKind, LocalDecl, Lvalue, MirFunction,
    MirProgram, MirSpan, MirType, MirTypeDef, Operand, Rvalue, Statement, Terminator, TypeDefKind,
};

use super::drops::has_interior_mutability;
use crate::{IrEmitter, TextLlvmEmitter};

fn make_struct_def(
    id: u32,
    name: &str,
    fields: Vec<(&str, u32, bool)>,
    destructor: Option<u32>,
    parent_destructors: Vec<u32>,
    has_diamond_destructor: bool,
) -> MirTypeDef {
    MirTypeDef {
        id,
        name: name.to_string(),
        kind: TypeDefKind::Struct {
            fields: fields
                .into_iter()
                .map(|(fname, type_id, mutable)| FieldDef {
                    name: fname.to_string(),
                    type_id,
                    mutable,
                })
                .collect(),
            destructor,
            copy_hook: None,
            has_diamond_destructor,
            parent_destructors,
            traits: Vec::new(),
        },
    }
}

fn make_empty_dtor(id: u32, name: &str, owner: u32, void_tid: u32, self_tid: u32) -> MirFunction {
    MirFunction {
        id,
        name: name.to_string(),
        kind: FuncKind::Destructor { owner },
        params: vec![1],
        return_type: void_tid,
        locals: vec![
            LocalDecl::temp(0, void_tid),
            LocalDecl::named(1, "self", self_tid, false),
        ],
        blocks: vec![BasicBlock {
            id: 0,
            statements: Vec::new(),
            terminator: Terminator::Return,
        }],
        span: MirSpan::empty(),
    }
}

#[test]
fn emits_borrow_parameter_attributes_and_excludes_interior_mutability() {
    let (int_type, void_type, plain_type) = (0, 1, 2);
    let (plain_borrow, plain_var_borrow, ref_int, host_type, host_borrow) = (3, 4, 5, 6, 7);
    let program = MirProgram {
        types: vec![
            MirType::Int,
            MirType::Void,
            MirType::Struct { def_id: 0 },
            MirType::Borrow {
                inner: plain_type,
                mutable: false,
            },
            MirType::Borrow {
                inner: plain_type,
                mutable: true,
            },
            MirType::Ref { inner: int_type },
            MirType::Struct { def_id: 1 },
            MirType::Borrow {
                inner: host_type,
                mutable: false,
            },
        ],
        type_defs: vec![
            make_struct_def(0, "Plain", vec![("x", int_type, true)], None, vec![], false),
            make_struct_def(
                1,
                "RefHost",
                vec![("handle", ref_int, false)],
                None,
                vec![],
                false,
            ),
        ],
        functions: vec![MirFunction {
            id: 0,
            name: "check_attrs".to_string(),
            kind: FuncKind::Normal,
            params: vec![1, 2, 3],
            return_type: void_type,
            locals: vec![
                LocalDecl::temp(0, void_type),
                LocalDecl::named(1, "ro", plain_borrow, false),
                LocalDecl::named(2, "rw", plain_var_borrow, false),
                LocalDecl::named(3, "scalar", int_type, false),
            ],
            blocks: vec![BasicBlock {
                id: 0,
                statements: Vec::new(),
                terminator: Terminator::Return,
            }],
            span: MirSpan::empty(),
        }],
        ..Default::default()
    };

    assert!(!has_interior_mutability(&program, plain_type));
    assert!(has_interior_mutability(&program, ref_int));
    assert!(has_interior_mutability(&program, host_type));
    assert!(!has_interior_mutability(&program, host_borrow));

    let mut plain_program = program;
    plain_program.type_defs.truncate(1);
    let ir = TextLlvmEmitter::default()
        .emit_module(&plain_program, "attrs.smir.json")
        .unwrap();
    assert!(ir.contains("ptr noalias readonly noundef nonnull align 8 dereferenceable(8) %arg_0"));
    assert!(ir.contains("ptr noalias noundef nonnull align 8 dereferenceable(8) %arg_1"));
    assert!(ir.contains("i64 noundef %arg_2"));
}

fn borrow_type(inner: u32, mutable: bool) -> MirType {
    MirType::Borrow { inner, mutable }
}

fn build_drop_demo_function(void_type: u32, opt_outer: u32, bool_type: u32) -> MirFunction {
    MirFunction {
        id: 2,
        name: "drop_demo".to_string(),
        kind: FuncKind::Normal,
        params: Vec::new(),
        return_type: void_type,
        locals: vec![
            LocalDecl::temp(0, void_type),
            LocalDecl::named(1, "opt", opt_outer, true),
            LocalDecl::named(2, "flag", bool_type, true),
        ],
        blocks: vec![BasicBlock {
            id: 0,
            statements: vec![
                Statement::StartLocal { local: 1 },
                Statement::SetDropFlag {
                    flag: 2,
                    active: true,
                },
                Statement::Assign {
                    lvalue: Lvalue::local(1),
                    rvalue: Rvalue::Use {
                        operand: Operand::Const {
                            value: ConstValue::None,
                            type_id: opt_outer,
                        },
                    },
                    span: MirSpan::empty(),
                },
                Statement::Drop {
                    lvalue: Lvalue::local(1),
                    flag: Some(2),
                    span: MirSpan::empty(),
                },
                Statement::EndLocal { local: 1 },
            ],
            terminator: Terminator::Return,
        }],
        span: MirSpan::empty(),
    }
}

fn build_optional_outer_drop_program() -> MirProgram {
    let (int_type, bool_type, void_type) = (0, 1, 2);
    let (inner_type, inner_var_borrow, outer_type, outer_var_borrow, opt_outer) = (3, 4, 5, 6, 7);
    MirProgram {
        types: vec![
            MirType::Int,
            MirType::Bool,
            MirType::Void,
            MirType::Struct { def_id: 0 },
            borrow_type(inner_type, true),
            MirType::Struct { def_id: 1 },
            borrow_type(outer_type, true),
            MirType::Optional { inner: outer_type },
        ],
        type_defs: vec![
            make_struct_def(
                0,
                "Inner",
                vec![("id", int_type, true)],
                Some(0),
                vec![],
                false,
            ),
            make_struct_def(
                1,
                "Outer",
                vec![("child", inner_type, true)],
                Some(1),
                vec![],
                false,
            ),
        ],
        functions: vec![
            make_empty_dtor(0, "Inner.__del__", 0, void_type, inner_var_borrow),
            make_empty_dtor(1, "Outer.__del__", 1, void_type, outer_var_borrow),
            build_drop_demo_function(void_type, opt_outer, bool_type),
        ],
        ..Default::default()
    }
}

#[test]
fn emits_lifetime_markers_drop_flags_optional_and_recursive_struct_drops() {
    let program = build_optional_outer_drop_program();
    let ir = TextLlvmEmitter::default()
        .emit_module(&program, "drops.smir.json")
        .unwrap();
    assert!(ir.contains("call void @llvm.lifetime.start.p0(i64 16, ptr %loc_1)"));
    assert!(ir.contains("store i8 1, ptr %loc_2"));
    assert!(ir.contains("call void @llvm.lifetime.end.p0(i64 16, ptr %loc_1)"));
    let outer_pos = ir.find("call void @sp_f_1_Outer___del__(ptr").unwrap();
    let inner_pos = ir.find("call void @sp_f_0_Inner___del__(ptr").unwrap();
    assert!(outer_pos < inner_pos);
}

#[test]
fn emits_parent_destructor_chain_after_own_destructor() {
    let (void_type, child_type, child_var_borrow) = (0, 1, 2);
    let program = MirProgram {
        types: vec![
            MirType::Void,
            MirType::Struct { def_id: 0 },
            MirType::Borrow {
                inner: child_type,
                mutable: true,
            },
        ],
        type_defs: vec![make_struct_def(0, "Child", vec![], Some(0), vec![1], true)],
        functions: vec![
            make_empty_dtor(0, "Child.__del__", 0, void_type, child_var_borrow),
            make_empty_dtor(1, "Parent.__del__", 0, void_type, child_var_borrow),
            MirFunction {
                id: 2,
                name: "drop_child".to_string(),
                kind: FuncKind::Normal,
                params: Vec::new(),
                return_type: void_type,
                locals: vec![
                    LocalDecl::temp(0, void_type),
                    LocalDecl::named(1, "c", child_type, false),
                ],
                blocks: vec![BasicBlock {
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
                        Statement::Drop {
                            lvalue: Lvalue::local(1),
                            flag: None,
                            span: MirSpan::empty(),
                        },
                    ],
                    terminator: Terminator::Return,
                }],
                span: MirSpan::empty(),
            },
        ],
        ..Default::default()
    };
    let ir = TextLlvmEmitter::default()
        .emit_module(&program, "parent_dtor.smir.json")
        .unwrap();
    let child_pos = ir.find("call void @sp_f_0_Child___del__").unwrap();
    let parent_pos = ir.find("call void @sp_f_1_Parent___del__").unwrap();
    assert!(child_pos < parent_pos);
    // Empty struct has size 0, so parameter omits `dereferenceable(0)`.
    assert!(!ir.contains("dereferenceable(0)"));
}
