use super::*;

#[test]
fn default_program_uses_semver_version() {
    let prog = MirProgram::default();
    assert_eq!(prog.schema_version, MIR_SCHEMA_VERSION);
    let parts: Vec<&str> = prog.schema_version.split('.').collect();
    assert_eq!(parts.len(), 3);
    assert!(parts.iter().all(|p| p.parse::<u32>().is_ok()));
}

#[test]
fn program_json_round_trip() {
    let prog = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![MirType::Int],
        type_defs: vec![],
        globals: vec![MirGlobal {
            id: 0,
            name: "ANSWER".to_string(),
            type_id: 0,
            mutable: false,
            initializer: Some(ConstValue::Int { value: 42 }),
            span: MirSpan::default(),
        }],
        init_globals: None,
        functions: vec![MirFunction {
            id: 0,
            name: "answer".to_string(),
            kind: FuncKind::Test,
            params: vec![],
            return_type: 0,
            locals: vec![LocalDecl {
                id: 0,
                name: None,
                type_id: 0,
                mutable: true,
                is_borrowed_local: false,
                needs_drop: false,
                span: MirSpan::default(),
            }],
            blocks: vec![BasicBlock {
                id: 0,
                statements: vec![Statement::Assign {
                    lvalue: Lvalue {
                        local: 0,
                        projections: vec![],
                    },
                    rvalue: Rvalue::Use {
                        operand: Operand::Const {
                            value: ConstValue::Int { value: 42 },
                            type_id: 0,
                        },
                    },
                    span: MirSpan::default(),
                }],
                terminator: Terminator::Return,
            }],
            span: MirSpan::default(),
        }],
        entry_point: Some(0),
    };
    let raw = serde_json::to_string_pretty(&prog).expect("serialize");
    let decoded: MirProgram = serde_json::from_str(&raw).expect("deserialize");
    assert_eq!(decoded, prog);
}
