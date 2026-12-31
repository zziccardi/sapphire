//! Direct LLVM IR structural verification via `opt -passes=verify` or `clang`.
//!
//! Release-built `clang` skips LLVM's IR `Verifier` pass by default on `-x ir`
//! inputs (allowing SSA dominance or CFG bugs to slip through `-O0`/`-O1`).
//! This module prefers `opt -passes=verify -disable-output` when available for
//! concise diagnostics, and falls back to `clang -Xclang -llvm-verify-each`
//! when only `clang` is installed.

use std::env;
use std::io::Write;
use std::path::PathBuf;
use std::process::{Command, Stdio};

use crate::CliError;

/// Returns `true` when `SAPPHIRE_VERIFY_LLVM_IR` requests IR verification.
pub(crate) fn verify_env_enabled() -> bool {
    env::var("SAPPHIRE_VERIFY_LLVM_IR").is_ok_and(|raw| {
        matches!(
            raw.trim().to_ascii_lowercase().as_str(),
            "1" | "true" | "yes" | "on"
        )
    })
}

/// Locates an `opt` executable from `SAPPHIRE_OPT` or `PATH`.
fn find_opt_binary() -> Option<PathBuf> {
    if let Ok(override_path) = env::var("SAPPHIRE_OPT") {
        let trimmed = override_path.trim();
        if !trimmed.is_empty() {
            return Some(PathBuf::from(trimmed));
        }
    }
    let path_var = env::var_os("PATH")?;
    let exe_name = if cfg!(windows) { "opt.exe" } else { "opt" };
    env::split_paths(&path_var)
        .map(|dir| dir.join(exe_name))
        .find(|candidate| candidate.is_file())
}

/// Verifies textual LLVM 18 IR using LLVM's IR `Verifier` pass.
pub(crate) fn verify_llvm_ir(ir: &str) -> Result<(), CliError> {
    let null_sink = if cfg!(windows) { "NUL" } else { "/dev/null" };
    let (tool_name, program, args): (&'static str, PathBuf, Vec<&str>) =
        if let Some(opt_bin) = find_opt_binary() {
            (
                "opt",
                opt_bin,
                vec!["-passes=verify", "-disable-output", "-"],
            )
        } else {
            let clang_bin = env::var("SAPPHIRE_CLANG").unwrap_or_else(|_| "clang".to_string());
            (
                "clang",
                PathBuf::from(clang_bin),
                vec![
                    "-x",
                    "ir",
                    "-Wno-override-module",
                    "-Xclang",
                    "-llvm-verify-each",
                    "-emit-llvm",
                    "-S",
                    "-o",
                    null_sink,
                    "-",
                ],
            )
        };

    let mut child = Command::new(&program)
        .args(&args)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|source| CliError::ToolInvoke {
            tool: tool_name,
            source,
        })?;

    if let Some(mut stdin) = child.stdin.take() {
        // Ignore broken-pipe write errors so we still surface the verifier's stderr.
        let _ = stdin.write_all(ir.as_bytes());
    }

    let output = child
        .wait_with_output()
        .map_err(|source| CliError::ToolInvoke {
            tool: tool_name,
            source,
        })?;
    if !output.status.success() {
        return Err(CliError::ToolFailed {
            tool: tool_name,
            exit_code: output.status.code(),
            stderr: String::from_utf8_lossy(&output.stderr).into_owned(),
        });
    }
    Ok(())
}
