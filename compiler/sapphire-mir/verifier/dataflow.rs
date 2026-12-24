//! Function-level checks and forward dataflow verification of return local `_0`.

use std::collections::{HashMap, HashSet};

use super::MirVerifier;
use crate::ir::{
    BasicBlock, Callee, FuncKind, Lvalue, MirFunction, Operand, Projection, Rvalue, Statement,
    Terminator,
};
use crate::types::{BlockId, LocalId, MirType};

impl MirVerifier<'_> {
    pub(super) fn verify_function(&mut self, func: &MirFunction) {
        let context = format!("functions[{}]({})", func.id, func.name);
        self.verify_function_header(func, &context);

        if matches!(func.kind, FuncKind::ExternC { .. }) {
            if !func.blocks.is_empty() {
                self.record_error(format!(
                    "{context}: ExternC function must not have basic blocks"
                ));
            }
            return;
        }

        if func.locals.is_empty() {
            self.record_error(format!(
                "{context}: non-extern function must declare return local _0"
            ));
        } else if func.locals[0].type_id != func.return_type {
            self.record_error(format!(
                "{context}: _0 type {} does not match return_type {}",
                func.locals[0].type_id, func.return_type
            ));
        }

        if func.blocks.is_empty() {
            self.record_error(format!(
                "{context}: non-extern function must have at least entry bb0"
            ));
            return;
        }

        self.verify_multireturn_locals(func, &context);

        let mut successors = HashMap::new();
        let num_blocks = func.blocks.len();
        for (index, block) in func.blocks.iter().enumerate() {
            if block.id as usize != index {
                self.record_error(format!("{context}: blocks[{index}].id is {}", block.id));
            }
            let block_context = format!("{context}.bb{}", block.id);
            for (stmt_index, statement) in block.statements.iter().enumerate() {
                self.verify_statement(
                    statement,
                    func,
                    &format!("{block_context}.stmt[{stmt_index}]"),
                );
            }
            let block_successors =
                self.verify_terminator(&block.terminator, func, num_blocks, &block_context);
            successors.insert(block.id, block_successors);
        }

        self.verify_return_assigned(func, &successors, &context);
        self.verify_use_after_end_local(func, &successors, &context);
    }

    fn verify_function_header(&mut self, func: &MirFunction, context: &str) {
        self.check_type_id(func.return_type, context);
        match func.kind {
            FuncKind::Coroutine {
                yield_type,
                state_def,
            } => {
                if self.options.post_coroutine_transform {
                    self.record_error(format!(
                        "{context}: Coroutine function remains after coroutine_transform"
                    ));
                }
                self.check_type_id(yield_type, &format!("{context}.kind"));
                if let Some(state_def_id) = state_def {
                    self.check_typedef_id(state_def_id, &format!("{context}.kind"));
                }
            }
            FuncKind::Destructor { owner } => {
                self.check_typedef_id(owner, &format!("{context}.kind"));
            }
            FuncKind::Closure { env_def } => {
                self.check_typedef_id(env_def, &format!("{context}.kind"));
            }
            FuncKind::Normal | FuncKind::Test | FuncKind::ExternC { .. } => {}
        }

        for (index, local_decl) in func.locals.iter().enumerate() {
            if local_decl.id as usize != index {
                self.record_error(format!(
                    "{context}: locals[{index}].id is {}",
                    local_decl.id
                ));
            }
            self.check_type_id(local_decl.type_id, &format!("{context}._{}", local_decl.id));
        }
        let mut seen_params = HashSet::new();
        let is_extern = matches!(func.kind, FuncKind::ExternC { .. });
        for &param_id in &func.params {
            let Some(local_decl) = func.locals.get(param_id as usize) else {
                self.record_error(format!("{context}: invalid param LocalId _{param_id}"));
                continue;
            };
            if !is_extern && param_id == 0 {
                self.record_error(format!(
                    "{context}: return local _0 cannot appear in params"
                ));
            }
            if !seen_params.insert(param_id) {
                self.record_error(format!("{context}: duplicate param LocalId _{param_id}"));
            }
            if matches!(
                self.type_at(local_decl.type_id),
                Some(MirType::MultiReturn { .. })
            ) {
                self.record_error(format!(
                    "{context}: param _{param_id} cannot have MultiReturn type"
                ));
            }
        }
    }

    fn verify_multireturn_locals(&mut self, func: &MirFunction, context: &str) {
        let call_dest_locals: HashSet<LocalId> = func
            .blocks
            .iter()
            .filter_map(|block| match &block.terminator {
                Terminator::Call { dest, .. }
                    if dest.global_id.is_none() && dest.projections.is_empty() =>
                {
                    Some(dest.local)
                }
                _ => None,
            })
            .collect();

        for local_decl in &func.locals {
            if matches!(
                self.check_type_id(local_decl.type_id, &format!("{context}._{}", local_decl.id)),
                Some(MirType::MultiReturn { .. })
            ) && local_decl.id != 0
                && !call_dest_locals.contains(&local_decl.id)
            {
                self.record_error(format!(
                    "{context}._{}: MultiReturn local is only allowed as _0 or an immediate Call destination",
                    local_decl.id
                ));
            }
        }
    }

    fn verify_return_assigned(
        &mut self,
        func: &MirFunction,
        successors: &HashMap<BlockId, Vec<BlockId>>,
        context: &str,
    ) {
        if matches!(
            self.check_type_id(func.return_type, context),
            Some(MirType::Void)
        ) || matches!(func.kind, FuncKind::Coroutine { .. })
            || func.blocks.is_empty()
        {
            return;
        }

        // Standard forward must-analysis (intersection at CFG join points),
        // clearing `_0` whenever it is moved out, dropped, or ended.
        let mut entry_assigned: HashMap<BlockId, bool> = HashMap::from([(0, false)]);
        let mut exit_assigned: HashMap<BlockId, bool> = HashMap::new();
        let mut changed = true;
        while changed {
            changed = false;
            for block in &func.blocks {
                let Some(&in_val) = entry_assigned.get(&block.id) else {
                    continue;
                };
                let out_val = transfer_return_local(block, in_val);
                if exit_assigned.get(&block.id).copied() != Some(out_val) {
                    exit_assigned.insert(block.id, out_val);
                    changed = true;
                }
                let Some(next_blocks) = successors.get(&block.id) else {
                    continue;
                };
                for &next_block in next_blocks {
                    let previous = entry_assigned.get(&next_block).copied();
                    let merged = previous.map_or(out_val, |prev_val| prev_val && out_val);
                    if previous != Some(merged) {
                        entry_assigned.insert(next_block, merged);
                        changed = true;
                    }
                }
            }
        }

        for block in &func.blocks {
            let Some(&in_val) = entry_assigned.get(&block.id) else {
                continue;
            };
            if matches!(block.terminator, Terminator::Return)
                && !transfer_return_local(block, in_val)
            {
                self.record_error(format!(
                    "{context}.bb{}: Return reached without definite assignment to return lvalue _0",
                    block.id
                ));
            }
        }
    }

    fn verify_use_after_end_local(
        &mut self,
        func: &MirFunction,
        successors: &HashMap<BlockId, Vec<BlockId>>,
        context: &str,
    ) {
        let mut entry_ended: HashMap<BlockId, HashSet<LocalId>> =
            HashMap::from([(0, HashSet::new())]);
        let mut changed = true;
        while changed {
            changed = false;
            for block in &func.blocks {
                let Some(mut cur) = entry_ended.get(&block.id).cloned() else {
                    continue;
                };
                for stmt in &block.statements {
                    match stmt {
                        Statement::StartLocal { local } => {
                            cur.remove(local);
                        }
                        Statement::EndLocal { local } => {
                            cur.insert(*local);
                        }
                        _ => {}
                    }
                }
                let Some(next_blocks) = successors.get(&block.id) else {
                    continue;
                };
                for &next_block in next_blocks {
                    let entry = entry_ended.entry(next_block).or_default();
                    let before = entry.len();
                    entry.extend(cur.iter().copied());
                    if entry.len() != before {
                        changed = true;
                    }
                }
            }
        }

        for block in &func.blocks {
            let Some(mut cur) = entry_ended.get(&block.id).cloned() else {
                continue;
            };
            for (stmt_idx, stmt) in block.statements.iter().enumerate() {
                for loc in collect_stmt_used_locals(stmt) {
                    if cur.contains(&loc) {
                        self.record_error(format!(
                            "{context}.bb{}.stmt[{stmt_idx}]: use of local _{loc} after EndLocal",
                            block.id
                        ));
                    }
                }
                match stmt {
                    Statement::StartLocal { local } => {
                        cur.remove(local);
                    }
                    Statement::EndLocal { local } => {
                        cur.insert(*local);
                    }
                    _ => {}
                }
            }
            for loc in collect_term_used_locals(&block.terminator) {
                if cur.contains(&loc) {
                    self.record_error(format!(
                        "{context}.bb{}: use of local _{loc} after EndLocal in terminator",
                        block.id
                    ));
                }
            }
        }
    }
}

const fn is_whole_return_local(lvalue: &Lvalue) -> bool {
    lvalue.global_id.is_none() && lvalue.local == 0 && lvalue.projections.is_empty()
}

const fn operand_moves_zero(operand: &Operand) -> bool {
    matches!(operand, Operand::Move { lvalue } if is_whole_return_local(lvalue))
}

fn rvalue_moves_zero(rvalue: &Rvalue) -> bool {
    match rvalue {
        Rvalue::Use { operand }
        | Rvalue::UnaryOp { operand, .. }
        | Rvalue::Cast { operand, .. } => operand_moves_zero(operand),
        Rvalue::BinaryOp { lhs, rhs, .. } => operand_moves_zero(lhs) || operand_moves_zero(rhs),
        Rvalue::Aggregate { fields, .. } => fields.iter().any(operand_moves_zero),
        Rvalue::CloneProto {
            proto, overrides, ..
        } => operand_moves_zero(proto) || overrides.iter().any(|ov| operand_moves_zero(&ov.value)),
        Rvalue::MakeClosure { env: op, .. }
        | Rvalue::MakeTraitUnion { value: op, .. }
        | Rvalue::MakeDynamicTrait { value: op, .. } => operand_moves_zero(op),
        Rvalue::Tag { .. } | Rvalue::ExplicitCopy { .. } => false,
    }
}

fn transfer_return_local(block: &BasicBlock, in_val: bool) -> bool {
    let mut cur = in_val;
    for stmt in &block.statements {
        match stmt {
            Statement::Assign { lvalue, rvalue, .. } => {
                if rvalue_moves_zero(rvalue) {
                    cur = false;
                }
                if is_whole_return_local(lvalue) {
                    cur = true;
                }
            }
            Statement::Drop { lvalue, .. } if is_whole_return_local(lvalue) => {
                cur = false;
            }
            Statement::EndLocal { local: 0 } => {
                cur = false;
            }
            _ => {}
        }
    }
    match &block.terminator {
        Terminator::Call {
            callee, args, dest, ..
        } => {
            let callee_moves =
                matches!(callee, Callee::Indirect { operand } if operand_moves_zero(operand));
            if callee_moves || args.iter().any(operand_moves_zero) {
                cur = false;
            }
            if is_whole_return_local(dest) {
                cur = true;
            }
        }
        Terminator::Switch { value, .. } | Terminator::Yield { value, .. }
            if operand_moves_zero(value) =>
        {
            cur = false;
        }
        _ => {}
    }
    cur
}

fn collect_lvalue_locals(lvalue: &Lvalue, out: &mut Vec<LocalId>) {
    if lvalue.global_id.is_none() {
        out.push(lvalue.local);
    }
    for proj in &lvalue.projections {
        if let Projection::Index { local } = proj {
            out.push(*local);
        }
    }
}

fn collect_operand_locals(operand: &Operand, out: &mut Vec<LocalId>) {
    match operand {
        Operand::Copy { lvalue }
        | Operand::Move { lvalue }
        | Operand::Borrow { lvalue }
        | Operand::BorrowVar { lvalue } => collect_lvalue_locals(lvalue, out),
        Operand::Const { .. } => {}
    }
}

fn collect_rvalue_locals(rvalue: &Rvalue, out: &mut Vec<LocalId>) {
    match rvalue {
        Rvalue::Use { operand }
        | Rvalue::UnaryOp { operand, .. }
        | Rvalue::Cast { operand, .. } => collect_operand_locals(operand, out),
        Rvalue::BinaryOp { lhs, rhs, .. } => {
            collect_operand_locals(lhs, out);
            collect_operand_locals(rhs, out);
        }
        Rvalue::Aggregate { fields, .. } => {
            for f in fields {
                collect_operand_locals(f, out);
            }
        }
        Rvalue::Tag { lvalue } | Rvalue::ExplicitCopy { lvalue } => {
            collect_lvalue_locals(lvalue, out);
        }
        Rvalue::CloneProto {
            proto,
            arena,
            overrides,
        } => {
            collect_operand_locals(proto, out);
            if let Some(a) = arena {
                collect_lvalue_locals(a, out);
            }
            for ov in overrides {
                collect_operand_locals(&ov.value, out);
            }
        }
        Rvalue::MakeClosure { env: op, .. }
        | Rvalue::MakeTraitUnion { value: op, .. }
        | Rvalue::MakeDynamicTrait { value: op, .. } => collect_operand_locals(op, out),
    }
}

fn collect_stmt_used_locals(stmt: &Statement) -> Vec<LocalId> {
    let mut out = Vec::new();
    match stmt {
        Statement::Assign { lvalue, rvalue, .. } => {
            collect_lvalue_locals(lvalue, &mut out);
            collect_rvalue_locals(rvalue, &mut out);
        }
        Statement::Drop { lvalue, flag, .. } => {
            collect_lvalue_locals(lvalue, &mut out);
            if let Some(f) = flag {
                out.push(*f);
            }
        }
        Statement::ArenaRegister { arena, value, .. } => {
            collect_lvalue_locals(arena, &mut out);
            collect_lvalue_locals(value, &mut out);
        }
        Statement::StartLocal { .. }
        | Statement::EndLocal { .. }
        | Statement::SetDropFlag { .. }
        | Statement::NoOp => {}
    }
    out
}

fn collect_term_used_locals(term: &Terminator) -> Vec<LocalId> {
    let mut out = Vec::new();
    match term {
        Terminator::Switch { value, .. } | Terminator::Yield { value, .. } => {
            collect_operand_locals(value, &mut out);
        }
        Terminator::Call {
            callee, args, dest, ..
        } => {
            if let Callee::Indirect { operand } = callee {
                collect_operand_locals(operand, &mut out);
            }
            for a in args {
                collect_operand_locals(a, &mut out);
            }
            collect_lvalue_locals(dest, &mut out);
        }
        Terminator::Goto { .. }
        | Terminator::Return
        | Terminator::Panic { .. }
        | Terminator::Unreachable => {}
    }
    out
}
