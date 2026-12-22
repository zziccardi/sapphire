use super::*;
use crate::ir::{BasicBlock, LocalDecl, MirSpan, SwitchTarget, MIR_SCHEMA_VERSION};
use crate::types::TraitMethodSig;

#[test]
fn prints_sapphire_aligned_syntax() {
    let prog = MirProgram {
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
                LocalDecl {
                    id: 0,
                    name: None,
                    type_id: 0,
                    mutable: true,
                    is_borrowed_local: false,
                    needs_drop: false,
                    span: MirSpan::default(),
                },
                LocalDecl {
                    id: 1,
                    name: Some("self".to_string()),
                    type_id: 4,
                    mutable: false,
                    is_borrowed_local: false,
                    needs_drop: false,
                    span: MirSpan::default(),
                },
                LocalDecl {
                    id: 2,
                    name: Some("flag".to_string()),
                    type_id: 1,
                    mutable: true,
                    is_borrowed_local: false,
                    needs_drop: false,
                    span: MirSpan::default(),
                },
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
                            lvalue: Lvalue {
                                local: 2,
                                projections: vec![],
                            },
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
                            lvalue: Lvalue {
                                local: 0,
                                projections: vec![],
                            },
                            rvalue: Rvalue::Use {
                                operand: Operand::Const {
                                    value: ConstValue::Int { value: 0 },
                                    type_id: 0,
                                },
                            },
                            span: MirSpan::default(),
                        },
                        Statement::Drop {
                            lvalue: Lvalue {
                                local: 1,
                                projections: vec![],
                            },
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

    let text = print_mir(&prog);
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
