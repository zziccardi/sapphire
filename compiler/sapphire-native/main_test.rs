use std::fs;
use std::process::Command;
use std::time::{SystemTime, UNIX_EPOCH};

use sapphire_mir::{
    BasicBlock, ConstValue, FuncKind, LocalDecl, Lvalue, MirFunction, MirSpan, MirType, Operand,
    Rvalue, Statement, Terminator, MIR_SCHEMA_VERSION,
};

use super::*;

/// RAII guard that removes a temporary test file on scope exit.
struct TempFileGuard {
    path: PathBuf,
}

impl TempFileGuard {
    const fn new(path: PathBuf) -> Self {
        Self { path }
    }

    fn path(&self) -> &Path {
        &self.path
    }
}

impl Drop for TempFileGuard {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.path);
    }
}

fn temp_file(label: &str, ext: &str) -> TempFileGuard {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .expect("system time")
        .as_nanos();
    let pid = std::process::id();
    let path = env::temp_dir().join(format!("sapphire_native_{label}_{pid}_{nanos}.{ext}"));
    TempFileGuard::new(path)
}

fn path_str(guard: &TempFileGuard) -> String {
    guard.path().to_string_lossy().into_owned()
}

fn sample_test_program() -> MirProgram {
    MirProgram {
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
        entry_point: None,
    }
}

#[test]
fn cli_verify_print_roundtrip_and_emit_ll() {
    let mir_file = temp_file("ok", "smir.json");
    let path = path_str(&mir_file);
    let raw = serde_json::to_string_pretty(&sample_test_program()).expect("serialize");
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
    assert!(print_out.contains("mir_version 0.1.0;"));
    assert!(print_out.contains("test func test_forty_two(): int"));

    let roundtrip_out = run_cli(&[
        "sapphire-native".to_string(),
        "roundtrip".to_string(),
        path.clone(),
    ])
    .expect("roundtrip");
    assert!(roundtrip_out.contains("\"schema_version\": \"0.1.0\""));

    let ll_out = run_cli(&[
        "sapphire-native".to_string(),
        "emit-ll".to_string(),
        "--test".to_string(),
        path,
    ])
    .expect("emit-ll --test");
    assert!(ll_out.contains("ModuleID"));
    assert!(ll_out.contains("define i32 @main(i32 %argc, ptr %argv)"));
}

#[test]
fn cli_builds_with_emit_ll_and_executes_native_test_binary() {
    let mir_file = temp_file("build_test", "smir.json");
    let ll_file = temp_file("build_test", "ll");
    let bin_file = temp_file("build_test", "bin");
    fs::write(
        mir_file.path(),
        serde_json::to_string_pretty(&sample_test_program()).expect("serialize"),
    )
    .expect("write mir");

    run_cli(&[
        "sapphire-native".to_string(),
        "build".to_string(),
        path_str(&mir_file),
        "-o".to_string(),
        path_str(&bin_file),
        "--emit-ll".to_string(),
        path_str(&ll_file),
        "--test".to_string(),
        "--opt".to_string(),
        "2".to_string(),
    ])
    .expect("build native binary");

    assert!(
        ll_file.path().is_file(),
        "expected --emit-ll file to persist"
    );
    let run = Command::new(bin_file.path())
        .output()
        .expect("execute binary");
    assert!(run.status.success());
    let stdout = String::from_utf8_lossy(&run.stdout);
    assert_eq!(stdout.trim(), "{\"test_forty_two\": 42}");
}

#[test]
fn cli_rejects_bad_usage_and_invalid_options_with_typed_errors() {
    let short_err = run_cli(&["sapphire-native".to_string()]).unwrap_err();
    assert!(matches!(short_err, CliError::Usage(_)));

    let mir_file = temp_file("bad_cmd", "smir.json");
    let path = path_str(&mir_file);
    let raw = serde_json::to_string(&MirProgram::default()).expect("serialize");
    fs::write(&path, raw).expect("write temp mir");

    let unknown_sub = run_cli(&[
        "sapphire-native".to_string(),
        "bogus".to_string(),
        path.clone(),
    ])
    .unwrap_err();
    assert!(matches!(unknown_sub, CliError::Usage(_)));
    assert!(unknown_sub.to_string().contains("unknown subcommand"));

    let missing_out = run_cli(&[
        "sapphire-native".to_string(),
        "build".to_string(),
        path.clone(),
    ])
    .unwrap_err();
    assert!(matches!(missing_out, CliError::Usage(_)));
    assert!(missing_out.to_string().contains("requires -o"));

    let bad_opt = run_cli(&[
        "sapphire-native".to_string(),
        "build".to_string(),
        path.clone(),
        "-o".to_string(),
        "/tmp/unused_out".to_string(),
        "--opt".to_string(),
        "9".to_string(),
    ])
    .unwrap_err();
    assert!(matches!(bad_opt, CliError::Usage(_)));
    assert!(bad_opt.to_string().contains("invalid --opt level '9'"));

    let unknown_flag = run_cli(&[
        "sapphire-native".to_string(),
        "build".to_string(),
        "--bogus-flag".to_string(),
        path.clone(),
    ])
    .unwrap_err();
    assert!(matches!(unknown_flag, CliError::Usage(_)));
    assert!(unknown_flag.to_string().contains("unknown build option"));

    let extra_positional = run_cli(&[
        "sapphire-native".to_string(),
        "emit-ll".to_string(),
        path.clone(),
        "extra.smir.json".to_string(),
    ])
    .unwrap_err();
    assert!(matches!(extra_positional, CliError::Usage(_)));
    assert!(extra_positional
        .to_string()
        .contains("unexpected argument 'extra.smir.json'"));
}

#[test]
fn cli_build_parses_release_flag_as_opt_two() {
    let parsed = BuildArgs::parse(&[
        "input.smir.json".to_string(),
        "-o".to_string(),
        "out_bin".to_string(),
        "--release".to_string(),
    ])
    .expect("parse --release");
    assert_eq!(parsed.opt_level, "2");
    assert_eq!(parsed.output_path, "out_bin");
    assert!(!parsed.emit_test);

    let default_parsed = BuildArgs::parse(&[
        "input.smir.json".to_string(),
        "-o".to_string(),
        "out_bin".to_string(),
    ])
    .expect("parse default opt");
    assert_eq!(default_parsed.opt_level, "0");
}

#[test]
fn cli_rejects_clang_flag_and_responsefile_injection_and_bad_sanitizers() {
    for bad in ["-Wl,--plugin=evil", "@response.rsp", ""] {
        let out_err = BuildArgs::parse(&[
            "input.smir.json".to_string(),
            "-o".to_string(),
            bad.to_string(),
        ])
        .unwrap_err();
        assert!(matches!(out_err, CliError::Usage(_)));

        let ll_err = BuildArgs::parse(&[
            "input.smir.json".to_string(),
            "-o".to_string(),
            "out_bin".to_string(),
            "--emit-ll".to_string(),
            bad.to_string(),
        ])
        .unwrap_err();
        assert!(matches!(ll_err, CliError::Usage(_)));
    }

    assert_eq!(
        validate_sanitizers("address, undefined").expect("valid sanitizers"),
        "address,undefined"
    );
    assert!(validate_sanitizers("address -Wl,--evil").is_err());

    let guard = PrivateTempLlGuard::create("; ir\n").expect("create private temp");
    let dir_path = guard.dir_path.clone();
    let ll_path = guard.ll_path().to_path_buf();
    assert!(ll_path.is_file());
    drop(guard);
    assert!(!dir_path.exists());
}

#[test]
fn native_test_binary_exits_nonzero_on_unmatched_filter() {
    let mir_file = temp_file("filter_miss", "smir.json");
    let bin_file = temp_file("filter_miss", "bin");
    fs::write(
        mir_file.path(),
        serde_json::to_string_pretty(&sample_test_program()).expect("serialize"),
    )
    .expect("write mir");
    run_cli(&[
        "sapphire-native".to_string(),
        "build".to_string(),
        path_str(&mir_file),
        "-o".to_string(),
        path_str(&bin_file),
        "--test".to_string(),
    ])
    .expect("build native test binary");

    let miss = Command::new(bin_file.path())
        .arg("nonexistent_test_name")
        .output()
        .expect("execute binary");
    assert!(
        !miss.status.success(),
        "expected non-zero exit when argv[1] matches zero tests"
    );
}

#[test]
fn cli_verify_ir_subcommand_and_build_verify_ir_flag() {
    let mir_file = temp_file("verify_ir", "smir.json");
    let bin_file = temp_file("verify_ir", "bin");
    fs::write(
        mir_file.path(),
        serde_json::to_string_pretty(&sample_test_program()).expect("serialize"),
    )
    .expect("write mir");

    let verify_out = run_cli(&[
        "sapphire-native".to_string(),
        "verify-ir".to_string(),
        "--test".to_string(),
        path_str(&mir_file),
    ])
    .expect("verify-ir --test");
    assert_eq!(verify_out, "");

    run_cli(&[
        "sapphire-native".to_string(),
        "build".to_string(),
        path_str(&mir_file),
        "-o".to_string(),
        path_str(&bin_file),
        "--test".to_string(),
        "--verify-ir".to_string(),
        "--opt".to_string(),
        "3".to_string(),
    ])
    .expect("build with --verify-ir --opt 3");
    assert!(bin_file.path().is_file());
}

#[test]
fn ir_verifier_rejects_broken_dominance_and_type_mismatch() {
    let broken_dom = "\
define i32 @bad_dom(i1 %cond) {
entry:
  br i1 %cond, label %then, label %merge
then:
  %x = add i32 1, 2
  br label %merge
merge:
  ret i32 %x
}
";
    let err = ir_verify::verify_llvm_ir(broken_dom)
        .expect_err("expected verifier to reject broken dominance");
    assert!(matches!(err, CliError::ToolFailed { .. }));
    assert!(err.to_string().contains("dominate"));

    let bad_type = "define i32 @bad_ret() {\nentry:\n  ret i64 0\n}\n";
    let type_err =
        ir_verify::verify_llvm_ir(bad_type).expect_err("expected verifier to reject type mismatch");
    assert!(matches!(type_err, CliError::ToolFailed { .. }));
}

#[test]
fn tool_error_display_preserves_opt_and_clang_names() {
    let opt_invoke = CliError::ToolInvoke {
        tool: "opt",
        source: std::io::Error::new(std::io::ErrorKind::NotFound, "missing opt"),
    };
    assert!(opt_invoke.to_string().contains("failed to invoke opt"));
    assert!(!opt_invoke.to_string().contains("clang"));

    let opt_failed = CliError::ToolFailed {
        tool: "opt",
        exit_code: Some(1),
        stderr: "broken IR".to_string(),
    };
    assert!(opt_failed.to_string().contains("opt failed (exit Some(1))"));
    assert!(!opt_failed.to_string().contains("clang"));
}
