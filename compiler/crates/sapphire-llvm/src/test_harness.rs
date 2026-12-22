//! Entry-point `main` and JSON `@test` harness generator for `sapphire-llvm`.

use std::fmt::Write;

use sapphire_mir::{FuncId, FuncKind, MirProgram, MirType};

use crate::emitter::{func_symbol, llvm_ssa_type, StringPool};

/// Emits a C `main()` wrapper calling `program.entry_point`.
pub(crate) fn emit_entry_main(
    program: &MirProgram,
    entry_id: FuncId,
    out: &mut String,
) -> Result<(), String> {
    let entry_func = program
        .functions
        .iter()
        .find(|func| func.id == entry_id)
        .ok_or_else(|| format!("invalid entry_point FuncId {entry_id}"))?;
    let symbol = func_symbol(entry_func);
    let return_type = program
        .types
        .get(entry_func.return_type as usize)
        .ok_or_else(|| format!("invalid return TypeId {}", entry_func.return_type))?;

    out.push_str("define i32 @main() {\nentry:\n");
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
            return Err(format!(
                "Entry point 'main' return type {other:?} is not supported in Phase 1B"
            ));
        }
    }
    out.push_str("}\n");
    Ok(())
}

/// Emits a C `main(argc, argv)` test runner that invokes all `FuncKind::Test`
/// functions (or only the test matching `argv[1]` when `argc > 1`) and prints
/// their results as a JSON object to stdout.
pub(crate) fn emit_test_harness(
    program: &MirProgram,
    pool: &mut StringPool,
    out: &mut String,
) -> Result<(), String> {
    let tests: Vec<_> = program
        .functions
        .iter()
        .filter(|func| matches!(func.kind, FuncKind::Test) && func.params.is_empty())
        .collect();

    let open_brace = pool.intern("{");
    let close_brace = pool.intern("}\n");
    let comma = pool.intern(", ");
    let fmt_int = pool.intern("\"%s\": %lld");
    let fmt_float = pool.intern("\"%s\": %.17g");
    let fmt_bool_true = pool.intern("\"%s\": true");
    let fmt_bool_false = pool.intern("\"%s\": false");
    let fmt_null = pool.intern("\"%s\": null");

    out.push_str("define i32 @main(i32 %argc, ptr %argv) {\nentry:\n");
    out.push_str("  %count_slot = alloca i32\n");
    out.push_str("  store i32 0, ptr %count_slot\n");
    out.push_str("  %has_filter = icmp sgt i32 %argc, 1\n");
    out.push_str("  br i1 %has_filter, label %load_filter, label %no_filter\n");
    out.push_str("load_filter:\n");
    out.push_str("  %arg1_ptr = getelementptr inbounds ptr, ptr %argv, i64 1\n");
    out.push_str("  %filter_val = load ptr, ptr %arg1_ptr\n");
    out.push_str("  br label %start_json\n");
    out.push_str("no_filter:\n");
    out.push_str("  br label %start_json\n");
    out.push_str("start_json:\n");
    out.push_str("  %filter = phi ptr [ %filter_val, %load_filter ], [ null, %no_filter ]\n");
    let _ = writeln!(out, "  %_o = call i32 (ptr, ...) @printf(ptr {open_brace})");
    out.push_str("  br label %test_0\n");

    for (i, test_func) in tests.iter().enumerate() {
        let next_index = i + 1;
        let name_symbol = pool.intern(&test_func.name);
        let callee_symbol = func_symbol(test_func);
        let return_type = program
            .types
            .get(test_func.return_type as usize)
            .ok_or_else(|| format!("invalid TypeId {}", test_func.return_type))?;
        let return_llvm_type = llvm_ssa_type(program, test_func.return_type)?;

        let _ = writeln!(out, "test_{i}:");
        let _ = writeln!(
            out,
            "  br i1 %has_filter, label %test_{i}_cmp, label %test_{i}_run"
        );
        let _ = writeln!(out, "test_{i}_cmp:");
        let _ = writeln!(
            out,
            "  %cmp_{i} = call i32 @strcmp(ptr %filter, ptr {name_symbol})"
        );
        let _ = writeln!(out, "  %eq_{i} = icmp eq i32 %cmp_{i}, 0");
        let _ = writeln!(
            out,
            "  br i1 %eq_{i}, label %test_{i}_run, label %test_{next_index}"
        );

        let _ = writeln!(out, "test_{i}_run:");
        let _ = writeln!(out, "  %cnt_{i} = load i32, ptr %count_slot");
        let _ = writeln!(out, "  %need_comma_{i} = icmp sgt i32 %cnt_{i}, 0");
        let _ = writeln!(
            out,
            "  br i1 %need_comma_{i}, label %test_{i}_comma, label %test_{i}_exec"
        );
        let _ = writeln!(out, "test_{i}_comma:");
        let _ = writeln!(out, "  %_c_{i} = call i32 (ptr, ...) @printf(ptr {comma})");
        let _ = writeln!(out, "  br label %test_{i}_exec");

        let _ = writeln!(out, "test_{i}_exec:");
        let _ = writeln!(out, "  %cnt_next_{i} = add i32 %cnt_{i}, 1");
        let _ = writeln!(out, "  store i32 %cnt_next_{i}, ptr %count_slot");

        match return_type {
            MirType::Int | MirType::Enum { .. } => {
                let _ = writeln!(
                    out,
                    "  %res_{i} = call {return_llvm_type} {callee_symbol}()"
                );
                let _ = writeln!(
                    out,
                    "  %_p_{i} = call i32 (ptr, ...) @printf(ptr {fmt_int}, ptr {name_symbol}, i64 %res_{i})"
                );
            }
            MirType::Float => {
                let _ = writeln!(out, "  %res_{i} = call double {callee_symbol}()");
                let _ = writeln!(
                    out,
                    "  %_p_{i} = call i32 (ptr, ...) @printf(ptr {fmt_float}, ptr {name_symbol}, double %res_{i})"
                );
            }
            MirType::Bool => {
                let _ = writeln!(out, "  %res_{i} = call i1 {callee_symbol}()");
                let _ = writeln!(
                    out,
                    "  %bfmt_{i} = select i1 %res_{i}, ptr {fmt_bool_true}, ptr {fmt_bool_false}"
                );
                let _ = writeln!(
                    out,
                    "  %_p_{i} = call i32 (ptr, ...) @printf(ptr %bfmt_{i}, ptr {name_symbol})"
                );
            }
            MirType::Void => {
                let _ = writeln!(out, "  call void {callee_symbol}()");
                let _ = writeln!(
                    out,
                    "  %_p_{i} = call i32 (ptr, ...) @printf(ptr {fmt_null}, ptr {name_symbol})"
                );
            }
            other => {
                return Err(format!(
                    "Test function '{}' return type {other:?} is not supported in Phase 1B",
                    test_func.name
                ));
            }
        }
        let _ = writeln!(out, "  br label %test_{next_index}");
    }

    let _ = writeln!(out, "test_{}:", tests.len());
    let _ = writeln!(
        out,
        "  %_end = call i32 (ptr, ...) @printf(ptr {close_brace})"
    );
    out.push_str("  ret i32 0\n");
    out.push_str("}\n");
    Ok(())
}

#[cfg(test)]
#[path = "test_harness_test.rs"]
mod tests;
