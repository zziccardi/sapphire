//! Stage 1 native backend CLI (`sapphire-native`).
//!
//! Subcommands:
//! - `sapphire-native verify <file.smir.json>`: deserializes and verifies MIR.
//! - `sapphire-native print <file.smir.json>`: verifies and prints canonical MIR.
//! - `sapphire-native roundtrip <file.smir.json>`: verifies and re-emits JSON.
//! - `sapphire-native emit-ll [--test] <file.smir.json>`: lowers MIR to LLVM 18 IR.
//! - `sapphire-native verify-ir [--test] <file.smir.json>`: lowers MIR to LLVM 18 IR and runs LLVM's IR verifier.
//! - `sapphire-native build <file.smir.json> -o <out> [--test] [--opt 0|2|3] [--verify-ir] [--emit-ll <path>]`:
//!   lowers MIR to LLVM 18 IR and compiles a native executable via `clang`.

#![forbid(unsafe_code)]

mod ir_verify;

use std::env;
use std::fmt;
use std::fs::{self, DirBuilder, OpenOptions};
use std::io::Write;
#[cfg(unix)]
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::process::{Command, ExitCode};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{SystemTime, UNIX_EPOCH};

use sapphire_llvm::{IrEmitter, LlvmCodegenError, TextLlvmEmitter};
use sapphire_mir::{print_mir, MirProgram, MirVerificationError};
use sapphire_mir_passes::{PassManager, VerifyPass};

/// Maximum accepted MIR JSON input size (128 MiB) to guard against out-of-memory exhaustion.
const MAX_MIR_INPUT_BYTES: u64 = 128 * 1024 * 1024;

/// Allowed sanitizer names for `SAPPHIRE_NATIVE_SANITIZERS`.
const ALLOWED_SANITIZERS: &[&str] = &[
    "address",
    "bounds",
    "float-divide-by-zero",
    "integer",
    "leak",
    "memory",
    "nullability",
    "signed-integer-overflow",
    "thread",
    "undefined",
    "vptr",
];

static TEMP_DIR_COUNTER: AtomicU64 = AtomicU64::new(0);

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
    ToolInvoke {
        tool: &'static str,
        source: std::io::Error,
    },
    ToolFailed {
        tool: &'static str,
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
            Self::ToolInvoke { tool, source } => {
                write!(formatter, "failed to invoke {tool}: {source}")
            }
            Self::ToolFailed {
                tool,
                exit_code,
                stderr,
            } => {
                write!(formatter, "{tool} failed (exit {exit_code:?}):\n{stderr}")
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

/// RAII guard for a private temporary directory and its contained `.ll` file.
struct PrivateTempLlGuard {
    dir_path: PathBuf,
    ll_path: PathBuf,
}

impl PrivateTempLlGuard {
    fn create(ir: &str) -> Result<Self, CliError> {
        let base_temp = env::temp_dir();
        let pid = std::process::id();
        for _ in 0..64 {
            let nanos = SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .map_or(0, |duration| duration.as_nanos());
            let seq = TEMP_DIR_COUNTER.fetch_add(1, Ordering::Relaxed);
            let dir_path = base_temp.join(format!("sapphire_native_{pid}_{nanos}_{seq}"));
            let mut dir_builder = DirBuilder::new();
            #[cfg(unix)]
            dir_builder.mode(0o700);
            match dir_builder.create(&dir_path) {
                Ok(()) => {
                    let ll_path = dir_path.join("module.ll");
                    let mut open_opts = OpenOptions::new();
                    open_opts.write(true).create_new(true);
                    #[cfg(unix)]
                    open_opts.mode(0o600);
                    let mut file = open_opts.open(&ll_path).map_err(|source| {
                        let _ = fs::remove_dir_all(&dir_path);
                        CliError::Io {
                            action: "create temporary LLVM IR",
                            path: ll_path.display().to_string(),
                            source,
                        }
                    })?;
                    if let Err(source) = file.write_all(ir.as_bytes()) {
                        let _ = fs::remove_dir_all(&dir_path);
                        return Err(CliError::Io {
                            action: "write temporary LLVM IR",
                            path: ll_path.display().to_string(),
                            source,
                        });
                    }
                    return Ok(Self { dir_path, ll_path });
                }
                Err(err) if err.kind() == std::io::ErrorKind::AlreadyExists => {}
                Err(source) => {
                    return Err(CliError::Io {
                        action: "create temporary directory",
                        path: dir_path.display().to_string(),
                        source,
                    });
                }
            }
        }
        Err(CliError::Usage(
            "failed to allocate a unique temporary directory for LLVM IR".into(),
        ))
    }

    fn ll_path(&self) -> &Path {
        &self.ll_path
    }
}

impl Drop for PrivateTempLlGuard {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.dir_path);
    }
}

/// Validates a path argument destined for `clang` against flag (`-`) and
/// response-file (`@`) injection.
fn validate_clang_path_value(flag: &str, value: &str) -> Result<(), CliError> {
    if value.is_empty() || value.starts_with('-') || value.starts_with('@') || value.contains('\0')
    {
        return Err(CliError::Usage(format!(
            "invalid {flag} path '{value}': must not be empty or start with '-' or '@'"
        )));
    }
    Ok(())
}

/// Validates comma-separated sanitizer tokens against `ALLOWED_SANITIZERS`.
fn validate_sanitizers(raw: &str) -> Result<String, CliError> {
    let mut validated = Vec::new();
    for token in raw.split(',') {
        let trimmed = token.trim();
        if trimmed.is_empty() {
            continue;
        }
        if !ALLOWED_SANITIZERS.contains(&trimmed) {
            return Err(CliError::Usage(format!(
                "unsupported sanitizer '{trimmed}' in SAPPHIRE_NATIVE_SANITIZERS"
            )));
        }
        validated.push(trimmed);
    }
    Ok(validated.join(","))
}

/// Normalizes a filesystem path before passing it to `clang` so relative paths
/// can never be interpreted as flags or `@responsefile` directives.
fn safe_clang_path_arg(path: &Path) -> Result<PathBuf, CliError> {
    let raw = path.to_string_lossy();
    if raw.is_empty() || raw.contains('\0') {
        return Err(CliError::Usage("empty or NUL path passed to clang".into()));
    }
    if path.is_relative() && (raw.starts_with('-') || raw.starts_with('@')) {
        return Ok(Path::new(".").join(path));
    }
    Ok(path.to_path_buf())
}

/// Parsed CLI options for the `build` subcommand.
#[derive(Debug, PartialEq, Eq)]
struct BuildArgs {
    input_path: String,
    output_path: String,
    emit_ll_path: Option<String>,
    emit_test: bool,
    verify_ir: bool,
    opt_level: String,
}

fn next_flag_value<'a>(
    args: &'a [String],
    index: &mut usize,
    flag: &str,
) -> Result<&'a str, CliError> {
    *index += 1;
    args.get(*index)
        .map(String::as_str)
        .ok_or_else(|| CliError::Usage(format!("missing value after {flag}")))
}

impl BuildArgs {
    fn parse(args: &[String]) -> Result<Self, CliError> {
        let mut input_path: Option<String> = None;
        let mut output_path: Option<String> = None;
        let mut emit_ll_path: Option<String> = None;
        let mut emit_test = false;
        let mut verify_ir = false;
        let mut opt_level = "0".to_string();

        let mut index = 0;
        while index < args.len() {
            match args[index].as_str() {
                "-o" | "--output" => {
                    let value = next_flag_value(args, &mut index, "-o/--output")?;
                    validate_clang_path_value("-o/--output", value)?;
                    output_path = Some(value.to_string());
                }
                "--emit-ll" => {
                    let value = next_flag_value(args, &mut index, "--emit-ll")?;
                    validate_clang_path_value("--emit-ll", value)?;
                    emit_ll_path = Some(value.to_string());
                }
                "--opt" => {
                    let value = next_flag_value(args, &mut index, "--opt")?;
                    if !matches!(value, "0" | "1" | "2" | "3") {
                        return Err(CliError::Usage(format!(
                            "invalid --opt level '{value}' (expected 0..3)"
                        )));
                    }
                    opt_level = value.to_string();
                }
                "--release" => opt_level = "2".to_string(),
                "--test" => emit_test = true,
                "--verify-ir" => verify_ir = true,
                other if other.starts_with('-') => {
                    return Err(CliError::Usage(format!("unknown build option '{other}'")));
                }
                other if input_path.is_none() => input_path = Some(other.to_string()),
                other => {
                    return Err(CliError::Usage(format!(
                        "unexpected build argument '{other}'"
                    )));
                }
            }
            index += 1;
        }

        let input_path = input_path.ok_or_else(|| {
            CliError::Usage(
                "usage: sapphire-native build <file.smir.json> -o <out> [--test] [--opt 0|2|3] [--verify-ir]"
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
            verify_ir,
            opt_level,
        })
    }
}

fn read_mir_input(path: &str) -> Result<String, CliError> {
    let metadata = fs::metadata(path).map_err(|source| CliError::Io {
        action: "stat",
        path: path.to_string(),
        source,
    })?;
    if metadata.len() > MAX_MIR_INPUT_BYTES {
        return Err(CliError::Usage(format!(
            "MIR input '{path}' exceeds maximum allowed size of {MAX_MIR_INPUT_BYTES} bytes"
        )));
    }
    fs::read_to_string(path).map_err(|source| CliError::Io {
        action: "read",
        path: path.to_string(),
        source,
    })
}

fn load_and_verify(path: &str) -> Result<MirProgram, CliError> {
    let raw = read_mir_input(path)?;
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
    let raw = read_mir_input(path)?;
    let mut program: MirProgram = serde_json::from_str(&raw).map_err(|source| CliError::Json {
        action: "parse",
        source,
    })?;
    PassManager::standard_pipeline().run_all(&mut program)?;
    Ok(program)
}

fn emit_ll_for_args(command: &str, args: &[String]) -> Result<String, CliError> {
    let mut emit_test = false;
    let mut input_path: Option<String> = None;
    for arg in args {
        if arg == "--test" {
            emit_test = true;
        } else if arg.starts_with('-') {
            return Err(CliError::Usage(format!("unknown {command} option '{arg}'")));
        } else if input_path.is_none() {
            input_path = Some(arg.clone());
        } else {
            return Err(CliError::Usage(format!("unexpected argument '{arg}'")));
        }
    }
    let path = input_path.ok_or_else(|| {
        CliError::Usage(format!(
            "usage: sapphire-native {command} [--test] <file.smir.json>"
        ))
    })?;
    let program = load_and_elaborate(&path)?;
    let emitter = TextLlvmEmitter {
        target_triple: None,
        emit_test_harness: emit_test,
    };
    Ok(emitter.emit_module(&program, &path)?)
}

fn run_emit_ll(args: &[String]) -> Result<String, CliError> {
    emit_ll_for_args("emit-ll", args)
}

fn run_verify_ir(args: &[String]) -> Result<String, CliError> {
    let ir = emit_ll_for_args("verify-ir", args)?;
    ir_verify::verify_llvm_ir(&ir)?;
    Ok(String::new())
}

fn resolve_runtime_staticlib() -> Result<PathBuf, CliError> {
    if let Ok(override_path) = env::var("SAPPHIRE_RUNTIME_LIB") {
        let trimmed = override_path.trim();
        if !trimmed.is_empty() {
            validate_clang_path_value("SAPPHIRE_RUNTIME_LIB", trimmed)?;
            let candidate = PathBuf::from(trimmed);
            if candidate.is_file() {
                return Ok(candidate);
            }
        }
    }
    let exe_path = env::current_exe().map_err(|_| CliError::MissingRuntime)?;
    let exe_dir = exe_path.parent().ok_or(CliError::MissingRuntime)?;
    // Search upward from the executable directory so `target/<profile>/`,
    // `target/<profile>/deps/`, and Cargo's `target/<profile>/build/.../out/`
    // test binaries all locate `libsapphire_runtime.a`.
    for dir in exe_dir.ancestors().take(6) {
        let candidate = dir.join("libsapphire_runtime.a");
        if candidate.is_file() {
            return Ok(candidate);
        }
    }
    Err(CliError::MissingRuntime)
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
        let validated = validate_sanitizers(&sanitizers)?;
        if !validated.is_empty() {
            command
                .arg(format!("-fsanitize={validated}"))
                .arg("-fno-sanitize-recover=all")
                .arg("-fno-omit-frame-pointer");
        }
    }
    let runtime_lib = resolve_runtime_staticlib()?;
    let safe_ll = safe_clang_path_arg(ll_path)?;
    let safe_rt = safe_clang_path_arg(&runtime_lib)?;
    validate_clang_path_value("-o/--output", output_path)?;
    let safe_out = safe_clang_path_arg(Path::new(output_path))?;
    command.arg(safe_ll).arg(safe_rt);
    let output = command
        .arg("-o")
        .arg(safe_out)
        .arg("-lm")
        .arg("-lpthread")
        .arg("-ldl")
        .output()
        .map_err(|source| CliError::ToolInvoke {
            tool: "clang",
            source,
        })?;
    if !output.status.success() {
        return Err(CliError::ToolFailed {
            tool: "clang",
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
    if build_args.verify_ir || ir_verify::verify_env_enabled() {
        ir_verify::verify_llvm_ir(&ir)?;
    }

    if let Some(explicit_path) = &build_args.emit_ll_path {
        let ll_path = PathBuf::from(explicit_path);
        fs::write(&ll_path, &ir).map_err(|source| CliError::Io {
            action: "write LLVM IR",
            path: ll_path.display().to_string(),
            source,
        })?;
        invoke_clang(&ll_path, &build_args.output_path, &build_args.opt_level)?;
    } else {
        let temp_guard = PrivateTempLlGuard::create(&ir)?;
        invoke_clang(
            temp_guard.ll_path(),
            &build_args.output_path,
            &build_args.opt_level,
        )?;
    }
    Ok(String::new())
}

fn run_cli(args: &[String]) -> Result<String, CliError> {
    if args.len() < 3 {
        return Err(CliError::Usage(
            "usage: sapphire-native <verify|print|roundtrip|emit-ll|verify-ir|build> <file.smir.json> [opts]"
                .into(),
        ));
    }
    let command = args[1].as_str();
    match command {
        "emit-ll" => run_emit_ll(&args[2..]),
        "verify-ir" => run_verify_ir(&args[2..]),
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
