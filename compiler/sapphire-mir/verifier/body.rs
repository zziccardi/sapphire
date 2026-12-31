//! Function-body verification: lvalues, operands, rvalues, statements, and terminators.

use std::collections::HashSet;

use super::MirVerifier;
use crate::ir::{
    Callee, FuncKind, Lvalue, MirFunction, Operand, Projection, Rvalue, Statement, Terminator,
};
use crate::types::{is_known_intrinsic, BlockId, LocalId, MirType, TypeDefKind};

impl MirVerifier<'_> {
    pub(super) fn verify_lvalue(
        &mut self,
        lvalue: &Lvalue,
        func: &MirFunction,
        context: &str,
    ) -> Option<MirType> {
        let mut current_type = self.resolve_lvalue_base(lvalue, func, context)?;
        for projection in &lvalue.projections {
            current_type = self.verify_projection(current_type, projection, func, context)?;
        }
        Some(current_type)
    }

    fn resolve_lvalue_base(
        &mut self,
        lvalue: &Lvalue,
        func: &MirFunction,
        context: &str,
    ) -> Option<MirType> {
        if let Some(global_id) = lvalue.global_id {
            let Some(global) = self.globals.get(&global_id).copied() else {
                self.record_error(format!("{context}: invalid GlobalId @{global_id}"));
                return None;
            };
            return self.check_type_id(global.type_id, context).cloned();
        }
        let Some(local_decl) = func.locals.get(lvalue.local as usize) else {
            self.record_error(format!("{context}: invalid LocalId _{}", lvalue.local));
            return None;
        };
        self.check_type_id(local_decl.type_id, context).cloned()
    }

    fn verify_projection(
        &mut self,
        current_type: MirType,
        projection: &Projection,
        func: &MirFunction,
        context: &str,
    ) -> Option<MirType> {
        match projection {
            Projection::Deref => match current_type {
                MirType::Borrow { inner, .. }
                | MirType::Ref { inner }
                | MirType::SharedRef { inner } => self.check_type_id(inner, context).cloned(),
                MirType::WeakRef { .. } => {
                    self.record_error(format!(
                        "{context}: Deref cannot be applied directly to WeakRef (use WeakRef.upgrade)"
                    ));
                    None
                }
                other => {
                    self.record_error(format!(
                        "{context}: Deref applied to non-reference {other:?}"
                    ));
                    None
                }
            },
            Projection::Field { index } => {
                self.verify_field_projection(&current_type, *index, context)
            }
            Projection::Index { local } => {
                self.verify_index_projection(&current_type, *local, func, context)
            }
            Projection::UnwrapOptional => match current_type {
                MirType::Optional { inner } => self.check_type_id(inner, context).cloned(),
                other => {
                    self.record_error(format!(
                        "{context}: UnwrapOptional requires Optional, got {other:?}"
                    ));
                    None
                }
            },
            Projection::TraitVariant { index } => {
                self.verify_trait_variant_projection(&current_type, *index, context)
            }
        }
    }

    fn verify_field_projection(
        &mut self,
        current_type: &MirType,
        index: u32,
        context: &str,
    ) -> Option<MirType> {
        match current_type {
            MirType::Struct { def_id } | MirType::Proto { def_id } => {
                let type_def = *self.type_defs.get(def_id)?;
                let (TypeDefKind::Struct { fields, .. } | TypeDefKind::Proto { fields, .. }) =
                    &type_def.kind
                else {
                    return None;
                };
                let Some(field) = fields.get(index as usize) else {
                    self.record_error(format!(
                        "{context}: field index {index} out of range for {}",
                        type_def.name
                    ));
                    return None;
                };
                self.check_type_id(field.type_id, context).cloned()
            }
            MirType::MultiReturn { types } => {
                let Some(&slot_type_id) = types.get(index as usize) else {
                    self.record_error(format!("{context}: MultiReturn slot {index} out of range"));
                    return None;
                };
                self.check_type_id(slot_type_id, context).cloned()
            }
            other => {
                self.record_error(format!(
                    "{context}: Field projection on non-aggregate {other:?}"
                ));
                None
            }
        }
    }

    fn verify_index_projection(
        &mut self,
        current_type: &MirType,
        local: LocalId,
        func: &MirFunction,
        context: &str,
    ) -> Option<MirType> {
        let Some(index_local) = func.locals.get(local as usize) else {
            self.record_error(format!("{context}: invalid index LocalId _{local}"));
            return None;
        };
        if !matches!(
            self.check_type_id(index_local.type_id, context),
            Some(MirType::Int)
        ) {
            self.record_error(format!(
                "{context}: Index projection local _{local} must be Int"
            ));
        }
        match current_type {
            MirType::Array { elem } | MirType::FixedArray { elem, .. } => {
                self.check_type_id(*elem, context).cloned()
            }
            other => {
                self.record_error(format!(
                    "{context}: Index projection on non-array {other:?}"
                ));
                None
            }
        }
    }

    fn verify_trait_variant_projection(
        &mut self,
        current_type: &MirType,
        index: u32,
        context: &str,
    ) -> Option<MirType> {
        if self.options.post_trait_lowering {
            self.record_error(format!(
                "{context}: TraitVariant projection remains after trait_lowering"
            ));
        }
        let MirType::TraitUnion { def_id } = current_type else {
            self.record_error(format!(
                "{context}: TraitVariant requires TraitUnion, got {current_type:?}"
            ));
            return None;
        };
        let type_def = *self.type_defs.get(def_id)?;
        let TypeDefKind::Trait { implementors, .. } = &type_def.kind else {
            return None;
        };
        let Some(&impl_id) = implementors.get(index as usize) else {
            self.record_error(format!(
                "{context}: TraitVariant index {index} out of bounds for {}",
                type_def.name
            ));
            return None;
        };
        let variant_type = match self.type_defs.get(&impl_id) {
            Some(impl_def) if matches!(impl_def.kind, TypeDefKind::Proto { .. }) => {
                MirType::Proto { def_id: impl_id }
            }
            _ => MirType::Struct { def_id: impl_id },
        };
        Some(variant_type)
    }

    pub(super) fn verify_operand(
        &mut self,
        operand: &Operand,
        func: &MirFunction,
        context: &str,
    ) -> Option<super::checks::ResolvedType> {
        use super::checks::ResolvedType;
        match operand {
            Operand::Copy { lvalue } | Operand::Move { lvalue } => self
                .verify_lvalue(lvalue, func, context)
                .map(ResolvedType::Concrete),
            Operand::Borrow { lvalue } => {
                self.verify_lvalue(lvalue, func, context)
                    .map(|inner| ResolvedType::Borrowed {
                        inner,
                        mutable: false,
                    })
            }
            Operand::BorrowVar { lvalue } => {
                self.verify_lvalue(lvalue, func, context)
                    .map(|inner| ResolvedType::Borrowed {
                        inner,
                        mutable: true,
                    })
            }
            Operand::Const { value, type_id } => {
                let typ = self.check_type_id(*type_id, context).cloned();
                self.verify_const_matches_type(value, typ.as_ref(), context);
                typ.map(ResolvedType::Concrete)
            }
        }
    }

    pub(super) fn verify_rvalue(
        &mut self,
        rvalue: &Rvalue,
        func: &MirFunction,
        dest_t: Option<&MirType>,
        context: &str,
    ) -> Option<super::checks::ResolvedType> {
        use super::checks::ResolvedType;
        match rvalue {
            Rvalue::Use { operand } => self.verify_operand(operand, func, context),
            Rvalue::UnaryOp { op, operand } => {
                let ot = self.verify_operand(operand, func, context);
                self.verify_unary_op_types(*op, ot.as_ref(), context)
            }
            Rvalue::BinaryOp { op, lhs, rhs } => {
                let lt = self.verify_operand(lhs, func, context);
                let rt = self.verify_operand(rhs, func, context);
                self.verify_binary_op_types(*op, lt.as_ref(), rt.as_ref(), context)
            }
            Rvalue::Cast {
                operand,
                target_type,
            } => {
                let st = self.verify_operand(operand, func, context);
                self.verify_cast_types(st.as_ref(), *target_type, context)
            }
            Rvalue::Aggregate {
                aggregate_kind,
                fields,
            } => {
                let ftypes: Vec<_> = fields
                    .iter()
                    .map(|field| self.verify_operand(field, func, context))
                    .collect();
                self.verify_aggregate_types(aggregate_kind, &ftypes, dest_t, context)
            }
            Rvalue::Tag { lvalue } => {
                if let Some(target_type) = self.verify_lvalue(lvalue, func, context) {
                    if !matches!(
                        target_type,
                        MirType::Optional { .. } | MirType::TraitUnion { .. }
                    ) {
                        self.record_error(format!(
                            "{context}: Tag requires Optional or TraitUnion, got {target_type:?}"
                        ));
                    }
                }
                Some(ResolvedType::Concrete(MirType::Int))
            }
            Rvalue::CloneProto {
                proto,
                arena,
                overrides,
            } => self.verify_clone_proto(proto, arena.as_ref(), overrides, func, context),
            Rvalue::ExplicitCopy { lvalue } => self.verify_explicit_copy(lvalue, func, context),
            Rvalue::MakeClosure { func_id, env } => {
                let et = self.verify_operand(env, func, context);
                self.verify_make_closure_types(*func_id, et.as_ref(), dest_t, context);
                None
            }
            Rvalue::MakeTraitUnion {
                value,
                trait_def,
                concrete_def,
            } => Some(self.verify_make_trait_rvalue(
                value,
                *trait_def,
                *concrete_def,
                false,
                func,
                context,
            )),
            Rvalue::MakeDynamicTrait {
                value,
                trait_def,
                concrete_def,
            } => Some(self.verify_make_trait_rvalue(
                value,
                *trait_def,
                *concrete_def,
                true,
                func,
                context,
            )),
        }
    }

    fn verify_explicit_copy(
        &mut self,
        lvalue: &Lvalue,
        func: &MirFunction,
        context: &str,
    ) -> Option<super::checks::ResolvedType> {
        let target = self.verify_lvalue(lvalue, func, context);
        if let Some(MirType::TraitUnion { .. }) = target {
            self.record_error(format!(
                "{context}: ExplicitCopy cannot copy move-only TraitUnion"
            ));
        }
        target.map(super::checks::ResolvedType::Concrete)
    }

    fn verify_make_trait_rvalue(
        &mut self,
        value: &Operand,
        trait_def: crate::types::TypeDefId,
        concrete_def: crate::types::TypeDefId,
        is_dynamic: bool,
        func: &MirFunction,
        context: &str,
    ) -> super::checks::ResolvedType {
        if !is_dynamic && self.options.post_trait_lowering {
            self.record_error(format!(
                "{context}: MakeTraitUnion remains after trait_lowering"
            ));
        }
        let vt = self.verify_operand(value, func, context);
        self.verify_make_trait_types(vt.as_ref(), trait_def, concrete_def, is_dynamic, context)
    }

    fn verify_clone_proto(
        &mut self,
        proto: &Operand,
        arena: Option<&Lvalue>,
        overrides: &[crate::ir::CloneOverride],
        func: &MirFunction,
        context: &str,
    ) -> Option<super::checks::ResolvedType> {
        let pt = self.verify_operand(proto, func, context);
        if let Some(arena_lvalue) = arena {
            if let Some(arena_type) = self.verify_lvalue(arena_lvalue, func, context) {
                if !matches!(arena_type, MirType::Arena) {
                    self.record_error(format!(
                        "{context}: CloneProto arena must be Arena, got {arena_type:?}"
                    ));
                }
            }
        }
        let ov_pairs: Vec<_> = overrides
            .iter()
            .map(|ov| {
                (
                    ov.field_index,
                    self.verify_operand(&ov.value, func, context),
                )
            })
            .collect();
        self.verify_clone_proto_types(pt.as_ref(), &ov_pairs, context)
    }

    pub(super) fn verify_statement(
        &mut self,
        statement: &Statement,
        func: &MirFunction,
        context: &str,
    ) {
        match statement {
            Statement::Assign { lvalue, rvalue, .. } => {
                let lv_t = self.verify_lvalue(lvalue, func, context);
                let rv_t = self.verify_rvalue(rvalue, func, lv_t.as_ref(), context);
                if let (Some(lv_t), Some(rv_t)) = (lv_t.as_ref(), rv_t.as_ref()) {
                    if !self.resolved_matches_mir(rv_t, lv_t) {
                        self.record_error(format!(
                            "{context}: Assign type mismatch (dest {lv_t:?} vs rvalue {rv_t:?})"
                        ));
                    }
                }
            }
            Statement::StartLocal { local } | Statement::EndLocal { local } => {
                if (*local as usize) >= func.locals.len() {
                    self.record_error(format!("{context}: invalid LocalId _{local}"));
                }
            }
            Statement::Drop { lvalue, flag, .. } => {
                self.verify_lvalue(lvalue, func, context);
                if let Some(flag_local) = flag {
                    self.verify_bool_flag(*flag_local, func, context);
                }
            }
            Statement::SetDropFlag { flag, .. } => {
                self.verify_bool_flag(*flag, func, context);
            }
            Statement::ArenaRegister {
                arena,
                value,
                destructor,
            } => {
                if let Some(arena_type) = self.verify_lvalue(arena, func, context) {
                    if !matches!(arena_type, MirType::Arena) {
                        self.record_error(format!(
                            "{context}: ArenaRegister arena must be Arena, got {arena_type:?}"
                        ));
                    }
                }
                self.verify_lvalue(value, func, context);
                if let Some(dtor_id) = destructor {
                    self.check_func_id(*dtor_id, context);
                }
            }
            Statement::NoOp => {}
        }
    }

    fn verify_bool_flag(&mut self, flag: LocalId, func: &MirFunction, context: &str) {
        let Some(local_decl) = func.locals.get(flag as usize) else {
            self.record_error(format!("{context}: invalid drop flag LocalId _{flag}"));
            return;
        };
        if !matches!(
            self.check_type_id(local_decl.type_id, context),
            Some(MirType::Bool)
        ) {
            self.record_error(format!("{context}: drop flag _{flag} must have Bool type"));
        }
    }

    fn check_block_id(&mut self, block_id: BlockId, num_blocks: usize, context: &str) -> bool {
        if (block_id as usize) < num_blocks {
            true
        } else {
            self.record_error(format!("{context}: invalid BlockId bb{block_id}"));
            false
        }
    }

    fn verify_callee(
        &mut self,
        callee: &Callee,
        func: &MirFunction,
        context: &str,
    ) -> Option<super::checks::ResolvedType> {
        match callee {
            Callee::Direct { func_id } => {
                self.check_func_id(*func_id, context);
                None
            }
            Callee::Indirect { operand } => self.verify_operand(operand, func, context),
            Callee::TraitMethod {
                trait_def,
                method_index,
            } => {
                if self.options.post_trait_lowering {
                    self.record_error(format!(
                        "{context}: TraitMethod call remains after trait_lowering"
                    ));
                }
                let type_def = self.check_typedef_id(*trait_def, context)?;
                if let TypeDefKind::Trait { methods, .. } = &type_def.kind {
                    if (*method_index as usize) >= methods.len() {
                        self.record_error(format!(
                            "{context}: trait method index {method_index} out of bounds for {}",
                            type_def.name
                        ));
                    }
                }
                None
            }
            Callee::Intrinsic { name } => {
                if !is_known_intrinsic(name) {
                    self.record_error(format!("{context}: unknown intrinsic '{name}'"));
                } else if self.options.post_coroutine_transform && name.starts_with("Coroutine.") {
                    self.record_error(format!(
                        "{context}: Coroutine intrinsic '{name}' remains after coroutine_transform"
                    ));
                }
                None
            }
            Callee::ExternC { .. } => None,
        }
    }

    fn verify_switch_terminator(
        &mut self,
        value: &Operand,
        targets: &[crate::ir::SwitchTarget],
        otherwise: BlockId,
        func: &MirFunction,
        num_blocks: usize,
        context: &str,
    ) -> Vec<BlockId> {
        if let Some(vt) = self.verify_operand(value, func, context) {
            if !matches!(
                vt,
                super::checks::ResolvedType::Concrete(
                    MirType::Int | MirType::Bool | MirType::Enum { .. }
                )
            ) {
                self.record_error(format!(
                    "{context}: Switch scrutinee must be Int, Bool, or Enum, got {vt:?}"
                ));
            }
        }
        let mut successors = Vec::new();
        let mut seen_values = HashSet::new();
        for switch_target in targets {
            if !seen_values.insert(switch_target.value) {
                self.record_error(format!(
                    "{context}: duplicate switch case value {}",
                    switch_target.value
                ));
            }
            if self.check_block_id(switch_target.target, num_blocks, context) {
                successors.push(switch_target.target);
            }
        }
        if self.check_block_id(otherwise, num_blocks, context) {
            successors.push(otherwise);
        }
        successors
    }

    pub(super) fn verify_terminator(
        &mut self,
        terminator: &Terminator,
        func: &MirFunction,
        num_blocks: usize,
        context: &str,
    ) -> Vec<BlockId> {
        match terminator {
            Terminator::Goto { target } => {
                if self.check_block_id(*target, num_blocks, context) {
                    vec![*target]
                } else {
                    Vec::new()
                }
            }
            Terminator::Switch {
                value,
                targets,
                otherwise,
            } => {
                self.verify_switch_terminator(value, targets, *otherwise, func, num_blocks, context)
            }
            Terminator::Call {
                callee,
                args,
                dest,
                next_block,
                ..
            } => {
                let callee_t = self.verify_callee(callee, func, context);
                let arg_types: Vec<_> = args
                    .iter()
                    .map(|arg| self.verify_operand(arg, func, context))
                    .collect();
                let dest_t = self.verify_lvalue(dest, func, context);
                self.verify_call_types(
                    callee,
                    callee_t.as_ref(),
                    &arg_types,
                    dest_t.as_ref(),
                    context,
                );
                if self.check_block_id(*next_block, num_blocks, context) {
                    vec![*next_block]
                } else {
                    Vec::new()
                }
            }
            Terminator::Yield { value, resume, .. } => {
                if self.options.post_coroutine_transform {
                    self.record_error(format!(
                        "{context}: Yield remains after coroutine_transform"
                    ));
                }
                let vt = self.verify_operand(value, func, context);
                match func.kind {
                    FuncKind::Coroutine { yield_type, .. } => {
                        if let (Some(value_type), Some(expected_yield)) =
                            (vt.as_ref(), self.type_at(yield_type))
                        {
                            if !self.resolved_matches_mir(value_type, expected_yield) {
                                self.record_error(format!(
                                    "{context}: Yield value type {value_type:?} does not match {expected_yield:?}"
                                ));
                            }
                        }
                    }
                    _ => self.record_error(format!(
                        "{context}: Yield only allowed in Coroutine functions"
                    )),
                }
                if self.check_block_id(*resume, num_blocks, context) {
                    vec![*resume]
                } else {
                    Vec::new()
                }
            }
            Terminator::Return | Terminator::Panic { .. } | Terminator::Unreachable => Vec::new(),
        }
    }
}
