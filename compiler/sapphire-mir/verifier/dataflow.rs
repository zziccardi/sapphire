//! Function-level checks and forward dataflow verification of return local `_0`.

use std::collections::{HashMap, HashSet};

use super::MirVerifier;
use crate::ir::{BasicBlock, FuncKind, MirFunction, Statement, Terminator};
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
        for &param_id in &func.params {
            if (param_id as usize) >= func.locals.len() {
                self.record_error(format!("{context}: invalid param LocalId _{param_id}"));
            }
        }
    }

    fn verify_multireturn_locals(&mut self, func: &MirFunction, context: &str) {
        // Sapphire has no first-class tuple type, so `MultiReturn` packs are
        // restricted to the return slot `_0` and immediate `Call` destinations
        // that are unpacked by field projections right after the call.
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
        let assigns_return_local: HashMap<BlockId, bool> = func
            .blocks
            .iter()
            .map(|block| (block.id, block_assigns_return_local(block)))
            .collect();

        // Standard forward must-analysis (intersection at CFG join points):
        // `_0` is definitely assigned on entry to a block iff every reachable
        // predecessor exits with `_0` assigned.
        let mut entry_assigned: HashMap<BlockId, bool> = HashMap::from([(0, false)]);
        let mut exit_assigned: HashMap<BlockId, bool> = HashMap::new();
        let mut changed = true;
        while changed {
            changed = false;
            for block in &func.blocks {
                let Some(&in_val) = entry_assigned.get(&block.id) else {
                    continue;
                };
                let out_val = in_val || assigns_return_local[&block.id];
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
                && !(in_val || assigns_return_local[&block.id])
            {
                self.record_error(format!(
                    "{context}.bb{}: Return reached without definite assignment to return lvalue _0",
                    block.id
                ));
            }
        }
    }
}

/// Returns `true` if `block` unconditionally writes the whole return slot `_0`.
fn block_assigns_return_local(block: &BasicBlock) -> bool {
    // Guard `global_id.is_none()` so writing `@global` ID `0` (which carries
    // placeholder `local: 0`) never aliases the return local `_0`.
    let assigned_by_stmt = block.statements.iter().any(|statement| {
        matches!(
            statement,
            Statement::Assign { lvalue, .. }
                if lvalue.global_id.is_none()
                    && lvalue.local == 0
                    && lvalue.projections.is_empty()
        )
    });
    let assigned_by_call = matches!(
        &block.terminator,
        Terminator::Call { dest, .. }
            if dest.global_id.is_none()
                && dest.local == 0
                && dest.projections.is_empty()
    );
    assigned_by_stmt || assigned_by_call
}
