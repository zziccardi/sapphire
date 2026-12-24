use sapphire_mir::{
    AggregateKind, BasicBlock, Callee, ConstValue, FieldDef, FuncKind, LocalDecl, Lvalue,
    MirFunction, MirProgram, MirSpan, MirType, MirTypeDef, Operand, Projection, Rvalue, Statement,
    Terminator, TypeDefKind,
};

use crate::{IrEmitter, TextLlvmEmitter};

fn build_collections_program() -> MirProgram {
    // Type table:
    // 0: Int, 1: String, 2: Void, 3: Array<Int>, 4: Map<String, Optional<Boxed>>,
    // 5: Struct Boxed { tag: Int, label: String }, 6: Optional<Boxed>,
    // 7: FixedArray<Int, 2>, 8: Bool
    MirProgram {
        types: vec![
            MirType::Int,
            MirType::String,
            MirType::Void,
            MirType::Array { elem: 0 },
            MirType::Map { key: 1, value: 6 },
            MirType::Struct { def_id: 0 },
            MirType::Optional { inner: 5 },
            MirType::FixedArray { elem: 0, length: 2 },
            MirType::Bool,
        ],
        type_defs: vec![MirTypeDef {
            id: 0,
            name: "Boxed".to_string(),
            kind: TypeDefKind::Struct {
                fields: vec![
                    FieldDef {
                        name: "tag".to_string(),
                        type_id: 0,
                        mutable: true,
                    },
                    FieldDef {
                        name: "label".to_string(),
                        type_id: 1,
                        mutable: true,
                    },
                ],
                destructor: None,
                parent_destructors: Vec::new(),
                has_diamond_destructor: false,
                copy_hook: None,
                traits: Vec::new(),
            },
        }],
        functions: vec![MirFunction {
            id: 0,
            name: "test_collections_ir".to_string(),
            kind: FuncKind::Test,
            params: Vec::new(),
            return_type: 0,
            locals: vec![
                LocalDecl::temp(0, 0),
                LocalDecl::temp(1, 3),
                LocalDecl::temp(2, 4),
                LocalDecl::temp(3, 7),
                LocalDecl::temp(4, 0),
                LocalDecl::temp(5, 2),
                LocalDecl::temp(6, 0),
            ],
            blocks: build_collections_blocks(),
            span: MirSpan::empty(),
        }],
        ..Default::default()
    }
}

fn build_fixed_array_block() -> BasicBlock {
    BasicBlock {
        id: 0,
        statements: vec![
            Statement::Assign {
                lvalue: Lvalue::local(3),
                rvalue: Rvalue::Aggregate {
                    aggregate_kind: AggregateKind::FixedArray {
                        elem_type: 0,
                        length: 2,
                    },
                    fields: vec![
                        Operand::Const {
                            value: ConstValue::Int { value: 10 },
                            type_id: 0,
                        },
                        Operand::Const {
                            value: ConstValue::Int { value: 20 },
                            type_id: 0,
                        },
                    ],
                },
                span: MirSpan::empty(),
            },
            Statement::Assign {
                lvalue: Lvalue::local(4),
                rvalue: Rvalue::Use {
                    operand: Operand::Const {
                        value: ConstValue::Int { value: 1 },
                        type_id: 0,
                    },
                },
                span: MirSpan::empty(),
            },
            Statement::Assign {
                lvalue: Lvalue::local(6),
                rvalue: Rvalue::Use {
                    operand: Operand::Copy {
                        lvalue: Lvalue {
                            local: 3,
                            projections: vec![Projection::Index { local: 4 }],
                            global_id: None,
                        },
                    },
                },
                span: MirSpan::empty(),
            },
        ],
        terminator: Terminator::Call {
            callee: Callee::Intrinsic {
                name: "Array.from_fixed".to_string(),
            },
            args: vec![Operand::Borrow {
                lvalue: Lvalue::local(3),
            }],
            dest: Lvalue::local(1),
            next_block: 1,
            span: MirSpan::empty(),
        },
    }
}

fn build_collections_blocks() -> Vec<BasicBlock> {
    vec![
        build_fixed_array_block(),
        BasicBlock {
            id: 1,
            statements: Vec::new(),
            terminator: Terminator::Call {
                callee: Callee::Intrinsic {
                    name: "Map.init".to_string(),
                },
                args: Vec::new(),
                dest: Lvalue::local(2),
                next_block: 2,
                span: MirSpan::empty(),
            },
        },
        BasicBlock {
            id: 2,
            statements: Vec::new(),
            terminator: Terminator::Call {
                callee: Callee::Intrinsic {
                    name: "Array.size".to_string(),
                },
                args: vec![Operand::Borrow {
                    lvalue: Lvalue::local(1),
                }],
                dest: Lvalue::local(0),
                next_block: 3,
                span: MirSpan::empty(),
            },
        },
        BasicBlock {
            id: 3,
            statements: vec![
                Statement::Drop {
                    lvalue: Lvalue::local(2),
                    flag: None,
                    span: MirSpan::empty(),
                },
                Statement::Drop {
                    lvalue: Lvalue::local(1),
                    flag: None,
                    span: MirSpan::empty(),
                },
            ],
            terminator: Terminator::Return,
        },
    ]
}

#[test]
fn emits_type_descs_composite_thunks_fixed_array_bounds_and_collection_drops() {
    let program = build_collections_program();
    let emitter = TextLlvmEmitter {
        target_triple: None,
        emit_test_harness: false,
    };
    let ir = emitter
        .emit_module(&program, "collections.smir.json")
        .unwrap();

    // FixedArray bounds-checked index getelementptr and Array.from_fixed call.
    assert!(ir.contains("icmp sge i64"), "{ir}");
    assert!(ir.contains("icmp slt i64"), "{ir}");
    assert!(ir.contains("call ptr @sp_array_from_raw("), "{ir}");
    assert!(ir.contains("call i64 @sp_array_size("), "{ir}");

    // Map init with SpTypeDesc globals and synthesized Optional<Struct> thunks
    // emitted after `%sp.s_0_Boxed` struct typedefs.
    assert!(ir.contains("call ptr @sp_map_new("), "{ir}");
    assert!(
        ir.contains("@sp.td.0 = private unnamed_addr constant"),
        "{ir}"
    );
    assert!(
        ir.contains("@sp.td.1 = private unnamed_addr constant"),
        "{ir}"
    );
    assert!(
        ir.contains("@sp.td.6 = private unnamed_addr constant"),
        "{ir}"
    );
    assert!(ir.contains("define internal void @sp.td_retain_6("), "{ir}");
    assert!(
        ir.contains("define internal void @sp.td_release_6("),
        "{ir}"
    );
    assert!(ir.contains("define internal void @sp.td_retain_5("), "{ir}");
    assert!(
        ir.contains("define internal void @sp.td_release_5("),
        "{ir}"
    );
    assert!(ir.contains("call void @sp_map_release("), "{ir}");
    assert!(ir.contains("call void @sp_array_release("), "{ir}");

    // Struct type definitions must precede synthesized thunks referencing them.
    let typedef_pos = ir.find("%sp.s_0_Boxed = type").unwrap();
    let thunk_pos = ir.find("define internal void @sp.td_retain_5(").unwrap();
    assert!(typedef_pos < thunk_pos);

    assert_all_allocas_in_entry(&ir);

    // Composite `eq` thunks use `zeroext i1` to match Rust C-ABI `bool`.
    assert!(
        ir.contains("define internal zeroext i1 @sp.td_eq_6("),
        "{ir}"
    );
    assert!(
        ir.contains("define internal zeroext i1 @sp.td_eq_5("),
        "{ir}"
    );
}

fn assert_all_allocas_in_entry(ir: &str) {
    // Every emitted `alloca` must live in a function's `entry:` block so loops
    // cannot exhaust the stack.
    let mut in_entry = false;
    for line in ir.lines() {
        let trimmed = line.trim();
        if trimmed.starts_with("define ") {
            in_entry = false;
        } else if trimmed == "entry:" {
            in_entry = true;
        } else if trimmed.ends_with(':') && !trimmed.starts_with(';') {
            in_entry = false;
        } else if trimmed.contains("= alloca ") {
            assert!(in_entry, "found non-entry alloca: {trimmed}");
        }
    }
}
