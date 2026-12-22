use super::*;
use crate::ir::{
    AggregateKind, BasicBlock, Callee, CloneOverride, FuncKind, LocalDecl, Lvalue, MirFunction,
    MirGlobal, MirProgram, MirSpan, Operand, Projection, Rvalue, Statement, SwitchTarget,
    Terminator, MIR_SCHEMA_VERSION,
};
use crate::types::{
    ConstValue, EnumVariantDef, FieldDef, MirType, MirTypeDef, ReceiverKind, TraitMethodSig,
    TypeDefKind,
};

#[test]
fn prints_sapphire_aligned_syntax() {
    let program = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![
            MirType::Int,
            MirType::Bool,
            MirType::String,
            MirType::Struct { def_id: 0 },
            MirType::Borrow {
                inner: 3,
                mutable: true,
            },
        ],
        type_defs: vec![
            MirTypeDef {
                id: 0,
                name: "File".to_string(),
                kind: TypeDefKind::Struct {
                    fields: vec![FieldDef {
                        name: "fd".to_string(),
                        type_id: 0,
                        mutable: true,
                    }],
                    destructor: Some(0),
                    copy_hook: None,
                    has_diamond_destructor: true,
                    parent_destructors: vec![],
                    traits: vec![],
                },
            },
            MirTypeDef {
                id: 1,
                name: "Combatant".to_string(),
                kind: TypeDefKind::Trait {
                    is_arena_safe: true,
                    methods: vec![TraitMethodSig {
                        name: "get_hp".to_string(),
                        receiver_kind: ReceiverKind::Immutable,
                        params: vec![],
                        return_type: 0,
                    }],
                    implementors: vec![0],
                },
            },
        ],
        globals: vec![MirGlobal {
            id: 0,
            name: "TILE_SIZE".to_string(),
            type_id: 0,
            mutable: false,
            initializer: Some(ConstValue::Int { value: 32 }),
            span: MirSpan::default(),
        }],
        init_globals: None,
        functions: vec![MirFunction {
            id: 0,
            name: "File.__del__".to_string(),
            kind: FuncKind::Destructor { owner: 0 },
            params: vec![1],
            return_type: 0,
            locals: vec![
                LocalDecl::temp(0, 0),
                LocalDecl::named(1, "self", 4, false),
                LocalDecl::named(2, "flag", 1, true),
            ],
            blocks: vec![
                BasicBlock {
                    id: 0,
                    statements: vec![
                        Statement::StartLocal { local: 2 },
                        Statement::SetDropFlag {
                            flag: 2,
                            active: true,
                        },
                        Statement::NoOp,
                    ],
                    terminator: Terminator::Switch {
                        value: Operand::Copy {
                            lvalue: Lvalue::local(2),
                        },
                        targets: vec![SwitchTarget {
                            value: 1,
                            target: 1,
                        }],
                        otherwise: 1,
                    },
                },
                BasicBlock {
                    id: 1,
                    statements: vec![
                        Statement::Assign {
                            lvalue: Lvalue::local(0),
                            rvalue: Rvalue::Use {
                                operand: Operand::Const {
                                    value: ConstValue::Int { value: 0 },
                                    type_id: 0,
                                },
                            },
                            span: MirSpan::default(),
                        },
                        Statement::Drop {
                            lvalue: Lvalue::local(1),
                            flag: Some(2),
                            span: MirSpan::default(),
                        },
                        Statement::EndLocal { local: 2 },
                    ],
                    terminator: Terminator::Return,
                },
            ],
            span: MirSpan::default(),
        }],
        entry_point: None,
    };

    let text = print_mir(&program);
    assert!(text.contains("mir_version 0.1.0;"));
    assert!(text.contains("struct File [dtor: File.__del__, diamond_dtor] { fd: int };"));
    assert!(text.contains("trait Combatant [arena_safe, impls: File] {"));
    assert!(text.contains("dtor func File.__del__(_1: borrow var File): int {"));
    assert!(text.contains("start _2;"));
    assert!(text.contains("drop_flag _2 = true;"));
    assert!(text.contains("noop;"));
    assert!(text.contains("switch copy _2 { true -> bb1, ... -> bb1 };"));
    assert!(text.contains("drop _1 if _2;"));
    assert!(text.contains("end _2;"));
}

#[test]
fn prints_globals_protos_enums_projections_and_all_callees() {
    let program = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![
            MirType::Void,                              // 0
            MirType::Int,                               // 1
            MirType::String,                            // 2
            MirType::Arena,                             // 3
            MirType::Proto { def_id: 1 },               // 4
            MirType::Optional { inner: 1 },             // 5
            MirType::Array { elem: 1 },                 // 6
            MirType::Ref { inner: 1 },                  // 7
            MirType::TraitUnion { def_id: 3 },          // 8
            MirType::MultiReturn { types: vec![1, 1] }, // 9
            MirType::Function {
                params: vec![],
                return_type: 0,
            }, // 10
        ],
        type_defs: vec![
            MirTypeDef {
                id: 0,
                name: "BaseMob".to_string(),
                kind: TypeDefKind::Proto {
                    fields: vec![FieldDef {
                        name: "hp".to_string(),
                        type_id: 1,
                        mutable: true,
                    }],
                    parent: None,
                    destructor: None,
                    traits: vec![],
                },
            },
            MirTypeDef {
                id: 1,
                name: "Goblin".to_string(),
                kind: TypeDefKind::Proto {
                    fields: vec![FieldDef {
                        name: "hp".to_string(),
                        type_id: 1,
                        mutable: true,
                    }],
                    parent: Some(0),
                    destructor: None,
                    traits: vec![],
                },
            },
            MirTypeDef {
                id: 2,
                name: "Color".to_string(),
                kind: TypeDefKind::Enum {
                    is_string_backed: true,
                    variants: vec![EnumVariantDef {
                        name: "RED".to_string(),
                        value: ConstValue::String {
                            value: "red".to_string(),
                        },
                    }],
                },
            },
            MirTypeDef {
                id: 3,
                name: "Actor".to_string(),
                kind: TypeDefKind::Trait {
                    is_arena_safe: true,
                    methods: vec![TraitMethodSig {
                        name: "act".to_string(),
                        receiver_kind: ReceiverKind::Mutable,
                        params: vec![],
                        return_type: 0,
                    }],
                    implementors: vec![1],
                },
            },
        ],
        globals: vec![
            MirGlobal {
                id: 0,
                name: "LIMIT".to_string(),
                type_id: 1,
                mutable: false,
                initializer: Some(ConstValue::Int { value: 10 }),
                span: MirSpan::default(),
            },
            MirGlobal {
                id: 1,
                name: "COUNT".to_string(),
                type_id: 1,
                mutable: true,
                initializer: None,
                span: MirSpan::default(),
            },
        ],
        init_globals: None,
        functions: vec![
            MirFunction {
                id: 0,
                name: "puts_ext".to_string(),
                kind: FuncKind::ExternC {
                    symbol: "puts".to_string(),
                },
                params: vec![],
                return_type: 0,
                locals: vec![],
                blocks: vec![],
                span: MirSpan::default(),
            },
            MirFunction {
                id: 1,
                name: "showcase".to_string(),
                kind: FuncKind::Normal,
                params: vec![],
                return_type: 9,
                locals: vec![
                    LocalDecl::temp(0, 9),
                    LocalDecl::named(1, "idx", 1, false),
                    LocalDecl::named(2, "arena", 3, true),
                    LocalDecl::named(3, "mob", 4, true),
                    LocalDecl::named(4, "opt", 5, true),
                    LocalDecl::named(5, "arr", 6, true),
                    LocalDecl::named(6, "boxed", 7, true),
                    LocalDecl::named(7, "actor", 8, true),
                    LocalDecl::named(8, "cb", 10, false),
                    LocalDecl::temp(9, 0),
                ],
                blocks: vec![
                    BasicBlock {
                        id: 0,
                        statements: vec![
                            Statement::Assign {
                                lvalue: Lvalue::local(3),
                                rvalue: Rvalue::CloneProto {
                                    proto: Operand::Borrow {
                                        lvalue: Lvalue::local(3),
                                    },
                                    arena: Some(Lvalue::local(2)),
                                    overrides: vec![CloneOverride {
                                        field_index: 0,
                                        value: Operand::Const {
                                            value: ConstValue::Int { value: 25 },
                                            type_id: 1,
                                        },
                                    }],
                                },
                                span: MirSpan::default(),
                            },
                            Statement::Assign {
                                lvalue: Lvalue {
                                    local: 4,
                                    projections: vec![Projection::UnwrapOptional],
                                    global_id: None,
                                },
                                rvalue: Rvalue::Use {
                                    operand: Operand::Copy {
                                        lvalue: Lvalue {
                                            local: 6,
                                            projections: vec![Projection::Deref],
                                            global_id: None,
                                        },
                                    },
                                },
                                span: MirSpan::default(),
                            },
                            Statement::Assign {
                                lvalue: Lvalue {
                                    local: 5,
                                    projections: vec![Projection::Index { local: 1 }],
                                    global_id: None,
                                },
                                rvalue: Rvalue::Use {
                                    operand: Operand::Copy {
                                        lvalue: Lvalue {
                                            local: 7,
                                            projections: vec![
                                                Projection::TraitVariant { index: 0 },
                                                Projection::Field { index: 0 },
                                            ],
                                            global_id: None,
                                        },
                                    },
                                },
                                span: MirSpan::default(),
                            },
                            Statement::Assign {
                                lvalue: Lvalue::local(0),
                                rvalue: Rvalue::Aggregate {
                                    aggregate_kind: AggregateKind::MultiReturn,
                                    fields: vec![
                                        Operand::Copy {
                                            lvalue: Lvalue::global(0),
                                        },
                                        Operand::Copy {
                                            lvalue: Lvalue::global(1),
                                        },
                                    ],
                                },
                                span: MirSpan::default(),
                            },
                        ],
                        terminator: Terminator::Call {
                            callee: Callee::Direct { func_id: 0 },
                            args: vec![],
                            dest: Lvalue::local(9),
                            next_block: 1,
                            span: MirSpan::default(),
                        },
                    },
                    BasicBlock {
                        id: 1,
                        statements: vec![],
                        terminator: Terminator::Call {
                            callee: Callee::Indirect {
                                operand: Operand::Copy {
                                    lvalue: Lvalue::local(8),
                                },
                            },
                            args: vec![],
                            dest: Lvalue::local(9),
                            next_block: 2,
                            span: MirSpan::default(),
                        },
                    },
                    BasicBlock {
                        id: 2,
                        statements: vec![],
                        terminator: Terminator::Call {
                            callee: Callee::TraitMethod {
                                trait_def: 3,
                                method_index: 0,
                            },
                            args: vec![],
                            dest: Lvalue::local(9),
                            next_block: 3,
                            span: MirSpan::default(),
                        },
                    },
                    BasicBlock {
                        id: 3,
                        statements: vec![],
                        terminator: Terminator::Call {
                            callee: Callee::Intrinsic {
                                name: "Print".to_string(),
                            },
                            args: vec![],
                            dest: Lvalue::local(9),
                            next_block: 4,
                            span: MirSpan::default(),
                        },
                    },
                    BasicBlock {
                        id: 4,
                        statements: vec![],
                        terminator: Terminator::Call {
                            callee: Callee::ExternC {
                                symbol: "puts".to_string(),
                            },
                            args: vec![],
                            dest: Lvalue::local(9),
                            next_block: 5,
                            span: MirSpan::default(),
                        },
                    },
                    BasicBlock {
                        id: 5,
                        statements: vec![],
                        terminator: Terminator::Return,
                    },
                ],
                span: MirSpan::default(),
            },
        ],
        entry_point: None,
    };

    let text = print_mir(&program);
    assert!(text.contains("proto Goblin: BaseMob { hp: int };"));
    assert!(text.contains("enum Color: String { RED = \"red\" };"));
    assert!(text.contains("global let LIMIT: int = 10;"));
    assert!(text.contains("global var COUNT: int;"));
    assert!(text.contains("extern \"C\" func puts_ext(): void;"));
    assert!(text.contains("_3 = clone borrow _3 in _2 { hp = 25 };"));
    assert!(text.contains("(_4 as value) = copy *_6;"));
    assert!(text.contains("_5[_1] = copy (_7 as Goblin).hp;"));
    assert!(text.contains("_0 = return_pack(copy @LIMIT, copy @COUNT);"));
    assert!(text.contains("_9 = call puts_ext() -> bb1;"));
    assert!(text.contains("_9 = call (*_8)() -> bb2;"));
    assert!(text.contains("_9 = call Actor.act() -> bb3;"));
    assert!(text.contains("_9 = call @intrinsic(Print)() -> bb4;"));
    assert!(text.contains("_9 = call @extern(\"puts\")() -> bb5;"));
}
