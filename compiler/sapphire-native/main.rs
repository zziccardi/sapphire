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
use std::fmt;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode};
use std::time::{SystemTime, UNIX_EPOCH};

use sapphire_llvm::{IrEmitter, LlvmCodegenError, TextLlvmEmitter};
use sapphire_mir::{print_mir, MirProgram, MirVerificationError};
use sapphire_mir_passes::{PassManager, VerifyPass};

/// Structured errors returned by `sapphire-native` subcommands.
#[derive(Debug)]
enum CliError {
    Usage(String),
    Io {
        action: &'static str,
        path: String,
        source: std::io::Error,
    },
    Json {
        action: &'static str,
        source: serde_json::Error,
    },
    Verification(MirVerificationError),
    Codegen(LlvmCodegenError),
    MissingRuntime,
    ClangInvoke(std::io::Error),
    ClangFailed {
        exit_code: Option<i32>,
        stderr: String,
    },
}

impl fmt::Display for CliError {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Usage(message) => formatter.write_str(message),
            Self::Io {
                action,
                path,
                source,
            } => write!(formatter, "failed to {action} '{path}': {source}"),
            Self::Json { action, source } => {
                write!(formatter, "failed to {action} MIR JSON: {source}")
            }
            Self::Verification(error) => write!(formatter, "{error}"),
            Self::Codegen(error) => write!(formatter, "{error}"),
            Self::MissingRuntime => formatter.write_str(
                "missing libsapphire_runtime.a; build it with `cargo build -p sapphire-runtime` \
                 or set SAPPHIRE_RUNTIME_LIB",
            ),
            Self::ClangInvoke(source) => write!(formatter, "failed to invoke clang: {source}"),
            Self::ClangFailed { exit_code, stderr } => {
                write!(formatter, "clang failed (exit {exit_code:?}):\n{stderr}")
            }
        }
    }
}

impl std::error::Error for CliError {}

impl From<MirVerificationError> for CliError {
    fn from(error: MirVerificationError) -> Self {
        Self::Verification(error)
    }
}

impl From<LlvmCodegenError> for CliError {
    fn from(error: LlvmCodegenError) -> Self {
        Self::Codegen(error)
    }
}

/// RAII guard that removes a temporary file on scope exit (including early `?`
/// returns and panics).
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

/// Parsed CLI options for the `build` subcommand.
#[derive(Debug, PartialEq, Eq)]
struct BuildArgs {
    input_path: String,
    output_path: String,
    emit_ll_path: Option<String>,
    emit_test: bool,
    opt_level: String,
}

impl BuildArgs {
    fn parse(args: &[String]) -> Result<Self, CliError> {
        let mut input_path: Option<String> = None;
        let mut output_path: Option<String> = None;
        let mut emit_ll_path: Option<String> = None;
        let mut emit_test = false;
        let mut opt_level = "0".to_string();

        let mut index = 0;
        while index < args.len() {
            match args[index].as_str() {
                "-o" | "--output" => {
                    index += 1;
                    let value = args
                        .get(index)
                        .ok_or_else(|| CliError::Usage("missing value after -o/--output".into()))?;
                    output_path = Some(value.clone());
                }
                "--emit-ll" => {
                    index += 1;
                    let value = args
                        .get(index)
                        .ok_or_else(|| CliError::Usage("missing value after --emit-ll".into()))?;
                    emit_ll_path = Some(value.clone());
                }
                "--opt" => {
                    index += 1;
                    let value = args
                        .get(index)
                        .ok_or_else(|| CliError::Usage("missing value after --opt".into()))?;
                    if !matches!(value.as_str(), "0" | "1" | "2" | "3") {
                        return Err(CliError::Usage(format!(
                            "invalid --opt level '{value}' (expected 0..3)"
                        )));
                    }
                    opt_level.clone_from(value);
                }
                "--release" => {
                    opt_level = "2".to_string();
                }
                "--test" => {
                    emit_test = true;
                }
                other if other.starts_with('-') => {
                    return Err(CliError::Usage(format!("unknown build option '{other}'")));
                }
                other => {
                    if input_path.is_none() {
                        input_path = Some(other.to_string());
                    } else {
                        return Err(CliError::Usage(format!(
                            "unexpected build argument '{other}'"
                        )));
                    }
                }
            }
            index += 1;
        }

        let input_path = input_path.ok_or_else(|| {
            CliError::Usage(
                "usage: sapphire-native build <file.smir.json> -o <out> [--test] [--opt 0|2]"
                    .into(),
            )
        })?;
        let output_path =
            output_path.ok_or_else(|| CliError::Usage("build requires -o <output_path>".into()))?;

        Ok(Self {
            input_path,
            output_path,
            emit_ll_path,
            emit_test,
            opt_level,
        })
    }
}

fn load_and_verify(path: &str) -> Result<MirProgram, CliError> {
    let raw = fs::read_to_string(path).map_err(|source| CliError::Io {
        action: "read",
        path: path.to_string(),
        source,
    })?;
    let mut program: MirProgram = serde_json::from_str(&raw).map_err(|source| CliError::Json {
        action: "parse",
        source,
    })?;
    let mut pass_manager = PassManager::new();
    pass_manager.add_pass(VerifyPass::default());
    pass_manager.run_all(&mut program)?;
    Ok(program)
}

fn load_and_elaborate(path: &str) -> Result<MirProgram, CliError> {
    let raw = fs::read_to_string(path).map_err(|source| CliError::Io {
        action: "read",
        path: path.to_string(),
        source,
    })?;
    let mut program: MirProgram = serde_json::from_str(&raw).map_err(|source| CliError::Json {
        action: "parse",
        source,
    })?;
    PassManager::standard_pipeline().run_all(&mut program)?;
    Ok(program)
}

fn run_emit_ll(args: &[String]) -> Result<String, CliError> {
    let mut emit_test = false;
    let mut input_path: Option<String> = None;
    for arg in args {
        if arg == "--test" {
            emit_test = true;
        } else if arg.starts_with('-') {
            return Err(CliError::Usage(format!("unknown emit-ll option '{arg}'")));
        } else if input_path.is_none() {
            input_path = Some(arg.clone());
        } else {
            return Err(CliError::Usage(format!("unexpected argument '{arg}'")));
        }
    }
    let path = input_path.ok_or_else(|| {
        CliError::Usage("usage: sapphire-native emit-ll [--test] <file.smir.json>".into())
    })?;
    let program = load_and_elaborate(&path)?;
    let emitter = TextLlvmEmitter {
        target_triple: None,
        emit_test_harness: emit_test,
    };
    Ok(emitter.emit_module(&program, &path)?)
}

fn make_temp_ll_path() -> PathBuf {
    let nanos = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_or(0, |duration| duration.as_nanos());
    let pid = std::process::id();
    env::temp_dir().join(format!("sapphire_native_{pid}_{nanos}.ll"))
}

fn resolve_runtime_staticlib() -> Option<PathBuf> {
    if let Ok(override_path) = env::var("SAPPHIRE_RUNTIME_LIB") {
        let candidate = PathBuf::from(override_path.trim());
        if candidate.is_file() {
            return Some(candidate);
        }
    }
    let exe_path = env::current_exe().ok()?;
    let exe_dir = exe_path.parent()?;
    // Search upward from the executable directory so `target/<profile>/`,
    // `target/<profile>/deps/`, and Cargo's `target/<profile>/build/.../out/`
    // test binaries all locate `libsapphire_runtime.a`.
    for dir in exe_dir.ancestors().take(6) {
        let candidate = dir.join("libsapphire_runtime.a");
        if candidate.is_file() {
            return Some(candidate);
        }
    }
    None
}

fn invoke_clang(ll_path: &Path, output_path: &str, opt_level: &str) -> Result<(), CliError> {
    // Allow optional overrides for newer local clang binaries and sanitizer
    // verification (e.g. `SAPPHIRE_NATIVE_SANITIZERS=address,undefined`).
    let clang_bin = env::var("SAPPHIRE_CLANG").unwrap_or_else(|_| "clang".to_string());
    let mut command = Command::new(&clang_bin);
    // Pass `-Wno-override-module` because emitted textual IR intentionally omits
    // host target triple/datalayout so Clang selects the active host ABI cleanly.
    command
        .arg(format!("-O{opt_level}"))
        .arg("-Wno-override-module");
    if let Ok(sanitizers) = env::var("SAPPHIRE_NATIVE_SANITIZERS") {
        let trimmed = sanitizers.trim();
        if !trimmed.is_empty() {
            command
                .arg(format!("-fsanitize={trimmed}"))
                .arg("-fno-omit-frame-pointer");
        }
    }
    let runtime_lib = resolve_runtime_staticlib().ok_or(CliError::MissingRuntime)?;
    command.arg(ll_path).arg(runtime_lib);
    let output = command
        .arg("-o")
        .arg(output_path)
        .arg("-lm")
        .arg("-lpthread")
        .arg("-ldl")
        .output()
        .map_err(CliError::ClangInvoke)?;
    if !output.status.success() {
        return Err(CliError::ClangFailed {
            exit_code: output.status.code(),
            stderr: String::from_utf8_lossy(&output.stderr).into_owned(),
        });
    }
    Ok(())
}

fn run_build(args: &[String]) -> Result<String, CliError> {
    let build_args = BuildArgs::parse(args)?;
    let program = load_and_elaborate(&build_args.input_path)?;
    let emitter = TextLlvmEmitter {
        target_triple: None,
        emit_test_harness: build_args.emit_test,
    };
    let ir = emitter.emit_module(&program, &build_args.input_path)?;

    let temp_guard = if build_args.emit_ll_path.is_none() {
        Some(TempFileGuard::new(make_temp_ll_path()))
    } else {
        None
    };
    let ll_path = match (&build_args.emit_ll_path, &temp_guard) {
        (Some(explicit_path), _) => PathBuf::from(explicit_path),
        (None, Some(guard)) => guard.path().to_path_buf(),
        (None, None) => unreachable!(),
    };

    fs::write(&ll_path, &ir).map_err(|source| CliError::Io {
        action: "write LLVM IR",
        path: ll_path.display().to_string(),
        source,
    })?;
    invoke_clang(&ll_path, &build_args.output_path, &build_args.opt_level)?;
    Ok(String::new())
}

fn run_cli(args: &[String]) -> Result<String, CliError> {
    if args.len() < 3 {
        return Err(CliError::Usage(
            "usage: sapphire-native <verify|print|roundtrip|emit-ll|build> <file.smir.json> [opts]"
                .into(),
        ));
    }
    let command = args[1].as_str();
    match command {
        "emit-ll" => run_emit_ll(&args[2..]),
        "build" => run_build(&args[2..]),
        "verify" | "print" | "roundtrip" => {
            if args.len() != 3 {
                return Err(CliError::Usage(format!(
                    "usage: sapphire-native {command} <file.smir.json>"
                )));
            }
            let program = load_and_verify(&args[2])?;
            match command {
                "verify" => Ok(String::new()),
                "print" => Ok(print_mir(&program)),
                "roundtrip" => {
                    let json = serde_json::to_string_pretty(&program).map_err(|source| {
                        CliError::Json {
                            action: "serialize",
                            source,
                        }
                    })?;
                    Ok(format!("{json}\n"))
                }
                _ => unreachable!(),
            }
        }
        other => Err(CliError::Usage(format!("unknown subcommand '{other}'"))),
    }
}

fn main() -> ExitCode {
    let args: Vec<String> = env::args().collect();
    match run_cli(&args) {
        Ok(out) => {
            print!("{out}");
            ExitCode::SUCCESS
        }
        Err(error) => {
            eprintln!("error: {error}");
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
#[path = "main_test.rs"]
mod tests;
