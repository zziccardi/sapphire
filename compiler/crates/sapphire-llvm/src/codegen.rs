//! Function-level MIR-to-LLVM 18 IR code generation (Phase 1B scalars & CFG).

use std::fmt::Write;

use sapphire_mir::{
    AggregateKind, BinOp, Callee, ConstValue, Lvalue, MirFunction, MirProgram, MirType, Operand,
    Projection, Rvalue, Statement, Terminator, TypeId, UnOp,
};

use crate::emitter::{
    func_symbol, global_symbol, llvm_float_hex, llvm_mem_type, llvm_ssa_type,
    resolve_enum_int_value, StringPool,
};

/// Emits the full LLVM 18 function definition for `func` into `out`.
pub(crate) fn emit_function(
    program: &MirProgram,
    func: &MirFunction,
    pool: &mut StringPool,
    out: &mut String,
) -> Result<(), String> {
    let mut cg = FnCodegen {
        program,
        func,
        pool,
        out,
        tmp_counter: 0,
    };
    cg.emit()
}

struct FnCodegen<'a> {
    program: &'a MirProgram,
    func: &'a MirFunction,
    pool: &'a mut StringPool,
    out: &'a mut String,
    tmp_counter: u32,
}

impl<'a> FnCodegen<'a> {
    fn next_tmp(&mut self, prefix: &str) -> String {
        let id = self.tmp_counter;
        self.tmp_counter += 1;
        format!("%{prefix}_{id}")
    }

    fn next_label(&mut self, prefix: &str) -> String {
        let id = self.tmp_counter;
        self.tmp_counter += 1;
        format!("{prefix}_{id}")
    }

    fn mir_type(&self, tid: TypeId) -> Result<&'a MirType, String> {
        self.program
            .types
            .get(tid as usize)
            .ok_or_else(|| format!("invalid TypeId {tid}"))
    }

    fn is_void(&self, tid: TypeId) -> bool {
        matches!(self.program.types.get(tid as usize), Some(MirType::Void))
    }

    fn is_bool(&self, tid: TypeId) -> bool {
        matches!(self.program.types.get(tid as usize), Some(MirType::Bool))
    }

    fn emit(&mut self) -> Result<(), String> {
        let ret_ty = llvm_ssa_type(self.program, self.func.return_type)?;
        let sym = func_symbol(self.func);
        let mut param_sigs = Vec::with_capacity(self.func.params.len());
        for (idx, &pid) in self.func.params.iter().enumerate() {
            let loc = self
                .func
                .locals
                .get(pid as usize)
                .ok_or_else(|| format!("invalid param LocalId _{pid}"))?;
            let p_ty = llvm_ssa_type(self.program, loc.type_id)?;
            param_sigs.push(format!("{p_ty} %arg_{idx}"));
        }

        let _ = writeln!(
            self.out,
            "define internal {ret_ty} {sym}({}) {{",
            param_sigs.join(", ")
        );
        self.out.push_str("entry:\n");

        // Allocate stack slots for all non-void locals (promoted by mem2reg).
        for loc in &self.func.locals {
            if self.is_void(loc.type_id) {
                continue;
            }
            let mem_ty = llvm_mem_type(self.program, loc.type_id)?;
            let _ = writeln!(self.out, "  %loc_{} = alloca {mem_ty}", loc.id);
        }

        // Store incoming parameter values into their local stack slots.
        for (idx, &pid) in self.func.params.iter().enumerate() {
            let loc = &self.func.locals[pid as usize];
            if self.is_void(loc.type_id) {
                continue;
            }
            self.store_ssa_to_ptr(&format!("%arg_{idx}"), &format!("%loc_{pid}"), loc.type_id)?;
        }
        self.out.push_str("  br label %bb0\n");

        for bb in &self.func.blocks {
            let _ = writeln!(self.out, "bb{}:", bb.id);
            for stmt in &bb.statements {
                self.emit_stmt(stmt)?;
            }
            self.emit_terminator(&bb.terminator)?;
        }

        self.out.push_str("}\n");
        Ok(())
    }

    fn store_ssa_to_ptr(&mut self, val: &str, ptr: &str, tid: TypeId) -> Result<(), String> {
        if self.is_void(tid) {
            return Ok(());
        }
        if self.is_bool(tid) {
            let ext = self.next_tmp("bext");
            let _ = writeln!(self.out, "  {ext} = zext i1 {val} to i8");
            let _ = writeln!(self.out, "  store i8 {ext}, ptr {ptr}");
            return Ok(());
        }
        let mem_ty = llvm_mem_type(self.program, tid)?;
        let _ = writeln!(self.out, "  store {mem_ty} {val}, ptr {ptr}");
        Ok(())
    }

    fn load_ssa_from_ptr(&mut self, ptr: &str, tid: TypeId) -> Result<String, String> {
        if self.is_void(tid) {
            return Ok(String::new());
        }
        if self.is_bool(tid) {
            let raw = self.next_tmp("braw");
            let val = self.next_tmp("bval");
            let _ = writeln!(self.out, "  {raw} = load i8, ptr {ptr}");
            let _ = writeln!(self.out, "  {val} = trunc i8 {raw} to i1");
            return Ok(val);
        }
        let mem_ty = llvm_mem_type(self.program, tid)?;
        let val = self.next_tmp("ld");
        let _ = writeln!(self.out, "  {val} = load {mem_ty}, ptr {ptr}");
        Ok(val)
    }

    /// Computes `(llvm_ptr_expr, resulting_type_id)` for an `Lvalue`.
    fn emit_lvalue_ptr(&mut self, lv: &Lvalue) -> Result<(String, TypeId), String> {
        let (mut ptr, mut cur_tid) = if let Some(gid) = lv.global_id {
            let glob = self
                .program
                .globals
                .iter()
                .find(|g| g.id == gid)
                .ok_or_else(|| format!("invalid GlobalId @{gid}"))?;
            (global_symbol(glob), glob.type_id)
        } else {
            let loc = self
                .func
                .locals
                .get(lv.local as usize)
                .ok_or_else(|| format!("invalid LocalId _{}", lv.local))?;
            (format!("%loc_{}", loc.id), loc.type_id)
        };

        for proj in &lv.projections {
            match proj {
                Projection::Field { index } => {
                    let cur_ty = self.mir_type(cur_tid)?;
                    let MirType::MultiReturn { types } = cur_ty else {
                        return Err(format!(
                            "Field projection on {cur_ty:?} is not supported in Phase 1B"
                        ));
                    };
                    let field_tid = *types
                        .get(*index as usize)
                        .ok_or_else(|| format!("MultiReturn field index {index} out of range"))?;
                    let agg_ty = llvm_mem_type(self.program, cur_tid)?;
                    let gep = self.next_tmp("gep");
                    let _ = writeln!(
                        self.out,
                        "  {gep} = getelementptr inbounds {agg_ty}, ptr {ptr}, i32 0, i32 {index}"
                    );
                    ptr = gep;
                    cur_tid = field_tid;
                }
                other => {
                    return Err(format!(
                        "Lvalue projection {other:?} is not supported in Phase 1B"
                    ));
                }
            }
        }
        Ok((ptr, cur_tid))
    }

    fn emit_operand(&mut self, op: &Operand) -> Result<(String, TypeId), String> {
        match op {
            Operand::Copy { lvalue } | Operand::Move { lvalue } => {
                let (ptr, tid) = self.emit_lvalue_ptr(lvalue)?;
                let val = self.load_ssa_from_ptr(&ptr, tid)?;
                Ok((val, tid))
            }
            Operand::Const { value, type_id } => {
                let s = match value {
                    ConstValue::Int { value: v } => v.to_string(),
                    ConstValue::Float { value: v } => llvm_float_hex(*v),
                    ConstValue::Bool { value: v } => {
                        if *v {
                            "true".to_string()
                        } else {
                            "false".to_string()
                        }
                    }
                    ConstValue::Void => String::new(),
                    ConstValue::EnumVariant { def_id, variant } => {
                        resolve_enum_int_value(self.program, *def_id, variant)?.to_string()
                    }
                    other => {
                        return Err(format!(
                            "Constant {other:?} is not supported in Phase 1B LLVM codegen"
                        ));
                    }
                };
                Ok((s, *type_id))
            }
            other => Err(format!(
                "Operand {other:?} is not supported in Phase 1B LLVM codegen"
            )),
        }
    }

    fn emit_stmt(&mut self, stmt: &Statement) -> Result<(), String> {
        match stmt {
            Statement::Assign { lvalue, rvalue, .. } => {
                let (dest_ptr, dest_tid) = self.emit_lvalue_ptr(lvalue)?;
                self.emit_rvalue_into(rvalue, &dest_ptr, dest_tid)
            }
            Statement::StartLocal { .. } | Statement::EndLocal { .. } | Statement::NoOp => Ok(()),
            other => Err(format!(
                "Statement {other:?} is not supported in Phase 1B LLVM codegen"
            )),
        }
    }

    fn emit_rvalue_into(
        &mut self,
        rvalue: &Rvalue,
        dest_ptr: &str,
        dest_tid: TypeId,
    ) -> Result<(), String> {
        match rvalue {
            Rvalue::Use { operand } => {
                let (val, _tid) = self.emit_operand(operand)?;
                self.store_ssa_to_ptr(&val, dest_ptr, dest_tid)
            }
            Rvalue::UnaryOp { op, operand } => {
                let (val, tid) = self.emit_operand(operand)?;
                let res = self.next_tmp("un");
                match (op, self.mir_type(tid)?) {
                    (UnOp::Neg, MirType::Int) => {
                        let _ = writeln!(self.out, "  {res} = sub i64 0, {val}");
                    }
                    (UnOp::Neg, MirType::Float) => {
                        let _ = writeln!(self.out, "  {res} = fneg double {val}");
                    }
                    (UnOp::Not, MirType::Bool) => {
                        let _ = writeln!(self.out, "  {res} = xor i1 {val}, true");
                    }
                    (uop, ty) => {
                        return Err(format!("Unsupported unary op {uop:?} on {ty:?}"));
                    }
                }
                self.store_ssa_to_ptr(&res, dest_ptr, dest_tid)
            }
            Rvalue::BinaryOp { op, lhs, rhs } => {
                let (lv, ltid) = self.emit_operand(lhs)?;
                let (rv, _rtid) = self.emit_operand(rhs)?;
                let res = self.emit_binary_op(*op, &lv, &rv, ltid)?;
                self.store_ssa_to_ptr(&res, dest_ptr, dest_tid)
            }
            Rvalue::Cast {
                operand,
                target_type,
            } => {
                let (val, src_tid) = self.emit_operand(operand)?;
                let res = self.emit_cast(&val, src_tid, *target_type)?;
                self.store_ssa_to_ptr(&res, dest_ptr, dest_tid)
            }
            Rvalue::Aggregate {
                aggregate_kind: AggregateKind::MultiReturn,
                fields,
            } => {
                let agg_ty = llvm_mem_type(self.program, dest_tid)?;
                let mut cur = "undef".to_string();
                for (idx, op) in fields.iter().enumerate() {
                    let (val, tid) = self.emit_operand(op)?;
                    let (slot_ty, slot_val) = if self.is_bool(tid) {
                        let ext = self.next_tmp("mbext");
                        let _ = writeln!(self.out, "  {ext} = zext i1 {val} to i8");
                        ("i8".to_string(), ext)
                    } else {
                        (llvm_mem_type(self.program, tid)?, val)
                    };
                    let next = self.next_tmp("mr");
                    let _ = writeln!(
                        self.out,
                        "  {next} = insertvalue {agg_ty} {cur}, {slot_ty} {slot_val}, {idx}"
                    );
                    cur = next;
                }
                self.store_ssa_to_ptr(&cur, dest_ptr, dest_tid)
            }
            other => Err(format!(
                "Rvalue {other:?} is not supported in Phase 1B LLVM codegen"
            )),
        }
    }

    fn emit_binary_op(
        &mut self,
        op: BinOp,
        lv: &str,
        rv: &str,
        operand_tid: TypeId,
    ) -> Result<String, String> {
        let ty = self.mir_type(operand_tid)?;
        match ty {
            MirType::Int => Ok(self.emit_int_binop(op, lv, rv)),
            MirType::Float => Ok(self.emit_float_binop(op, lv, rv)),
            MirType::Enum { .. } => {
                let res = self.next_tmp("ecmp");
                let pred = match op {
                    BinOp::Eq => "eq",
                    BinOp::Ne => "ne",
                    other => {
                        return Err(format!("Unsupported enum binary op {other:?}"));
                    }
                };
                let _ = writeln!(self.out, "  {res} = icmp {pred} i64 {lv}, {rv}");
                Ok(res)
            }
            MirType::Bool => {
                let res = self.next_tmp("bcmp");
                let pred = match op {
                    BinOp::Eq => "eq",
                    BinOp::Ne => "ne",
                    other => {
                        return Err(format!("Unsupported bool binary op {other:?}"));
                    }
                };
                let _ = writeln!(self.out, "  {res} = icmp {pred} i1 {lv}, {rv}");
                Ok(res)
            }
            other => Err(format!("Unsupported binary op {op:?} on {other:?}")),
        }
    }

    fn emit_int_binop(&mut self, op: BinOp, lv: &str, rv: &str) -> String {
        if matches!(op, BinOp::Div | BinOp::Rem) {
            return self.emit_checked_int_div_rem(op, lv, rv);
        }
        let res = self.next_tmp("ibin");
        match op {
            BinOp::Add => {
                let _ = writeln!(self.out, "  {res} = add i64 {lv}, {rv}");
            }
            BinOp::Sub => {
                let _ = writeln!(self.out, "  {res} = sub i64 {lv}, {rv}");
            }
            BinOp::Mul => {
                let _ = writeln!(self.out, "  {res} = mul i64 {lv}, {rv}");
            }
            BinOp::Eq => {
                let _ = writeln!(self.out, "  {res} = icmp eq i64 {lv}, {rv}");
            }
            BinOp::Ne => {
                let _ = writeln!(self.out, "  {res} = icmp ne i64 {lv}, {rv}");
            }
            BinOp::Lt => {
                let _ = writeln!(self.out, "  {res} = icmp slt i64 {lv}, {rv}");
            }
            BinOp::Le => {
                let _ = writeln!(self.out, "  {res} = icmp sle i64 {lv}, {rv}");
            }
            BinOp::Gt => {
                let _ = writeln!(self.out, "  {res} = icmp sgt i64 {lv}, {rv}");
            }
            BinOp::Ge => {
                let _ = writeln!(self.out, "  {res} = icmp sge i64 {lv}, {rv}");
            }
            BinOp::Div | BinOp::Rem => unreachable!(),
        }
        res
    }

    fn emit_checked_int_div_rem(&mut self, op: BinOp, lv: &str, rv: &str) -> String {
        let is_zero = self.next_tmp("div0");
        let zero_lbl = self.next_label("div_zero");
        let nz_lbl = self.next_label("div_nz");
        let ovf_lbl = self.next_label("div_ovf");
        let ok_lbl = self.next_label("div_ok");

        let zero_msg = if op == BinOp::Div {
            self.pool.intern("integer division by zero")
        } else {
            self.pool.intern("integer modulo by zero")
        };
        let ovf_msg = self.pool.intern("integer division overflow");

        let _ = writeln!(self.out, "  {is_zero} = icmp eq i64 {rv}, 0");
        let _ = writeln!(
            self.out,
            "  br i1 {is_zero}, label %{zero_lbl}, label %{nz_lbl}"
        );
        let _ = writeln!(self.out, "{zero_lbl}:");
        let _ = writeln!(self.out, "  call void @sp_panic(ptr {zero_msg})");
        self.out.push_str("  unreachable\n");

        // Guard INT64_MIN / -1 and INT64_MIN % -1 to prevent x86_64 SIGFPE UB.
        let _ = writeln!(self.out, "{nz_lbl}:");
        let is_min = self.next_tmp("ismin");
        let is_neg1 = self.next_tmp("isneg1");
        let is_ovf = self.next_tmp("isovf");
        let _ = writeln!(
            self.out,
            "  {is_min} = icmp eq i64 {lv}, -9223372036854775808"
        );
        let _ = writeln!(self.out, "  {is_neg1} = icmp eq i64 {rv}, -1");
        let _ = writeln!(self.out, "  {is_ovf} = and i1 {is_min}, {is_neg1}");
        let _ = writeln!(
            self.out,
            "  br i1 {is_ovf}, label %{ovf_lbl}, label %{ok_lbl}"
        );
        let _ = writeln!(self.out, "{ovf_lbl}:");
        let _ = writeln!(self.out, "  call void @sp_panic(ptr {ovf_msg})");
        self.out.push_str("  unreachable\n");

        let _ = writeln!(self.out, "{ok_lbl}:");
        let res = self.next_tmp("idiv");
        let instr = if op == BinOp::Div { "sdiv" } else { "srem" };
        let _ = writeln!(self.out, "  {res} = {instr} i64 {lv}, {rv}");
        res
    }

    fn emit_float_binop(&mut self, op: BinOp, lv: &str, rv: &str) -> String {
        let res = self.next_tmp("fbin");
        match op {
            BinOp::Add => {
                let _ = writeln!(self.out, "  {res} = fadd double {lv}, {rv}");
            }
            BinOp::Sub => {
                let _ = writeln!(self.out, "  {res} = fsub double {lv}, {rv}");
            }
            BinOp::Mul => {
                let _ = writeln!(self.out, "  {res} = fmul double {lv}, {rv}");
            }
            BinOp::Div => {
                let _ = writeln!(self.out, "  {res} = fdiv double {lv}, {rv}");
            }
            BinOp::Rem => {
                let _ = writeln!(self.out, "  {res} = frem double {lv}, {rv}");
            }
            BinOp::Eq => {
                let _ = writeln!(self.out, "  {res} = fcmp oeq double {lv}, {rv}");
            }
            BinOp::Ne => {
                let _ = writeln!(self.out, "  {res} = fcmp une double {lv}, {rv}");
            }
            BinOp::Lt => {
                let _ = writeln!(self.out, "  {res} = fcmp olt double {lv}, {rv}");
            }
            BinOp::Le => {
                let _ = writeln!(self.out, "  {res} = fcmp ole double {lv}, {rv}");
            }
            BinOp::Gt => {
                let _ = writeln!(self.out, "  {res} = fcmp ogt double {lv}, {rv}");
            }
            BinOp::Ge => {
                let _ = writeln!(self.out, "  {res} = fcmp oge double {lv}, {rv}");
            }
        }
        res
    }

    fn emit_cast(&mut self, val: &str, src_tid: TypeId, dst_tid: TypeId) -> Result<String, String> {
        let src_ty = self.mir_type(src_tid)?;
        let dst_ty = self.mir_type(dst_tid)?;
        match (src_ty, dst_ty) {
            (MirType::Int | MirType::Enum { .. }, MirType::Int)
            | (MirType::Float, MirType::Float)
            | (MirType::Bool, MirType::Bool)
            | (MirType::Int, MirType::Enum { .. }) => Ok(val.to_string()),
            (MirType::Int | MirType::Enum { .. }, MirType::Float) => {
                let res = self.next_tmp("itof");
                let _ = writeln!(self.out, "  {res} = sitofp i64 {val} to double");
                Ok(res)
            }
            (MirType::Float, MirType::Int) => {
                // Guard NaN, +inf, -inf, and out-of-i64-range values before fptosi.
                // 2^63 = 0x43E0000000000000, -2^63 = 0xC3E0000000000000.
                let is_nan = self.next_tmp("fnan");
                let too_hi = self.next_tmp("fhi");
                let too_lo = self.next_tmp("flo");
                let bad1 = self.next_tmp("fbad1");
                let bad = self.next_tmp("fbad");
                let panic_lbl = self.next_label("cast_panic");
                let ok_lbl = self.next_label("cast_ok");
                let msg = self
                    .pool
                    .intern("cannot cast non-finite or out-of-range float to int");

                let _ = writeln!(self.out, "  {is_nan} = fcmp uno double {val}, 0.0");
                let _ = writeln!(
                    self.out,
                    "  {too_hi} = fcmp oge double {val}, 0x43E0000000000000"
                );
                let _ = writeln!(
                    self.out,
                    "  {too_lo} = fcmp olt double {val}, 0xC3E0000000000000"
                );
                let _ = writeln!(self.out, "  {bad1} = or i1 {is_nan}, {too_hi}");
                let _ = writeln!(self.out, "  {bad} = or i1 {bad1}, {too_lo}");
                let _ = writeln!(
                    self.out,
                    "  br i1 {bad}, label %{panic_lbl}, label %{ok_lbl}"
                );
                let _ = writeln!(self.out, "{panic_lbl}:");
                let _ = writeln!(self.out, "  call void @sp_panic(ptr {msg})");
                self.out.push_str("  unreachable\n");
                let _ = writeln!(self.out, "{ok_lbl}:");
                let res = self.next_tmp("ftoi");
                let _ = writeln!(self.out, "  {res} = fptosi double {val} to i64");
                Ok(res)
            }
            (MirType::Bool, MirType::Int) => {
                let res = self.next_tmp("btoi");
                let _ = writeln!(self.out, "  {res} = zext i1 {val} to i64");
                Ok(res)
            }
            (MirType::Int, MirType::Bool) => {
                let res = self.next_tmp("itob");
                let _ = writeln!(self.out, "  {res} = icmp ne i64 {val}, 0");
                Ok(res)
            }
            (s, d) => Err(format!("Unsupported cast from {s:?} to {d:?} in Phase 1B")),
        }
    }

    fn emit_terminator(&mut self, term: &Terminator) -> Result<(), String> {
        match term {
            Terminator::Goto { target } => {
                let _ = writeln!(self.out, "  br label %bb{target}");
                Ok(())
            }
            Terminator::Switch {
                value,
                targets,
                otherwise,
            } => {
                let (val, tid) = self.emit_operand(value)?;
                if self.is_bool(tid) {
                    let true_bb = targets
                        .iter()
                        .find(|t| t.value != 0)
                        .map_or(*otherwise, |t| t.target);
                    let false_bb = targets
                        .iter()
                        .find(|t| t.value == 0)
                        .map_or(*otherwise, |t| t.target);
                    let _ = writeln!(
                        self.out,
                        "  br i1 {val}, label %bb{true_bb}, label %bb{false_bb}"
                    );
                    return Ok(());
                }
                let _ = writeln!(self.out, "  switch i64 {val}, label %bb{otherwise} [");
                for t in targets {
                    let _ = writeln!(self.out, "    i64 {}, label %bb{}", t.value, t.target);
                }
                self.out.push_str("  ]\n");
                Ok(())
            }
            Terminator::Call {
                callee: Callee::Direct { func_id },
                args,
                dest,
                next_block,
                ..
            } => {
                let callee_fn = self
                    .program
                    .functions
                    .iter()
                    .find(|f| f.id == *func_id)
                    .ok_or_else(|| format!("invalid callee FuncId {func_id}"))?;
                let callee_sym = func_symbol(callee_fn);
                let ret_ty = llvm_ssa_type(self.program, callee_fn.return_type)?;

                let mut arg_strs = Vec::with_capacity(args.len());
                for arg in args {
                    let (aval, atid) = self.emit_operand(arg)?;
                    let aty = llvm_ssa_type(self.program, atid)?;
                    arg_strs.push(format!("{aty} {aval}"));
                }

                if self.is_void(callee_fn.return_type) {
                    let _ = writeln!(
                        self.out,
                        "  call void {callee_sym}({})",
                        arg_strs.join(", ")
                    );
                } else {
                    let res = self.next_tmp("call");
                    let _ = writeln!(
                        self.out,
                        "  {res} = call {ret_ty} {callee_sym}({})",
                        arg_strs.join(", ")
                    );
                    let (dest_ptr, dest_tid) = self.emit_lvalue_ptr(dest)?;
                    self.store_ssa_to_ptr(&res, &dest_ptr, dest_tid)?;
                }
                let _ = writeln!(self.out, "  br label %bb{next_block}");
                Ok(())
            }
            Terminator::Return => {
                if self.is_void(self.func.return_type) {
                    self.out.push_str("  ret void\n");
                } else {
                    let ret_ty = llvm_ssa_type(self.program, self.func.return_type)?;
                    let val = self.load_ssa_from_ptr("%loc_0", self.func.return_type)?;
                    let _ = writeln!(self.out, "  ret {ret_ty} {val}");
                }
                Ok(())
            }
            Terminator::Panic { message, .. } => {
                let msg_sym = self.pool.intern(message);
                let _ = writeln!(self.out, "  call void @sp_panic(ptr {msg_sym})");
                self.out.push_str("  unreachable\n");
                Ok(())
            }
            Terminator::Unreachable => {
                self.out.push_str("  unreachable\n");
                Ok(())
            }
            other => Err(format!(
                "Terminator {other:?} is not supported in Phase 1B LLVM codegen"
            )),
        }
    }
}

#[cfg(test)]
#[path = "codegen_test.rs"]
mod tests;
