use std::fs;
use std::time::{SystemTime, UNIX_EPOCH};

use super::*;

fn temp_mir_path(label: &str) -> String {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .expect("system time")
        .as_nanos();
    let path = env::temp_dir().join(format!("sapphire_native_{label}_{nanos}.smir.json"));
    path.to_string_lossy().into_owned()
}

#[test]
fn cli_verify_print_roundtrip_and_emit_ll() {
    let path = temp_mir_path("ok");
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
fn cli_rejects_bad_usage_and_unknown_command() {
    assert!(run_cli(&["sapphire-native".to_string()]).is_err());
    let path = temp_mir_path("bad_cmd");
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
