use super::*;

#[test]
fn default_program_uses_semver_version() {
    let program = MirProgram::default();
    assert_eq!(program.schema_version, MIR_SCHEMA_VERSION);
    let parts: Vec<&str> = program.schema_version.split('.').collect();
    assert_eq!(parts.len(), 3);
    let parsed: Vec<u32> = parts
        .iter()
        .map(|part| part.parse::<u32>().expect("numeric SemVer part"))
        .collect();
    assert_eq!(parsed[0], MIR_SCHEMA_MAJOR);
}

#[test]
fn program_json_round_trip() {
    let program = MirProgram {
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
            locals: vec![LocalDecl::temp(0, 0)],
            blocks: vec![BasicBlock {
                id: 0,
                statements: vec![Statement::Assign {
                    lvalue: Lvalue::local(0),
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
    let raw = serde_json::to_string_pretty(&program).expect("serialize");
    let decoded: MirProgram = serde_json::from_str(&raw).expect("deserialize");
    assert_eq!(decoded, program);
}
