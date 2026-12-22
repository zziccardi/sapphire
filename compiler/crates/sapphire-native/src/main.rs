//! Stage 1 native backend CLI (`sapphire-native`).
//!
//! Subcommands:
//! - `sapphire-native verify <file.smir.json>`: deserializes and verifies MIR.
//! - `sapphire-native print <file.smir.json>`: verifies and prints canonical MIR.
//! - `sapphire-native roundtrip <file.smir.json>`: verifies and re-emits JSON.
//! - `sapphire-native emit-ll [--test] <file.smir.json>`: lowers MIR to LLVM 18 IR.
//! - `sapphire-native build <file.smir.json> -o <out> [--test] [--opt 0|2] [--emit-ll <path>]`:
//!   lowers MIR to LLVM 18 IR and compiles a native executable via `clang`.

#![forbid(unsafe_code)]

use std::env;
use std::fs;
use std::path::PathBuf;
use std::process::{Command, ExitCode};
use std::time::{SystemTime, UNIX_EPOCH};

use sapphire_llvm::{IrEmitter, TextLlvmEmitter};
use sapphire_mir::{print_mir, MirProgram};
use sapphire_mir_passes::{PassManager, VerifyPass};

fn load_and_verify(path: &str) -> Result<MirProgram, String> {
    let raw = fs::read_to_string(path).map_err(|e| format!("failed to read '{path}': {e}"))?;
    let mut program: MirProgram =
        serde_json::from_str(&raw).map_err(|e| format!("failed to parse MIR JSON: {e}"))?;
    let mut pm = PassManager::new();
    pm.add_pass(VerifyPass::default());
    pm.run_all(&mut program).map_err(|e| e.to_string())?;
    Ok(program)
}

fn run_emit_ll(args: &[String]) -> Result<String, String> {
    let mut emit_test = false;
    let mut input_path: Option<String> = None;
    for arg in args {
        if arg == "--test" {
            emit_test = true;
        } else if arg.starts_with('-') {
            return Err(format!("unknown emit-ll option '{arg}'"));
        } else if input_path.is_none() {
            input_path = Some(arg.clone());
        } else {
            return Err(format!("unexpected argument '{arg}'"));
        }
    }
    let path = input_path
        .ok_or_else(|| "usage: sapphire-native emit-ll [--test] <file.smir.json>".to_string())?;
    let program = load_and_verify(&path)?;
    let emitter = TextLlvmEmitter {
        target_triple: None,
        emit_test_harness: emit_test,
    };
    emitter
        .emit_module(&program, &path)
        .map_err(|error| error.to_string())
}

fn run_build(args: &[String]) -> Result<String, String> {
    let mut input_path: Option<String> = None;
    let mut output_path: Option<String> = None;
    let mut emit_ll_path: Option<String> = None;
    let mut emit_test = false;
    let mut opt_level = "0".to_string();

    let mut idx = 0;
    while idx < args.len() {
        match args[idx].as_str() {
            "-o" | "--output" => {
                idx += 1;
                let val = args
                    .get(idx)
                    .ok_or_else(|| "missing value after -o/--output".to_string())?;
                output_path = Some(val.clone());
            }
            "--emit-ll" => {
                idx += 1;
                let val = args
                    .get(idx)
                    .ok_or_else(|| "missing value after --emit-ll".to_string())?;
                emit_ll_path = Some(val.clone());
            }
            "--opt" => {
                idx += 1;
                let val = args
                    .get(idx)
                    .ok_or_else(|| "missing value after --opt".to_string())?;
                if !matches!(val.as_str(), "0" | "1" | "2" | "3") {
                    return Err(format!("invalid --opt level '{val}' (expected 0..3)"));
                }
                opt_level.clone_from(val);
            }
            "--test" => {
                emit_test = true;
            }
            other if other.starts_with('-') => {
                return Err(format!("unknown build option '{other}'"));
            }
            other => {
                if input_path.is_none() {
                    input_path = Some(other.to_string());
                } else {
                    return Err(format!("unexpected build argument '{other}'"));
                }
            }
        }
        idx += 1;
    }

    let input = input_path.ok_or_else(|| {
        "usage: sapphire-native build <file.smir.json> -o <out> [--test] [--opt 0|2]".to_string()
    })?;
    let output = output_path.ok_or_else(|| "build requires -o <output_path>".to_string())?;

    let program = load_and_verify(&input)?;
    let emitter = TextLlvmEmitter {
        target_triple: None,
        emit_test_harness: emit_test,
    };
    let ir = emitter
        .emit_module(&program, &input)
        .map_err(|error| error.to_string())?;

    let (ll_path, remove_temp) = if let Some(p) = emit_ll_path {
        (PathBuf::from(p), false)
    } else {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_or(0, |d| d.as_nanos());
        let pid = std::process::id();
        (
            env::temp_dir().join(format!("sapphire_native_{pid}_{nanos}.ll")),
            true,
        )
    };

    fs::write(&ll_path, &ir)
        .map_err(|e| format!("failed to write LLVM IR '{}': {e}", ll_path.display()))?;

    let clang_out = Command::new("clang")
        .arg(format!("-O{opt_level}"))
        .arg("-Wno-override-module")
        .arg(&ll_path)
        .arg("-o")
        .arg(&output)
        .arg("-lm")
        .output();

    if remove_temp {
        let _ = fs::remove_file(&ll_path);
    }

    let res = clang_out.map_err(|e| format!("failed to invoke clang: {e}"))?;
    if !res.status.success() {
        let stderr = String::from_utf8_lossy(&res.stderr);
        return Err(format!(
            "clang failed (exit {:?}):\n{stderr}",
            res.status.code()
        ));
    }
    Ok(String::new())
}

fn run_cli(args: &[String]) -> Result<String, String> {
    if args.len() < 3 {
        return Err(
            "usage: sapphire-native <verify|print|roundtrip|emit-ll|build> <file.smir.json> [opts]"
                .to_string(),
        );
    }
    let command = args[1].as_str();
    match command {
        "emit-ll" => run_emit_ll(&args[2..]),
        "build" => run_build(&args[2..]),
        "verify" | "print" | "roundtrip" => {
            if args.len() != 3 {
                return Err(format!("usage: sapphire-native {command} <file.smir.json>"));
            }
            let program = load_and_verify(&args[2])?;
            match command {
                "verify" => Ok(String::new()),
                "print" => Ok(print_mir(&program)),
                "roundtrip" => {
                    let json = serde_json::to_string_pretty(&program)
                        .map_err(|e| format!("failed to serialize MIR JSON: {e}"))?;
                    Ok(format!("{json}\n"))
                }
                _ => unreachable!(),
            }
        }
        other => Err(format!("unknown subcommand '{other}'")),
    }
}

fn main() -> ExitCode {
    let args: Vec<String> = env::args().collect();
    match run_cli(&args) {
        Ok(out) => {
            print!("{out}");
            ExitCode::SUCCESS
        }
        Err(err) => {
            eprintln!("error: {err}");
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
#[path = "main_test.rs"]
mod tests;
