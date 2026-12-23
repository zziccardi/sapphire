//! Post-lowering MIR simplification pass (`mir_simplify`).
//!
//! Strips `Statement::NoOp` placeholders left by earlier passes, threads
//! empty-statement `Goto` trampoline blocks, and prunes unreachable basic
//! blocks while compacting `BlockId`s densely before LLVM codegen.

use std::collections::VecDeque;

use sapphire_mir::{
    BasicBlock, BlockId, MirFunction, MirProgram, MirVerificationError, Statement, Terminator,
};

use crate::MirPass;

/// MIR cleanup pass run immediately before post-pass `mir_verify` and codegen.
#[derive(Debug, Default)]
pub struct MirSimplifyPass;

impl MirPass for MirSimplifyPass {
    fn name(&self) -> &'static str {
        "mir_simplify"
    }

    fn run(&self, program: &mut MirProgram) -> Result<(), MirVerificationError> {
        for func in &mut program.functions {
            if !func.blocks.is_empty() {
                simplify_function(func);
            }
        }
        Ok(())
    }
}

fn simplify_function(func: &mut MirFunction) {
    for block in &mut func.blocks {
        block
            .statements
            .retain(|stmt| !matches!(stmt, Statement::NoOp));
    }

    let redirect = compute_goto_redirects(&func.blocks);
    for block in &mut func.blocks {
        remap_terminator_targets(&mut block.terminator, &redirect);
    }

    prune_unreachable_blocks(func);
}

/// Resolves chains of empty `Goto` trampoline blocks to their final target.
fn compute_goto_redirects(blocks: &[BasicBlock]) -> Vec<BlockId> {
    let mut redirects: Vec<BlockId> = blocks.iter().map(|block| block.id).collect();
    for (start, slot) in redirects.iter_mut().enumerate() {
        // Keep entry block `bb0` anchored so control always enters at `bb0`.
        if start == 0 {
            continue;
        }
        let mut cursor = start;
        let mut steps = 0;
        while steps < blocks.len() {
            let block = &blocks[cursor];
            if !block.statements.is_empty() {
                break;
            }
            let Terminator::Goto { target } = block.terminator else {
                break;
            };
            let next = target as usize;
            if next == cursor || next >= blocks.len() {
                break;
            }
            cursor = next;
            steps += 1;
        }
        *slot = blocks[cursor].id;
    }
    redirects
}

fn remap_terminator_targets(terminator: &mut Terminator, map: &[BlockId]) {
    let remap = |target: &mut BlockId| {
        if let Some(&mapped) = map.get(*target as usize) {
            *target = mapped;
        }
    };
    match terminator {
        Terminator::Goto { target } => remap(target),
        Terminator::Switch {
            targets, otherwise, ..
        } => {
            for arm in targets {
                remap(&mut arm.target);
            }
            remap(otherwise);
        }
        Terminator::Call { next_block, .. }
        | Terminator::Yield {
            resume: next_block, ..
        } => remap(next_block),
        Terminator::Return | Terminator::Panic { .. } | Terminator::Unreachable => {}
    }
}

fn prune_unreachable_blocks(func: &mut MirFunction) {
    let count = func.blocks.len();
    let mut reachable = vec![false; count];
    let mut queue = VecDeque::new();
    reachable[0] = true;
    queue.push_back(0_usize);

    while let Some(idx) = queue.pop_front() {
        for succ in block_successors(&func.blocks[idx].terminator) {
            let succ_idx = succ as usize;
            if succ_idx < count && !reachable[succ_idx] {
                reachable[succ_idx] = true;
                queue.push_back(succ_idx);
            }
        }
    }

    if reachable.iter().all(|&seen| seen) {
        return;
    }

    let mut dense_map = vec![0_u32; count];
    let mut compacted = Vec::with_capacity(count);
    for (old_idx, block) in func.blocks.drain(..).enumerate() {
        if !reachable[old_idx] {
            continue;
        }
        let new_id = u32::try_from(compacted.len()).unwrap_or(0);
        dense_map[old_idx] = new_id;
        compacted.push(BasicBlock {
            id: new_id,
            statements: block.statements,
            terminator: block.terminator,
        });
    }
    for block in &mut compacted {
        remap_terminator_targets(&mut block.terminator, &dense_map);
    }
    func.blocks = compacted;
}

fn block_successors(terminator: &Terminator) -> Vec<BlockId> {
    match terminator {
        Terminator::Goto { target } => vec![*target],
        Terminator::Switch {
            targets, otherwise, ..
        } => {
            let mut succs: Vec<BlockId> = targets.iter().map(|arm| arm.target).collect();
            succs.push(*otherwise);
            succs
        }
        Terminator::Call { next_block, .. }
        | Terminator::Yield {
            resume: next_block, ..
        } => {
            vec![*next_block]
        }
        Terminator::Return | Terminator::Panic { .. } | Terminator::Unreachable => Vec::new(),
    }
}

#[cfg(test)]
#[path = "simplify_test.rs"]
mod tests;
