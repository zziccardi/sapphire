use std::fs;
use std::process::Command;
use std::time::{SystemTime, UNIX_EPOCH};

use sapphire_mir::{
    BasicBlock, ConstValue, FuncKind, LocalDecl, Lvalue, MirFunction, MirSpan, MirType, Operand,
    Rvalue, Statement, Terminator, MIR_SCHEMA_VERSION,
};

use super::*;

fn temp_path(label: &str, ext: &str) -> String {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .expect("system time")
        .as_nanos();
    let pid = std::process::id();
    let path = env::temp_dir().join(format!("sapphire_native_{label}_{pid}_{nanos}.{ext}"));
    path.to_string_lossy().into_owned()
}

#[test]
fn cli_verify_print_roundtrip_and_emit_ll() {
    let path = temp_path("ok", "smir.json");
    let raw = serde_json::to_string_pretty(&MirProgram::default()).expect("serialize");
    fs::write(&path, raw).expect("write temp mir");

    let verify_out = run_cli(&[
        "sapphire-native".to_string(),
        "verify".to_string(),
        path.clone(),
    ])
    .expect("verify");
    assert_eq!(verify_out, "");

    let print_out = run_cli(&[
        "sapphire-native".to_string(),
        "print".to_string(),
        path.clone(),
    ])
    .expect("print");
    assert_eq!(print_out, "mir_version 0.1.0;\n");

    let rt_out = run_cli(&[
        "sapphire-native".to_string(),
        "roundtrip".to_string(),
        path.clone(),
    ])
    .expect("roundtrip");
    assert!(rt_out.contains("\"schema_version\": \"0.1.0\""));

    let ll_out = run_cli(&[
        "sapphire-native".to_string(),
        "emit-ll".to_string(),
        path.clone(),
    ])
    .expect("emit-ll");
    assert!(ll_out.contains("ModuleID"));

    let _ = fs::remove_file(&path);
}

#[test]
fn cli_builds_and_executes_native_test_binary() {
    let prog = MirProgram {
        schema_version: MIR_SCHEMA_VERSION.to_string(),
        types: vec![MirType::Int],
        type_defs: vec![],
        globals: vec![],
        init_globals: None,
        functions: vec![MirFunction {
            id: 0,
            name: "test_forty_two".to_string(),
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
        entry_point: None,
    };

    let mir_path = temp_path("build_test", "smir.json");
    let bin_path = temp_path("build_test", "bin");
    fs::write(
        &mir_path,
        serde_json::to_string_pretty(&prog).expect("serialize"),
    )
    .expect("write mir");

    run_cli(&[
        "sapphire-native".to_string(),
        "build".to_string(),
        mir_path.clone(),
        "-o".to_string(),
        bin_path.clone(),
        "--test".to_string(),
        "--opt".to_string(),
        "2".to_string(),
    ])
    .expect("build native binary");

    let run = Command::new(&bin_path).output().expect("execute binary");
    assert!(run.status.success());
    let stdout = String::from_utf8_lossy(&run.stdout);
    assert_eq!(stdout.trim(), "{\"test_forty_two\": 42}");

    let _ = fs::remove_file(&mir_path);
    let _ = fs::remove_file(&bin_path);
}

#[test]
fn cli_rejects_bad_usage_and_unknown_command() {
    assert!(run_cli(&["sapphire-native".to_string()]).is_err());
    let path = temp_path("bad_cmd", "smir.json");
    let raw = serde_json::to_string(&MirProgram::default()).expect("serialize");
    fs::write(&path, raw).expect("write temp mir");
    let err = run_cli(&[
        "sapphire-native".to_string(),
        "bogus".to_string(),
        path.clone(),
    ])
    .unwrap_err();
    assert!(err.contains("unknown subcommand"));
    let _ = fs::remove_file(&path);
}
