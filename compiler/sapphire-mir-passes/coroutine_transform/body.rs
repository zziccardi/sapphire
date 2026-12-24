//! Synthesizes `__coro_step`, `__coro_is_done`, and `__coro_reset` for one
//! lowered stackless coroutine state struct.

use std::collections::HashMap;

use sapphire_mir::{
    AggregateKind, BasicBlock, BinOp, BlockId, Callee, ConstValue, FuncId, FuncKind, LocalDecl,
    LocalId, Lvalue, MirFunction, MirSpan, MirType, Operand, Projection, Rvalue, Statement,
    SwitchTarget, Terminator, TypeId,
};

/// How an original coroutine local maps into the state-machine frame or stack.
#[derive(Debug, Clone, Copy)]
pub(super) enum LocalStorage {
    /// Original parameter saved in frame field `field_idx` for `.reset()`.
    Param { field_idx: u32 },
    /// Scalar (`int`/`float`/`bool`) live across a `yield`, stored directly in
    /// frame field `field_idx`.
    DirectScalar { field_idx: u32 },
    /// Drop-flag `bool` live across a `yield`: backed by a frame field
    /// (recorded in `drop_flag_slots`) and synced with `shadow_local`.
    DropFlag { shadow_local: LocalId },
    /// Aggregate/RC/optional local live across a `yield`, stored as
    /// `Optional<inner_type>` in frame field `field_idx`.
    OptionalSlot {
        field_idx: u32,
        inner_type: TypeId,
        opt_type: TypeId,
    },
    /// Intra-step local kept on `__coro_step`'s stack frame.
    Stack { local_id: LocalId },
}

/// Metadata describing one coroutine's synthesized `__CoroState` layout.
pub(super) struct CoroutineFrameLayout {
    pub yield_type: TypeId,
    pub yield_is_void: bool,
    pub step_return_type: TypeId,
    pub int_type_id: TypeId,
    pub bool_type_id: TypeId,
    pub void_type_id: TypeId,
    pub state_borrow_mut_tid: TypeId,
    pub state_borrow_imm_tid: TypeId,
    pub storage: HashMap<LocalId, LocalStorage>,
    pub optional_slots: Vec<(u32, TypeId)>,
    pub drop_flag_slots: Vec<(u32, LocalId)>,
}

fn frame_field_lvalue(field_idx: u32, tail: &[Projection]) -> Lvalue {
    let mut projections = Vec::with_capacity(tail.len() + 2);
    projections.push(Projection::Deref);
    projections.push(Projection::Field { index: field_idx });
    projections.extend(tail.iter().cloned());
    Lvalue {
        local: 1,
        projections,
        global_id: None,
    }
}

fn frame_unwrapped_lvalue(field_idx: u32, tail: &[Projection]) -> Lvalue {
    let mut projections = Vec::with_capacity(tail.len() + 3);
    projections.push(Projection::Deref);
    projections.push(Projection::Field { index: field_idx });
    projections.push(Projection::UnwrapOptional);
    projections.extend(tail.iter().cloned());
    Lvalue {
        local: 1,
        projections,
        global_id: None,
    }
}

struct StepRewriter<'a> {
    layout: &'a CoroutineFrameLayout,
    locals: Vec<LocalDecl>,
    extra_blocks: Vec<BasicBlock>,
    next_block_id: u32,
}

impl StepRewriter<'_> {
    fn alloc_temp(&mut self, type_id: TypeId) -> LocalId {
        let id = u32::try_from(self.locals.len()).unwrap_or(0);
        self.locals.push(LocalDecl::temp(id, type_id));
        id
    }

    fn rewrite_index_projs(
        &mut self,
        projections: &mut [Projection],
        pre_stmts: &mut Vec<Statement>,
        span: &MirSpan,
    ) {
        for proj in projections {
            if let Projection::Index { local } = proj {
                match self.layout.storage.get(local).copied() {
                    Some(LocalStorage::Stack { local_id }) => *local = local_id,
                    Some(LocalStorage::DropFlag { shadow_local, .. }) => *local = shadow_local,
                    Some(
                        LocalStorage::Param { field_idx }
                        | LocalStorage::DirectScalar { field_idx },
                    ) => {
                        let tmp = self.alloc_temp(self.layout.int_type_id);
                        pre_stmts.push(Statement::Assign {
                            lvalue: Lvalue::local(tmp),
                            rvalue: Rvalue::Use {
                                operand: Operand::Copy {
                                    lvalue: frame_field_lvalue(field_idx, &[]),
                                },
                            },
                            span: span.clone(),
                        });
                        *local = tmp;
                    }
                    Some(LocalStorage::OptionalSlot { field_idx, .. }) => {
                        let tmp = self.alloc_temp(self.layout.int_type_id);
                        pre_stmts.push(Statement::Assign {
                            lvalue: Lvalue::local(tmp),
                            rvalue: Rvalue::Use {
                                operand: Operand::Copy {
                                    lvalue: frame_unwrapped_lvalue(field_idx, &[]),
                                },
                            },
                            span: span.clone(),
                        });
                        *local = tmp;
                    }
                    None => {}
                }
            }
        }
    }

    fn rewrite_lvalue(
        &mut self,
        mut lv: Lvalue,
        pre_stmts: &mut Vec<Statement>,
        span: &MirSpan,
    ) -> Lvalue {
        self.rewrite_index_projs(&mut lv.projections, pre_stmts, span);
        if lv.global_id.is_some() {
            return lv;
        }
        match self.layout.storage.get(&lv.local).copied() {
            Some(LocalStorage::Stack { local_id }) => Lvalue {
                local: local_id,
                projections: lv.projections,
                global_id: None,
            },
            Some(LocalStorage::DropFlag { shadow_local, .. }) => Lvalue {
                local: shadow_local,
                projections: lv.projections,
                global_id: None,
            },
            Some(LocalStorage::Param { field_idx } | LocalStorage::DirectScalar { field_idx }) => {
                frame_field_lvalue(field_idx, &lv.projections)
            }
            Some(LocalStorage::OptionalSlot { field_idx, .. }) => {
                frame_unwrapped_lvalue(field_idx, &lv.projections)
            }
            None => lv,
        }
    }

    fn rewrite_operand(
        &mut self,
        op: Operand,
        pre_stmts: &mut Vec<Statement>,
        post_clear: &mut Vec<(u32, TypeId)>,
        span: &MirSpan,
    ) -> Operand {
        match op {
            Operand::Copy { lvalue } => Operand::Copy {
                lvalue: self.rewrite_lvalue(lvalue, pre_stmts, span),
            },
            Operand::Borrow { lvalue } => Operand::Borrow {
                lvalue: self.rewrite_lvalue(lvalue, pre_stmts, span),
            },
            Operand::BorrowVar { lvalue } => Operand::BorrowVar {
                lvalue: self.rewrite_lvalue(lvalue, pre_stmts, span),
            },
            Operand::Move { lvalue } => {
                if lvalue.global_id.is_none() && lvalue.projections.is_empty() {
                    match self.layout.storage.get(&lvalue.local).copied() {
                        Some(LocalStorage::Param { field_idx }) => {
                            // Preserve initial parameter in frame for `.reset()`.
                            return Operand::Copy {
                                lvalue: frame_field_lvalue(field_idx, &[]),
                            };
                        }
                        Some(LocalStorage::OptionalSlot {
                            field_idx,
                            opt_type,
                            ..
                        }) => {
                            // Clear slot tag after move so early drop/reset does not double-free.
                            post_clear.push((field_idx, opt_type));
                            return Operand::Move {
                                lvalue: frame_unwrapped_lvalue(field_idx, &[]),
                            };
                        }
                        _ => {}
                    }
                }
                Operand::Move {
                    lvalue: self.rewrite_lvalue(lvalue, pre_stmts, span),
                }
            }
            Operand::Const { .. } => op,
        }
    }

    fn rewrite_rvalue(
        &mut self,
        rv: Rvalue,
        pre_stmts: &mut Vec<Statement>,
        post_clear: &mut Vec<(u32, TypeId)>,
        span: &MirSpan,
    ) -> Rvalue {
        match rv {
            Rvalue::Use { operand } => Rvalue::Use {
                operand: self.rewrite_operand(operand, pre_stmts, post_clear, span),
            },
            Rvalue::BinaryOp { op, lhs, rhs } => Rvalue::BinaryOp {
                op,
                lhs: self.rewrite_operand(lhs, pre_stmts, post_clear, span),
                rhs: self.rewrite_operand(rhs, pre_stmts, post_clear, span),
            },
            Rvalue::UnaryOp { op, operand } => Rvalue::UnaryOp {
                op,
                operand: self.rewrite_operand(operand, pre_stmts, post_clear, span),
            },
            Rvalue::Cast {
                operand,
                target_type,
            } => Rvalue::Cast {
                operand: self.rewrite_operand(operand, pre_stmts, post_clear, span),
                target_type,
            },
            Rvalue::Aggregate {
                aggregate_kind,
                fields,
            } => Rvalue::Aggregate {
                aggregate_kind,
                fields: fields
                    .into_iter()
                    .map(|f| self.rewrite_operand(f, pre_stmts, post_clear, span))
                    .collect(),
            },
            Rvalue::Tag { lvalue } => Rvalue::Tag {
                lvalue: self.rewrite_lvalue(lvalue, pre_stmts, span),
            },
            Rvalue::ExplicitCopy { lvalue } => Rvalue::ExplicitCopy {
                lvalue: self.rewrite_lvalue(lvalue, pre_stmts, span),
            },
            Rvalue::CloneProto {
                proto,
                arena,
                overrides,
            } => self
                .rewrite_clone_proto_rvalue(proto, arena, overrides, pre_stmts, post_clear, span),
            Rvalue::MakeClosure { func_id, env } => Rvalue::MakeClosure {
                func_id,
                env: self.rewrite_operand(env, pre_stmts, post_clear, span),
            },
            Rvalue::MakeTraitUnion {
                value,
                trait_def,
                concrete_def,
            } => Rvalue::MakeTraitUnion {
                value: self.rewrite_operand(value, pre_stmts, post_clear, span),
                trait_def,
                concrete_def,
            },
            Rvalue::MakeDynamicTrait {
                value,
                trait_def,
                concrete_def,
            } => Rvalue::MakeDynamicTrait {
                value: self.rewrite_operand(value, pre_stmts, post_clear, span),
                trait_def,
                concrete_def,
            },
        }
    }

    fn rewrite_clone_proto_rvalue(
        &mut self,
        proto: Operand,
        arena: Option<Lvalue>,
        mut overrides: Vec<sapphire_mir::CloneOverride>,
        pre_stmts: &mut Vec<Statement>,
        post_clear: &mut Vec<(u32, TypeId)>,
        span: &MirSpan,
    ) -> Rvalue {
        let proto = self.rewrite_operand(proto, pre_stmts, post_clear, span);
        let arena = arena.map(|a| self.rewrite_lvalue(a, pre_stmts, span));
        for ov in &mut overrides {
            let old_val = std::mem::replace(
                &mut ov.value,
                Operand::Const {
                    value: ConstValue::Void,
                    type_id: self.layout.void_type_id,
                },
            );
            ov.value = self.rewrite_operand(old_val, pre_stmts, post_clear, span);
        }
        Rvalue::CloneProto {
            proto,
            arena,
            overrides,
        }
    }

    fn emit_post_clears(out: &mut Vec<Statement>, clears: Vec<(u32, TypeId)>, span: &MirSpan) {
        for (field_idx, opt_tid) in clears {
            out.push(Statement::Assign {
                lvalue: frame_field_lvalue(field_idx, &[]),
                rvalue: Rvalue::Use {
                    operand: Operand::Const {
                        value: ConstValue::None,
                        type_id: opt_tid,
                    },
                },
                span: span.clone(),
            });
        }
    }

    fn rewrite_statement(&mut self, stmt: Statement, out: &mut Vec<Statement>) {
        match stmt {
            Statement::StartLocal { local } => match self.layout.storage.get(&local).copied() {
                Some(LocalStorage::Stack { local_id }) => {
                    out.push(Statement::StartLocal { local: local_id });
                }
                _ => out.push(Statement::NoOp),
            },
            Statement::EndLocal { local } => match self.layout.storage.get(&local).copied() {
                Some(LocalStorage::Stack { local_id }) => {
                    out.push(Statement::EndLocal { local: local_id });
                }
                _ => out.push(Statement::NoOp),
            },
            Statement::SetDropFlag { flag, active } => {
                let target_flag = match self.layout.storage.get(&flag).copied() {
                    Some(LocalStorage::Stack { local_id }) => local_id,
                    Some(LocalStorage::DropFlag { shadow_local, .. }) => shadow_local,
                    _ => flag,
                };
                out.push(Statement::SetDropFlag {
                    flag: target_flag,
                    active,
                });
            }
            Statement::Drop { lvalue, flag, span } => {
                self.rewrite_drop_statement(lvalue, flag, span, out);
            }
            Statement::Assign {
                lvalue,
                rvalue,
                span,
            } => self.rewrite_assign(lvalue, rvalue, span, out),
            Statement::ArenaRegister {
                arena,
                value,
                destructor,
            } => {
                let empty = MirSpan::empty();
                let arena = self.rewrite_lvalue(arena, out, &empty);
                let value = self.rewrite_lvalue(value, out, &empty);
                out.push(Statement::ArenaRegister {
                    arena,
                    value,
                    destructor,
                });
            }
            Statement::NoOp => out.push(Statement::NoOp),
        }
    }

    fn rewrite_drop_statement(
        &mut self,
        lvalue: Lvalue,
        flag: Option<LocalId>,
        span: MirSpan,
        out: &mut Vec<Statement>,
    ) {
        let mapped_flag = flag.map(|f| match self.layout.storage.get(&f).copied() {
            Some(LocalStorage::Stack { local_id }) => local_id,
            Some(LocalStorage::DropFlag { shadow_local }) => shadow_local,
            _ => f,
        });
        if lvalue.global_id.is_none() && lvalue.projections.is_empty() {
            match self.layout.storage.get(&lvalue.local).copied() {
                Some(LocalStorage::Param { .. }) => {
                    // Coroutine parameters live in `__CoroState` so
                    // `.reset()` can replay them; dropping `__CoroState`
                    // releases them once.
                    out.push(Statement::NoOp);
                    return;
                }
                Some(LocalStorage::OptionalSlot {
                    field_idx,
                    opt_type,
                    ..
                }) => {
                    let slot_lv = frame_field_lvalue(field_idx, &[]);
                    out.push(Statement::Drop {
                        lvalue: slot_lv.clone(),
                        flag: None,
                        span: span.clone(),
                    });
                    out.push(Statement::Assign {
                        lvalue: slot_lv,
                        rvalue: Rvalue::Use {
                            operand: Operand::Const {
                                value: ConstValue::None,
                                type_id: opt_type,
                            },
                        },
                        span,
                    });
                    return;
                }
                _ => {}
            }
        }
        let rewritten_lv = self.rewrite_lvalue(lvalue, out, &span);
        out.push(Statement::Drop {
            lvalue: rewritten_lv,
            flag: mapped_flag,
            span,
        });
    }

    fn rewrite_assign(
        &mut self,
        lvalue: Lvalue,
        rvalue: Rvalue,
        span: MirSpan,
        out: &mut Vec<Statement>,
    ) {
        let mut post_clear = Vec::new();
        let source_rvalue = self.rewrite_rvalue(rvalue, out, &mut post_clear, &span);
        if lvalue.global_id.is_none() && lvalue.projections.is_empty() {
            if let Some(LocalStorage::OptionalSlot {
                field_idx,
                inner_type,
                ..
            }) = self.layout.storage.get(&lvalue.local).copied()
            {
                let tmp = self.alloc_temp(inner_type);
                out.push(Statement::Assign {
                    lvalue: Lvalue::local(tmp),
                    rvalue: source_rvalue,
                    span: span.clone(),
                });
                Self::emit_post_clears(out, post_clear, &span);
                out.push(Statement::Assign {
                    lvalue: frame_field_lvalue(field_idx, &[]),
                    rvalue: Rvalue::Aggregate {
                        aggregate_kind: AggregateKind::Optional { inner_type },
                        fields: vec![Operand::Move {
                            lvalue: Lvalue::local(tmp),
                        }],
                    },
                    span,
                });
                return;
            }
        }
        let target_lvalue = self.rewrite_lvalue(lvalue, out, &span);
        out.push(Statement::Assign {
            lvalue: target_lvalue,
            rvalue: source_rvalue,
            span: span.clone(),
        });
        Self::emit_post_clears(out, post_clear, &span);
    }

    fn emit_save_drop_flags(&self, out: &mut Vec<Statement>, span: &MirSpan) {
        for &(field_idx, shadow_local) in &self.layout.drop_flag_slots {
            out.push(Statement::Assign {
                lvalue: frame_field_lvalue(field_idx, &[]),
                rvalue: Rvalue::Use {
                    operand: Operand::Copy {
                        lvalue: Lvalue::local(shadow_local),
                    },
                },
                span: span.clone(),
            });
        }
    }

    fn rewrite_terminator(
        &mut self,
        term: Terminator,
        out_stmts: &mut Vec<Statement>,
        yield_state: Option<i64>,
    ) -> Terminator {
        let empty = MirSpan::empty();
        match term {
            Terminator::Goto { target } => Terminator::Goto { target: target + 1 },
            Terminator::Switch {
                value,
                targets,
                otherwise,
            } => {
                let mut post_clear = Vec::new();
                let value = self.rewrite_operand(value, out_stmts, &mut post_clear, &empty);
                Self::emit_post_clears(out_stmts, post_clear, &empty);
                let shifted_targets = targets
                    .into_iter()
                    .map(|t| SwitchTarget {
                        value: t.value,
                        target: t.target + 1,
                    })
                    .collect();
                Terminator::Switch {
                    value,
                    targets: shifted_targets,
                    otherwise: otherwise + 1,
                }
            }
            Terminator::Call {
                callee,
                args,
                dest,
                next_block,
                span,
            } => self.rewrite_call_terminator(callee, args, dest, next_block, span, out_stmts),
            Terminator::Yield { value, span, .. } => {
                self.rewrite_yield_terminator(value, yield_state, &span, out_stmts)
            }
            Terminator::Return => {
                out_stmts.push(Statement::Assign {
                    lvalue: frame_field_lvalue(0, &[]),
                    rvalue: Rvalue::Use {
                        operand: Operand::Const {
                            value: ConstValue::Int { value: -1 },
                            type_id: self.layout.int_type_id,
                        },
                    },
                    span: empty.clone(),
                });
                if !self.layout.yield_is_void {
                    out_stmts.push(Statement::Assign {
                        lvalue: Lvalue::local(0),
                        rvalue: Rvalue::Use {
                            operand: Operand::Const {
                                value: ConstValue::None,
                                type_id: self.layout.step_return_type,
                            },
                        },
                        span: empty,
                    });
                }
                Terminator::Return
            }
            Terminator::Panic { message, span } => Terminator::Panic { message, span },
            Terminator::Unreachable => Terminator::Unreachable,
        }
    }

    fn rewrite_yield_terminator(
        &mut self,
        value: Operand,
        yield_state: Option<i64>,
        span: &MirSpan,
        out_stmts: &mut Vec<Statement>,
    ) -> Terminator {
        let mut post_clear = Vec::new();
        let value = self.rewrite_operand(value, out_stmts, &mut post_clear, span);
        self.emit_save_drop_flags(out_stmts, span);
        let next_state = yield_state.unwrap_or(-1);
        out_stmts.push(Statement::Assign {
            lvalue: frame_field_lvalue(0, &[]),
            rvalue: Rvalue::Use {
                operand: Operand::Const {
                    value: ConstValue::Int { value: next_state },
                    type_id: self.layout.int_type_id,
                },
            },
            span: span.clone(),
        });
        if !self.layout.yield_is_void {
            out_stmts.push(Statement::Assign {
                lvalue: Lvalue::local(0),
                rvalue: Rvalue::Aggregate {
                    aggregate_kind: AggregateKind::Optional {
                        inner_type: self.layout.yield_type,
                    },
                    fields: vec![value],
                },
                span: span.clone(),
            });
        }
        Self::emit_post_clears(out_stmts, post_clear, span);
        Terminator::Return
    }

    fn rewrite_call_terminator(
        &mut self,
        callee: Callee,
        args: Vec<Operand>,
        dest: Lvalue,
        next_block: BlockId,
        span: MirSpan,
        out_stmts: &mut Vec<Statement>,
    ) -> Terminator {
        let mut post_clear = Vec::new();
        let callee = match callee {
            Callee::Indirect { operand } => Callee::Indirect {
                operand: self.rewrite_operand(operand, out_stmts, &mut post_clear, &span),
            },
            other => other,
        };
        let args: Vec<Operand> = args
            .into_iter()
            .map(|a| self.rewrite_operand(a, out_stmts, &mut post_clear, &span))
            .collect();

        let shifted_next = next_block + 1;
        let opt_dest = if dest.global_id.is_none() && dest.projections.is_empty() {
            match self.layout.storage.get(&dest.local).copied() {
                Some(LocalStorage::OptionalSlot {
                    field_idx,
                    inner_type,
                    ..
                }) => Some((field_idx, inner_type)),
                _ => None,
            }
        } else {
            None
        };

        if opt_dest.is_none() && post_clear.is_empty() {
            let rewritten_dest = self.rewrite_lvalue(dest, out_stmts, &span);
            return Terminator::Call {
                callee,
                args,
                dest: rewritten_dest,
                next_block: shifted_next,
                span,
            };
        }

        let landing_id = self.next_block_id;
        self.next_block_id += 1;
        let mut landing_stmts = Vec::new();
        Self::emit_post_clears(&mut landing_stmts, post_clear, &span);

        let call_dest = if let Some((field_idx, inner_type)) = opt_dest {
            let tmp = self.alloc_temp(inner_type);
            landing_stmts.push(Statement::Assign {
                lvalue: frame_field_lvalue(field_idx, &[]),
                rvalue: Rvalue::Aggregate {
                    aggregate_kind: AggregateKind::Optional { inner_type },
                    fields: vec![Operand::Move {
                        lvalue: Lvalue::local(tmp),
                    }],
                },
                span: span.clone(),
            });
            Lvalue::local(tmp)
        } else {
            self.rewrite_lvalue(dest, out_stmts, &span)
        };

        self.extra_blocks.push(BasicBlock {
            id: landing_id,
            statements: landing_stmts,
            terminator: Terminator::Goto {
                target: shifted_next,
            },
        });
        Terminator::Call {
            callee,
            args,
            dest: call_dest,
            next_block: landing_id,
            span,
        }
    }
}

fn collect_yield_states(orig_func: &MirFunction) -> (HashMap<BlockId, i64>, Vec<SwitchTarget>) {
    let mut yield_states: HashMap<BlockId, i64> = HashMap::new();
    let mut resume_targets: Vec<SwitchTarget> = vec![SwitchTarget {
        value: 0,
        target: 1,
    }];
    let mut next_state = 1_i64;
    for block in &orig_func.blocks {
        if let Terminator::Yield { resume, .. } = block.terminator {
            yield_states.insert(block.id, next_state);
            resume_targets.push(SwitchTarget {
                value: next_state,
                target: resume + 1,
            });
            next_state += 1;
        }
    }
    (yield_states, resume_targets)
}

fn build_step_dispatch_block(
    rewriter: &mut StepRewriter<'_>,
    resume_targets: Vec<SwitchTarget>,
    done_bb_id: BlockId,
    span: &MirSpan,
) -> BasicBlock {
    let state_local = rewriter.alloc_temp(rewriter.layout.int_type_id);
    let mut stmts = vec![Statement::Assign {
        lvalue: Lvalue::local(state_local),
        rvalue: Rvalue::Use {
            operand: Operand::Copy {
                lvalue: frame_field_lvalue(0, &[]),
            },
        },
        span: span.clone(),
    }];
    for &(field_idx, shadow_local) in &rewriter.layout.drop_flag_slots {
        stmts.push(Statement::Assign {
            lvalue: Lvalue::local(shadow_local),
            rvalue: Rvalue::Use {
                operand: Operand::Copy {
                    lvalue: frame_field_lvalue(field_idx, &[]),
                },
            },
            span: span.clone(),
        });
    }
    BasicBlock {
        id: 0,
        statements: stmts,
        terminator: Terminator::Switch {
            value: Operand::Copy {
                lvalue: Lvalue::local(state_local),
            },
            targets: resume_targets,
            otherwise: done_bb_id,
        },
    }
}

/// Builds `__coro_step_<name>(self: borrow var State) -> StepRet`.
pub(super) fn build_coro_step_fn(
    step_func_id: FuncId,
    orig_func: &MirFunction,
    layout: &CoroutineFrameLayout,
    initial_locals: Vec<LocalDecl>,
) -> MirFunction {
    let (yield_states, resume_targets) = collect_yield_states(orig_func);
    let orig_len = u32::try_from(orig_func.blocks.len()).unwrap_or(0);
    let done_bb_id = orig_len + 1;
    let mut rewriter = StepRewriter {
        layout,
        locals: initial_locals,
        extra_blocks: Vec::new(),
        next_block_id: done_bb_id + 1,
    };

    let mut blocks = Vec::with_capacity(orig_func.blocks.len() + 2);
    blocks.push(build_step_dispatch_block(
        &mut rewriter,
        resume_targets,
        done_bb_id,
        &orig_func.span,
    ));

    for block in orig_func.blocks.iter().cloned() {
        let mut new_stmts = Vec::with_capacity(block.statements.len());
        for stmt in block.statements {
            rewriter.rewrite_statement(stmt, &mut new_stmts);
        }
        let y_state = yield_states.get(&block.id).copied();
        let new_term = rewriter.rewrite_terminator(block.terminator, &mut new_stmts, y_state);
        blocks.push(BasicBlock {
            id: block.id + 1,
            statements: new_stmts,
            terminator: new_term,
        });
    }

    let mut done_stmts = Vec::new();
    if !layout.yield_is_void {
        done_stmts.push(Statement::Assign {
            lvalue: Lvalue::local(0),
            rvalue: Rvalue::Use {
                operand: Operand::Const {
                    value: ConstValue::None,
                    type_id: layout.step_return_type,
                },
            },
            span: orig_func.span.clone(),
        });
    }
    blocks.push(BasicBlock {
        id: done_bb_id,
        statements: done_stmts,
        terminator: Terminator::Return,
    });
    blocks.extend(rewriter.extra_blocks);

    MirFunction {
        id: step_func_id,
        name: format!("__coro_step_{}", orig_func.name),
        kind: FuncKind::Normal,
        params: vec![1],
        return_type: layout.step_return_type,
        locals: rewriter.locals,
        blocks,
        span: orig_func.span.clone(),
    }
}

/// Builds `__coro_is_done_<name>(self: borrow State) -> bool`.
pub(super) fn build_coro_is_done_fn(
    func_id: FuncId,
    orig_name: &str,
    layout: &CoroutineFrameLayout,
    span: MirSpan,
) -> MirFunction {
    MirFunction {
        id: func_id,
        name: format!("__coro_is_done_{orig_name}"),
        kind: FuncKind::Normal,
        params: vec![1],
        return_type: layout.bool_type_id,
        locals: vec![
            LocalDecl::temp(0, layout.bool_type_id),
            LocalDecl::named(1, "self", layout.state_borrow_imm_tid, false),
        ],
        blocks: vec![BasicBlock {
            id: 0,
            statements: vec![Statement::Assign {
                lvalue: Lvalue::local(0),
                rvalue: Rvalue::BinaryOp {
                    op: BinOp::Eq,
                    lhs: Operand::Copy {
                        lvalue: frame_field_lvalue(0, &[]),
                    },
                    rhs: Operand::Const {
                        value: ConstValue::Int { value: -1 },
                        type_id: layout.int_type_id,
                    },
                },
                span: span.clone(),
            }],
            terminator: Terminator::Return,
        }],
        span,
    }
}

/// Builds `__coro_reset_<name>(self: borrow var State) -> void`.
pub(super) fn build_coro_reset_fn(
    func_id: FuncId,
    orig_name: &str,
    layout: &CoroutineFrameLayout,
    span: MirSpan,
) -> MirFunction {
    let mut stmts = Vec::new();
    for &(field_idx, opt_tid) in &layout.optional_slots {
        let slot_lv = frame_field_lvalue(field_idx, &[]);
        stmts.push(Statement::Drop {
            lvalue: slot_lv.clone(),
            flag: None,
            span: span.clone(),
        });
        stmts.push(Statement::Assign {
            lvalue: slot_lv,
            rvalue: Rvalue::Use {
                operand: Operand::Const {
                    value: ConstValue::None,
                    type_id: opt_tid,
                },
            },
            span: span.clone(),
        });
    }
    for &(field_idx, _) in &layout.drop_flag_slots {
        stmts.push(Statement::Assign {
            lvalue: frame_field_lvalue(field_idx, &[]),
            rvalue: Rvalue::Use {
                operand: Operand::Const {
                    value: ConstValue::Bool { value: false },
                    type_id: layout.bool_type_id,
                },
            },
            span: span.clone(),
        });
    }
    stmts.push(Statement::Assign {
        lvalue: frame_field_lvalue(0, &[]),
        rvalue: Rvalue::Use {
            operand: Operand::Const {
                value: ConstValue::Int { value: 0 },
                type_id: layout.int_type_id,
            },
        },
        span: span.clone(),
    });
    MirFunction {
        id: func_id,
        name: format!("__coro_reset_{orig_name}"),
        kind: FuncKind::Normal,
        params: vec![1],
        return_type: layout.void_type_id,
        locals: vec![
            LocalDecl::temp(0, layout.void_type_id),
            LocalDecl::named(1, "self", layout.state_borrow_mut_tid, false),
        ],
        blocks: vec![BasicBlock {
            id: 0,
            statements: stmts,
            terminator: Terminator::Return,
        }],
        span,
    }
}

/// Returns a zero constant operand for a `DirectScalar` (`int`/`float`/`bool`).
pub(super) const fn scalar_zero_const(mir_type: &MirType, type_id: TypeId) -> Operand {
    let value = match mir_type {
        MirType::Float => ConstValue::Float { value: 0.0 },
        MirType::Bool => ConstValue::Bool { value: false },
        _ => ConstValue::Int { value: 0 },
    };
    Operand::Const { value, type_id }
}
