use sapphire_mir::{
    AggregateKind, BasicBlock, Callee, ConstValue, FieldDef, FuncKind, LocalDecl, Lvalue,
    MirFunction, MirGlobal, MirProgram, MirSpan, MirType, MirTypeDef, Operand, Projection, Rvalue,
    Statement, Terminator, TypeDefKind, MIR_SCHEMA_VERSION,
};

use crate::emitter::{IrEmitter, TextLlvmEmitter};

fn assign(lvalue: Lvalue, rvalue: Rvalue) -> Statement {
    Statement::Assign {
        lvalue,
        rvalue,
        span: MirSpan::default(),
    }
}

fn vec2_struct_def(id: u32, copy_hook: Option<u32>) -> MirTypeDef {
    MirTypeDef {
        id,
        name: "Vec2".to_string(),
        kind: TypeDefKind::Struct {
            fields: vec![
                FieldDef {
                    name: "x".to_string(),
                    type_id: 1,
                    mutable: true,
                },
                FieldDef {
                    name: "y".to_string(),
                    type_id: 2,
                    mutable: false,
                },
            ],
            destructor: None,
            parent_destructors: vec![],
            copy_hook,
            traits: vec![],
            has_diamond_destructor: false,
        },
    }
}

fn build_bump_x_fn() -> MirFunction {
    // Takes `borrow var Vec2` (_1) and reads/writes `_1.*.0`.
    let deref_x = Lvalue {
        local: 1,
        projections: vec![Projection::Deref, Projection::Field { index: 0 }],
        global_id: None,
    };
    MirFunction {
        id: 0,
        name: "Vec2.bump_x".to_string(),
        kind: FuncKind::Normal,
        params: vec![1],
        return_type: 1,
        locals: vec![LocalDecl::temp(0, 1), LocalDecl::named(1, "self", 4, false)],
        blocks: vec![BasicBlock {
            id: 0,
            statements: vec![
                assign(
                    deref_x.clone(),
                    Rvalue::Use {
                        operand: Operand::Const {
                            value: ConstValue::Int { value: 42 },
                            type_id: 1,
                        },
                    },
                ),
                assign(
                    Lvalue::local(0),
                    Rvalue::Use {
                        operand: Operand::Copy { lvalue: deref_x },
                    },
                ),
            ],
            terminator: Terminator::Return,
        }],
        span: MirSpan::default(),
    }
}

fn build_struct_driver_fn() -> MirFunction {
    MirFunction {
        id: 1,
        name: "test_struct".to_string(),
        kind: FuncKind::Test,
        params: vec![],
        return_type: 1,
        locals: vec![
            LocalDecl::temp(0, 1),
            LocalDecl::named(1, "pos", 3, true),
            LocalDecl::named(2, "dup", 3, false),
        ],
        blocks: vec![
            BasicBlock {
                id: 0,
                statements: vec![
                    assign(
                        Lvalue::local(1),
                        Rvalue::Aggregate {
                            aggregate_kind: AggregateKind::Struct { def_id: 0 },
                            fields: vec![
                                Operand::Const {
                                    value: ConstValue::Int { value: 7 },
                                    type_id: 1,
                                },
                                Operand::Const {
                                    value: ConstValue::Bool { value: true },
                                    type_id: 2,
                                },
                            ],
                        },
                    ),
                    assign(
                        Lvalue::local(2),
                        Rvalue::ExplicitCopy {
                            lvalue: Lvalue::local(1),
                        },
                    ),
                ],
                terminator: Terminator::Call {
                    callee: Callee::Direct { func_id: 0 },
                    args: vec![Operand::BorrowVar {
                        lvalue: Lvalue::local(1),
                    }],
                    dest: Lvalue::local(0),
                    next_block: 1,
                    span: MirSpan::default(),
                },
            },
            BasicBlock {
                id: 1,
                statements: vec![],
                terminator: Terminator::Return,
            },
        ],
        span: MirSpan::default(),
    }
}

#[test]
fn emits_struct_typedef_gep_borrow_deref_and_flat_copy() {
    let program = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![
            MirType::Void,
            MirType::Int,
            MirType::Bool,
            MirType::Struct { def_id: 0 },
            MirType::Borrow {
                inner: 3,
                mutable: true,
            },
        ],
        type_defs: vec![vec2_struct_def(0, None)],
        functions: vec![build_bump_x_fn(), build_struct_driver_fn()],
        ..Default::default()
    };

    let ir = TextLlvmEmitter::default()
        .emit_module(&program, "struct_demo")
        .expect("emit module");
    for expected in [
        "%sp.s_0_Vec2 = type { i64, i8 }",
        "getelementptr inbounds %sp.s_0_Vec2, ptr %loc_1, i32 0, i32 0",
        "getelementptr inbounds %sp.s_0_Vec2, ptr %loc_1, i32 0, i32 1",
        "load ptr, ptr %loc_1",
        "load %sp.s_0_Vec2, ptr %loc_1",
        "call i64 @sp_f_0_Vec2_bump_x(ptr %loc_1)",
    ] {
        assert!(ir.contains(expected), "missing `{expected}` in:\n{ir}");
    }
}

#[test]
fn emits_explicit_copy_hook_call_and_init_globals_startup() {
    let copy_fn = MirFunction {
        id: 0,
        name: "Vec2.__copy__".to_string(),
        kind: FuncKind::Normal,
        params: vec![1],
        return_type: 3,
        locals: vec![LocalDecl::temp(0, 3), LocalDecl::named(1, "self", 4, false)],
        blocks: vec![BasicBlock {
            id: 0,
            statements: vec![assign(
                Lvalue::local(0),
                Rvalue::Use {
                    operand: Operand::Copy {
                        lvalue: Lvalue {
                            local: 1,
                            projections: vec![Projection::Deref],
                            global_id: None,
                        },
                    },
                },
            )],
            terminator: Terminator::Return,
        }],
        span: MirSpan::default(),
    };
    let init_fn = MirFunction {
        id: 1,
        name: "__sapphire_init_globals".to_string(),
        kind: FuncKind::Normal,
        params: vec![],
        return_type: 0,
        locals: vec![LocalDecl::temp(0, 0)],
        blocks: vec![BasicBlock {
            id: 0,
            statements: vec![],
            terminator: Terminator::Return,
        }],
        span: MirSpan::default(),
    };
    let test_fn = build_struct_driver_fn_with_id(2);
    let program = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![
            MirType::Void,
            MirType::Int,
            MirType::Bool,
            MirType::Struct { def_id: 0 },
            MirType::Borrow {
                inner: 3,
                mutable: false,
            },
        ],
        type_defs: vec![vec2_struct_def(0, Some(0))],
        globals: vec![MirGlobal {
            id: 0,
            name: "ORIGIN".to_string(),
            type_id: 3,
            mutable: false,
            initializer: None,
            span: MirSpan::default(),
        }],
        functions: vec![copy_fn, init_fn, test_fn],
        init_globals: Some(1),
        ..Default::default()
    };

    let emitter = TextLlvmEmitter {
        emit_test_harness: true,
        ..Default::default()
    };
    let ir = emitter
        .emit_module(&program, "copy_init_demo")
        .expect("emit harness");
    for expected in [
        "@sp_g_0_ORIGIN = internal global %sp.s_0_Vec2 zeroinitializer",
        "call %sp.s_0_Vec2 @sp_f_0_Vec2___copy__(ptr %loc_1)",
        "call void @sp_f_1___sapphire_init_globals()",
    ] {
        assert!(ir.contains(expected), "missing `{expected}` in:\n{ir}");
    }
}

fn build_struct_driver_fn_with_id(id: u32) -> MirFunction {
    MirFunction {
        id,
        name: "test_copy".to_string(),
        kind: FuncKind::Test,
        params: vec![],
        return_type: 1,
        locals: vec![
            LocalDecl::temp(0, 1),
            LocalDecl::named(1, "pos", 3, false),
            LocalDecl::named(2, "dup", 3, false),
        ],
        blocks: vec![BasicBlock {
            id: 0,
            statements: vec![
                assign(
                    Lvalue::local(2),
                    Rvalue::ExplicitCopy {
                        lvalue: Lvalue::local(1),
                    },
                ),
                assign(
                    Lvalue::local(0),
                    Rvalue::Use {
                        operand: Operand::Const {
                            value: ConstValue::Int { value: 0 },
                            type_id: 1,
                        },
                    },
                ),
            ],
            terminator: Terminator::Return,
        }],
        span: MirSpan::default(),
    }
}

#[test]
fn emits_std_math_abs_intrinsic_for_int_and_float() {
    let func = MirFunction {
        id: 0,
        name: "abs_check".to_string(),
        kind: FuncKind::Normal,
        params: vec![1, 2],
        return_type: 1,
        locals: vec![
            LocalDecl::temp(0, 1),
            LocalDecl::named(1, "num", 1, false),
            LocalDecl::named(2, "flt", 2, false),
            LocalDecl::temp(3, 2),
        ],
        blocks: vec![
            BasicBlock {
                id: 0,
                statements: vec![],
                terminator: Terminator::Call {
                    callee: Callee::Intrinsic {
                        name: "StdMath.abs".to_string(),
                    },
                    args: vec![Operand::Copy {
                        lvalue: Lvalue::local(1),
                    }],
                    dest: Lvalue::local(0),
                    next_block: 1,
                    span: MirSpan::default(),
                },
            },
            BasicBlock {
                id: 1,
                statements: vec![],
                terminator: Terminator::Call {
                    callee: Callee::Intrinsic {
                        name: "StdMath.abs".to_string(),
                    },
                    args: vec![Operand::Copy {
                        lvalue: Lvalue::local(2),
                    }],
                    dest: Lvalue::local(3),
                    next_block: 2,
                    span: MirSpan::default(),
                },
            },
            BasicBlock {
                id: 2,
                statements: vec![],
                terminator: Terminator::Return,
            },
        ],
        span: MirSpan::default(),
    };
    let program = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![MirType::Void, MirType::Int, MirType::Float],
        functions: vec![func],
        ..Default::default()
    };

    let ir = TextLlvmEmitter::default()
        .emit_module(&program, "abs_demo")
        .expect("emit module");
    for expected in [
        "icmp slt i64",
        "select i1",
        "bitcast double",
        "9223372036854775807",
        "bitcast i64",
    ] {
        assert!(ir.contains(expected), "missing `{expected}` in:\n{ir}");
    }
}
