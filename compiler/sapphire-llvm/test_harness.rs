//! Entry-point `main` and JSON `@test` harness generator for `sapphire-llvm`.

use std::fmt::Write;

use sapphire_mir::{FuncId, FuncKind, MirFunction, MirProgram, MirType};

use crate::emitter::{func_symbol, is_string_backed_enum, llvm_ssa_type, StringPool};
use crate::error::LlvmCodegenError;

/// Interned `printf` format-string global symbols used by the JSON test harness.
struct HarnessFormats {
    open_brace: String,
    close_brace: String,
    comma: String,
    fmt_int: String,
    fmt_bool_true: String,
    fmt_bool_false: String,
    fmt_null: String,
}

impl HarnessFormats {
    fn intern_all(pool: &mut StringPool) -> Self {
        Self {
            open_brace: pool.intern("{"),
            close_brace: pool.intern("}\n"),
            comma: pool.intern(", "),
            fmt_int: pool.intern("\"%s\": %lld"),
            fmt_bool_true: pool.intern("\"%s\": true"),
            fmt_bool_false: pool.intern("\"%s\": false"),
            fmt_null: pool.intern("\"%s\": null"),
        }
    }
}

fn emit_init_globals_call(program: &MirProgram, out: &mut String) -> Result<(), LlvmCodegenError> {
    let Some(init_id) = program.init_globals else {
        return Ok(());
    };
    let init_func = program
        .functions
        .iter()
        .find(|func| func.id == init_id)
        .ok_or_else(|| {
            LlvmCodegenError::InvalidMirRef(format!("invalid init_globals FuncId {init_id}"))
        })?;
    let init_symbol = func_symbol(init_func);
    let _ = writeln!(out, "  call void {init_symbol}()");
    Ok(())
}

/// Emits a C `main()` wrapper calling `program.entry_point`.
pub(crate) fn emit_entry_main(
    program: &MirProgram,
    entry_id: FuncId,
    out: &mut String,
) -> Result<(), LlvmCodegenError> {
    let entry_func = program
        .functions
        .iter()
        .find(|func| func.id == entry_id)
        .ok_or_else(|| {
            LlvmCodegenError::InvalidMirRef(format!("invalid entry_point FuncId {entry_id}"))
        })?;
    let symbol = func_symbol(entry_func);
    let return_type = program
        .types
        .get(entry_func.return_type as usize)
        .ok_or_else(|| {
            LlvmCodegenError::InvalidMirRef(format!(
                "invalid return TypeId {}",
                entry_func.return_type
            ))
        })?;

    out.push_str("define i32 @main(i32 %argc, ptr %argv) {\nentry:\n");
    out.push_str("  call void @sp_os_set_args(i32 %argc, ptr %argv)\n");
    emit_init_globals_call(program, out)?;
    match return_type {
        MirType::Void => {
            let _ = writeln!(out, "  call void {symbol}()");
            out.push_str("  ret i32 0\n");
        }
        MirType::Int => {
            let _ = writeln!(out, "  %ret64 = call i64 {symbol}()");
            out.push_str("  %ret32 = trunc i64 %ret64 to i32\n");
            out.push_str("  ret i32 %ret32\n");
        }
        other => {
            return Err(LlvmCodegenError::UnsupportedConstruct(format!(
                "Entry point 'main' return type {other:?} is not supported in Phase 2"
            )));
        }
    }
    out.push_str("}\n");
    Ok(())
}

/// Emits the C `main(argc, argv)` prologue, optional `argv[1]` filter load,
/// and opening JSON brace.
fn emit_harness_preamble(
    program: &MirProgram,
    formats: &HarnessFormats,
    out: &mut String,
) -> Result<(), LlvmCodegenError> {
    // `%count_slot` tracks how many tests have already printed so subsequent
    // entries emit a leading `, ` even when `argv[1]` filters out earlier tests.
    out.push_str("define i32 @main(i32 %argc, ptr %argv) {\nentry:\n");
    out.push_str("  call void @sp_os_set_args(i32 %argc, ptr %argv)\n");
    emit_init_globals_call(program, out)?;
    out.push_str("  %count_slot = alloca i32\n");
    out.push_str("  store i32 0, ptr %count_slot\n");
    // When `argc > 1`, `argv[1]` restricts execution to a single named `@test`
    // function so `tools/diff_compiler.py` can isolate panic tests per process.
    out.push_str("  %has_filter = icmp sgt i32 %argc, 1\n");
    out.push_str("  br i1 %has_filter, label %load_filter, label %no_filter\n");
    out.push_str("load_filter:\n");
    out.push_str("  %arg1_ptr = getelementptr inbounds ptr, ptr %argv, i64 1\n");
    out.push_str("  %filter_val = load ptr, ptr %arg1_ptr\n");
    out.push_str("  br label %start_json\n");
    out.push_str("no_filter:\n");
    out.push_str("  br label %start_json\n");
    out.push_str("start_json:\n");
    // Merge the optional CLI filter pointer in SSA form: `phi` picks `%filter_val`
    // when arriving from `%load_filter` or `null` when arriving from `%no_filter`.
    out.push_str("  %filter = phi ptr [ %filter_val, %load_filter ], [ null, %no_filter ]\n");
    let _ = writeln!(
        out,
        "  %_o = call i32 (ptr, ...) @printf(ptr {})",
        formats.open_brace
    );
    out.push_str("  br label %test_0\n");
    Ok(())
}

fn json_escape_name(raw: &str) -> String {
    let mut out = String::with_capacity(raw.len());
    for ch in raw.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => {
                let _ = write!(out, "\\u{:04x}", c as u32);
            }
            c => out.push(c),
        }
    }
    out
}

/// Emits filter check, comma separator, invocation, and JSON formatting for a
/// single `@test` function.
fn emit_single_test_case(
    program: &MirProgram,
    test_func: &MirFunction,
    index: usize,
    formats: &HarnessFormats,
    pool: &mut StringPool,
    out: &mut String,
) -> Result<(), LlvmCodegenError> {
    let next_index = index + 1;
    let name_symbol = pool.intern(&test_func.name);
    let json_name_symbol = pool.intern(&json_escape_name(&test_func.name));
    let callee_symbol = func_symbol(test_func);
    let return_type = program
        .types
        .get(test_func.return_type as usize)
        .ok_or_else(|| {
            LlvmCodegenError::InvalidMirRef(format!("invalid TypeId {}", test_func.return_type))
        })?;
    let return_llvm_type = llvm_ssa_type(program, test_func.return_type)?;

    let _ = writeln!(out, "test_{index}:");
    let _ = writeln!(
        out,
        "  br i1 %has_filter, label %test_{index}_cmp, label %test_{index}_run"
    );
    let _ = writeln!(out, "test_{index}_cmp:");
    let _ = writeln!(
        out,
        "  %cmp_{index} = call i32 @strcmp(ptr %filter, ptr {name_symbol})"
    );
    let _ = writeln!(out, "  %eq_{index} = icmp eq i32 %cmp_{index}, 0");
    let _ = writeln!(
        out,
        "  br i1 %eq_{index}, label %test_{index}_run, label %test_{next_index}"
    );

    let _ = writeln!(out, "test_{index}_run:");
    let _ = writeln!(out, "  %cnt_{index} = load i32, ptr %count_slot");
    let _ = writeln!(out, "  %need_comma_{index} = icmp sgt i32 %cnt_{index}, 0");
    let _ = writeln!(
        out,
        "  br i1 %need_comma_{index}, label %test_{index}_comma, label %test_{index}_exec"
    );
    let _ = writeln!(out, "test_{index}_comma:");
    let _ = writeln!(
        out,
        "  %_c_{index} = call i32 (ptr, ...) @printf(ptr {})",
        formats.comma
    );
    let _ = writeln!(out, "  br label %test_{index}_exec");

    let _ = writeln!(out, "test_{index}_exec:");
    let _ = writeln!(out, "  %cnt_next_{index} = add i32 %cnt_{index}, 1");
    let _ = writeln!(out, "  store i32 %cnt_next_{index}, ptr %count_slot");
    out.push_str("  call void @sp_testing_reset()\n");

    let meta = TestCallMeta {
        index,
        return_type,
        return_llvm_type: &return_llvm_type,
        callee_symbol: &callee_symbol,
        name_symbol: &name_symbol,
        json_name_symbol: &json_name_symbol,
    };
    emit_test_result_print(program, test_func, &meta, formats, out)?;
    let _ = writeln!(
        out,
        "  call void @sp_testing_check_failures(ptr {name_symbol})"
    );
    let _ = writeln!(out, "  br label %test_{next_index}");
    Ok(())
}

struct TestCallMeta<'a> {
    index: usize,
    return_type: &'a MirType,
    return_llvm_type: &'a str,
    callee_symbol: &'a str,
    name_symbol: &'a str,
    json_name_symbol: &'a str,
}

fn emit_test_result_print(
    program: &MirProgram,
    test_func: &MirFunction,
    meta: &TestCallMeta<'_>,
    formats: &HarnessFormats,
    out: &mut String,
) -> Result<(), LlvmCodegenError> {
    let TestCallMeta {
        index,
        return_type,
        return_llvm_type,
        callee_symbol,
        name_symbol,
        json_name_symbol,
    } = *meta;
    match return_type {
        MirType::Int => {
            let _ = writeln!(
                out,
                "  %res_{index} = call {return_llvm_type} {callee_symbol}()"
            );
            let _ = writeln!(
                out,
                "  %_p_{index} = call i32 (ptr, ...) @printf(ptr {}, ptr {json_name_symbol}, i64 %res_{index})",
                formats.fmt_int
            );
        }
        MirType::Enum { def_id } => {
            if is_string_backed_enum(program, *def_id)? {
                let _ = writeln!(out, "  %res_{index} = call ptr {callee_symbol}()");
                let _ = writeln!(
                    out,
                    "  call void @sp_test_print_json_string(ptr {name_symbol}, ptr %res_{index})"
                );
            } else {
                let _ = writeln!(out, "  %res_{index} = call i64 {callee_symbol}()");
                let _ = writeln!(
                    out,
                    "  %_p_{index} = call i32 (ptr, ...) @printf(ptr {}, ptr {json_name_symbol}, i64 %res_{index})",
                    formats.fmt_int
                );
            }
        }
        MirType::String => {
            let _ = writeln!(out, "  %res_{index} = call ptr {callee_symbol}()");
            let _ = writeln!(
                out,
                "  call void @sp_test_print_json_string(ptr {name_symbol}, ptr %res_{index})"
            );
        }
        MirType::Float => {
            let _ = writeln!(out, "  %res_{index} = call double {callee_symbol}()");
            let _ = writeln!(
                out,
                "  call void @sp_test_print_json_float(ptr {name_symbol}, double %res_{index})"
            );
        }
        MirType::Bool => {
            let _ = writeln!(out, "  %res_{index} = call i1 {callee_symbol}()");
            let _ = writeln!(
                out,
                "  %bfmt_{index} = select i1 %res_{index}, ptr {}, ptr {}",
                formats.fmt_bool_true, formats.fmt_bool_false
            );
            let _ = writeln!(
                out,
                "  %_p_{index} = call i32 (ptr, ...) @printf(ptr %bfmt_{index}, ptr {json_name_symbol})"
            );
        }
        MirType::Void => {
            let _ = writeln!(out, "  call void {callee_symbol}()");
            let _ = writeln!(
                out,
                "  %_p_{index} = call i32 (ptr, ...) @printf(ptr {}, ptr {json_name_symbol})",
                formats.fmt_null
            );
        }
        other => {
            return Err(LlvmCodegenError::UnsupportedConstruct(format!(
                "Test function '{}' return type {other:?} is not supported in Phase 4A",
                test_func.name
            )));
        }
    }
    Ok(())
}

/// Emits a C `main(argc, argv)` test runner that invokes all `FuncKind::Test`
/// functions (or only the test matching `argv[1]` when `argc > 1`) and prints
/// their results as a JSON object to stdout.
pub(crate) fn emit_test_harness(
    program: &MirProgram,
    pool: &mut StringPool,
    out: &mut String,
) -> Result<(), LlvmCodegenError> {
    let tests: Vec<_> = program
        .functions
        .iter()
        .filter(|func| matches!(func.kind, FuncKind::Test) && func.params.is_empty())
        .collect();
    let formats = HarnessFormats::intern_all(pool);
    emit_harness_preamble(program, &formats, out)?;
    for (i, test_func) in tests.iter().enumerate() {
        emit_single_test_case(program, test_func, i, &formats, pool, out)?;
    }
    let _ = writeln!(out, "test_{}:", tests.len());
    let _ = writeln!(
        out,
        "  %_end = call i32 (ptr, ...) @printf(ptr {})",
        formats.close_brace
    );
    // Exit non-zero when an explicit `argv[1]` filter matched zero `@test`
    // functions so callers never mistake an unexecuted filter for a pass.
    out.push_str("  %_final_cnt = load i32, ptr %count_slot\n");
    out.push_str("  %_zero_matched = icmp eq i32 %_final_cnt, 0\n");
    out.push_str("  %_filter_miss = and i1 %has_filter, %_zero_matched\n");
    out.push_str("  %_exit_code = zext i1 %_filter_miss to i32\n");
    out.push_str("  ret i32 %_exit_code\n");
    out.push_str("}\n");
    Ok(())
}

#[cfg(test)]
#[path = "test_harness_test.rs"]
mod tests;
