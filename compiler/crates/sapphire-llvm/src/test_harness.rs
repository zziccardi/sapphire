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
    let entry_fn = program
        .functions
        .iter()
        .find(|f| f.id == entry_id)
        .ok_or_else(|| format!("invalid entry_point FuncId {entry_id}"))?;
    let sym = func_symbol(entry_fn);
    let ret_ty = program
        .types
        .get(entry_fn.return_type as usize)
        .ok_or_else(|| format!("invalid return TypeId {}", entry_fn.return_type))?;

    out.push_str("define i32 @main() {\nentry:\n");
    match ret_ty {
        MirType::Void => {
            let _ = writeln!(out, "  call void {sym}()");
            out.push_str("  ret i32 0\n");
        }
        MirType::Int => {
            let _ = writeln!(out, "  %ret64 = call i64 {sym}()");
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
        .filter(|f| matches!(f.kind, FuncKind::Test) && f.params.is_empty())
        .collect();

    let open_brace = pool.intern("{");
    let close_brace = pool.intern("}\n");
    let comma = pool.intern(", ");
    let fmt_int = pool.intern("\"%s\": %lld");
    let fmt_float = pool.intern("\"%s\": %.17g");
    let fmt_bool_t = pool.intern("\"%s\": true");
    let fmt_bool_f = pool.intern("\"%s\": false");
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

    for (idx, test_fn) in tests.iter().enumerate() {
        let next_idx = idx + 1;
        let name_sym = pool.intern(&test_fn.name);
        let fn_sym = func_symbol(test_fn);
        let ret_ty = program
            .types
            .get(test_fn.return_type as usize)
            .ok_or_else(|| format!("invalid TypeId {}", test_fn.return_type))?;
        let ret_llvm = llvm_ssa_type(program, test_fn.return_type)?;

        let _ = writeln!(out, "test_{idx}:");
        let _ = writeln!(
            out,
            "  br i1 %has_filter, label %test_{idx}_cmp, label %test_{idx}_run"
        );
        let _ = writeln!(out, "test_{idx}_cmp:");
        let _ = writeln!(
            out,
            "  %cmp_{idx} = call i32 @strcmp(ptr %filter, ptr {name_sym})"
        );
        let _ = writeln!(out, "  %eq_{idx} = icmp eq i32 %cmp_{idx}, 0");
        let _ = writeln!(
            out,
            "  br i1 %eq_{idx}, label %test_{idx}_run, label %test_{next_idx}"
        );

        let _ = writeln!(out, "test_{idx}_run:");
        let _ = writeln!(out, "  %cnt_{idx} = load i32, ptr %count_slot");
        let _ = writeln!(out, "  %need_comma_{idx} = icmp sgt i32 %cnt_{idx}, 0");
        let _ = writeln!(
            out,
            "  br i1 %need_comma_{idx}, label %test_{idx}_comma, label %test_{idx}_exec"
        );
        let _ = writeln!(out, "test_{idx}_comma:");
        let _ = writeln!(
            out,
            "  %_c_{idx} = call i32 (ptr, ...) @printf(ptr {comma})"
        );
        let _ = writeln!(out, "  br label %test_{idx}_exec");

        let _ = writeln!(out, "test_{idx}_exec:");
        let _ = writeln!(out, "  %cnt_next_{idx} = add i32 %cnt_{idx}, 1");
        let _ = writeln!(out, "  store i32 %cnt_next_{idx}, ptr %count_slot");

        match ret_ty {
            MirType::Int | MirType::Enum { .. } => {
                let _ = writeln!(out, "  %res_{idx} = call {ret_llvm} {fn_sym}()");
                let _ = writeln!(
                    out,
                    "  %_p_{idx} = call i32 (ptr, ...) @printf(ptr {fmt_int}, ptr {name_sym}, i64 %res_{idx})"
                );
            }
            MirType::Float => {
                let _ = writeln!(out, "  %res_{idx} = call double {fn_sym}()");
                let _ = writeln!(
                    out,
                    "  %_p_{idx} = call i32 (ptr, ...) @printf(ptr {fmt_float}, ptr {name_sym}, double %res_{idx})"
                );
            }
            MirType::Bool => {
                let _ = writeln!(out, "  %res_{idx} = call i1 {fn_sym}()");
                let _ = writeln!(
                    out,
                    "  %bfmt_{idx} = select i1 %res_{idx}, ptr {fmt_bool_t}, ptr {fmt_bool_f}"
                );
                let _ = writeln!(
                    out,
                    "  %_p_{idx} = call i32 (ptr, ...) @printf(ptr %bfmt_{idx}, ptr {name_sym})"
                );
            }
            MirType::Void => {
                let _ = writeln!(out, "  call void {fn_sym}()");
                let _ = writeln!(
                    out,
                    "  %_p_{idx} = call i32 (ptr, ...) @printf(ptr {fmt_null}, ptr {name_sym})"
                );
            }
            other => {
                return Err(format!(
                    "Test function '{}' return type {other:?} is not supported in Phase 1B",
                    test_fn.name
                ));
            }
        }
        let _ = writeln!(out, "  br label %test_{next_idx}");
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
