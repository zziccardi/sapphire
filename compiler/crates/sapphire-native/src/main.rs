//! Stage 1 native backend CLI (`sapphire-native`).
//!
//! Phase 0 subcommands:
//! - `sapphire-native verify <file.smir.json>`: deserializes and verifies MIR.
//! - `sapphire-native print <file.smir.json>`: verifies and prints canonical MIR.
//! - `sapphire-native roundtrip <file.smir.json>`: verifies and re-emits JSON.
//! - `sapphire-native emit-ll <file.smir.json>`: emits Phase 0 LLVM IR header.

#![forbid(unsafe_code)]

use std::env;
use std::fs;
use std::process::ExitCode;

use sapphire_llvm::{IrEmitter, TextLlvmEmitter};
use sapphire_mir::{print_mir, MirProgram};
use sapphire_mir_passes::{PassManager, VerifyPass};

fn run_cli(args: &[String]) -> Result<String, String> {
    if args.len() != 3 {
        return Err(
            "usage: sapphire-native <verify|print|roundtrip|emit-ll> <file.smir.json>".to_string(),
        );
    }
    let command = args[1].as_str();
    let path = &args[2];
    let raw = fs::read_to_string(path).map_err(|e| format!("failed to read '{path}': {e}"))?;
    let mut program: MirProgram =
        serde_json::from_str(&raw).map_err(|e| format!("failed to parse MIR JSON: {e}"))?;

    let mut pm = PassManager::new();
    pm.add_pass(VerifyPass::default());
    pm.run_all(&mut program).map_err(|e| e.to_string())?;

    match command {
        "verify" => Ok(String::new()),
        "print" => Ok(print_mir(&program)),
        "roundtrip" => {
            let json = serde_json::to_string_pretty(&program)
                .map_err(|e| format!("failed to serialize MIR JSON: {e}"))?;
            Ok(format!("{json}\n"))
        }
        "emit-ll" => TextLlvmEmitter::default().emit_module(&program, path),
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
