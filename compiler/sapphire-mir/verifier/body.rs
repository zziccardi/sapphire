//! Function-body verification: lvalues, operands, rvalues, statements, and terminators.

use std::collections::HashSet;

use super::MirVerifier;
use crate::ir::{
    AggregateKind, Callee, FuncKind, Lvalue, MirFunction, Operand, Projection, Rvalue, Statement,
    Terminator,
};
use crate::types::{is_known_intrinsic, BlockId, ConstValue, LocalId, MirType, TypeDefKind};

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

    pub(super) fn verify_operand(&mut self, operand: &Operand, func: &MirFunction, context: &str) {
        match operand {
            Operand::Copy { lvalue }
            | Operand::Move { lvalue }
            | Operand::Borrow { lvalue }
            | Operand::BorrowVar { lvalue } => {
                self.verify_lvalue(lvalue, func, context);
            }
            Operand::Const { value, type_id } => {
                self.check_type_id(*type_id, context);
                match value {
                    ConstValue::EnumVariant { def_id, .. } => {
                        self.check_typedef_id(*def_id, context);
                    }
                    ConstValue::FuncItem { func_id } => {
                        self.check_func_id(*func_id, context);
                    }
                    _ => {}
                }
            }
        }
    }

    pub(super) fn verify_rvalue(&mut self, rvalue: &Rvalue, func: &MirFunction, context: &str) {
        match rvalue {
            Rvalue::Use { operand } | Rvalue::UnaryOp { operand, .. } => {
                self.verify_operand(operand, func, context);
            }
            Rvalue::BinaryOp { lhs, rhs, .. } => {
                self.verify_operand(lhs, func, context);
                self.verify_operand(rhs, func, context);
            }
            Rvalue::Cast {
                operand,
                target_type,
            } => {
                self.verify_operand(operand, func, context);
                self.check_type_id(*target_type, context);
            }
            Rvalue::Aggregate {
                aggregate_kind,
                fields,
            } => {
                for field in fields {
                    self.verify_operand(field, func, context);
                }
                self.verify_aggregate_rvalue(aggregate_kind, fields, context);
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
            }
            Rvalue::CloneProto {
                proto,
                arena,
                overrides,
            } => self.verify_clone_proto(proto, arena.as_ref(), overrides, func, context),
            Rvalue::ExplicitCopy { lvalue } => {
                self.verify_lvalue(lvalue, func, context);
            }
            Rvalue::MakeClosure { func_id, env } => {
                self.check_func_id(*func_id, context);
                self.verify_operand(env, func, context);
            }
            Rvalue::MakeTraitUnion {
                value,
                trait_def,
                concrete_def,
            } => {
                if self.options.post_trait_lowering {
                    self.record_error(format!(
                        "{context}: MakeTraitUnion remains after trait_lowering"
                    ));
                }
                self.verify_operand(value, func, context);
                self.check_typedef_id(*trait_def, context);
                self.check_typedef_id(*concrete_def, context);
            }
            Rvalue::MakeDynamicTrait {
                value,
                trait_def,
                concrete_def,
            } => {
                self.verify_operand(value, func, context);
                self.check_typedef_id(*trait_def, context);
                self.check_typedef_id(*concrete_def, context);
            }
        }
    }

    fn verify_clone_proto(
        &mut self,
        proto: &Operand,
        arena: Option<&Lvalue>,
        overrides: &[crate::ir::CloneOverride],
        func: &MirFunction,
        context: &str,
    ) {
        self.verify_operand(proto, func, context);
        if let Some(arena_lvalue) = arena {
            if let Some(arena_type) = self.verify_lvalue(arena_lvalue, func, context) {
                if !matches!(arena_type, MirType::Arena) {
                    self.record_error(format!(
                        "{context}: CloneProto arena must be Arena, got {arena_type:?}"
                    ));
                }
            }
        }
        for field_override in overrides {
            self.verify_operand(&field_override.value, func, context);
        }
    }

    fn verify_aggregate_rvalue(
        &mut self,
        aggregate_kind: &AggregateKind,
        fields: &[Operand],
        context: &str,
    ) {
        match aggregate_kind {
            AggregateKind::Struct { def_id } => {
                self.check_typedef_id(*def_id, context);
            }
            AggregateKind::Array { elem_type } => {
                self.check_type_id(*elem_type, context);
            }
            AggregateKind::FixedArray { elem_type, length } => {
                self.check_type_id(*elem_type, context);
                if i64::try_from(fields.len()).ok() != Some(*length) {
                    self.record_error(format!(
                        "{context}: FixedArrayAggregate expects {length} elements, got {}",
                        fields.len()
                    ));
                }
            }
            AggregateKind::Map {
                key_type,
                value_type,
            } => {
                self.check_type_id(*key_type, context);
                self.check_type_id(*value_type, context);
                if !fields.len().is_multiple_of(2) {
                    self.record_error(format!(
                        "{context}: MapAggregate requires even key/value operands"
                    ));
                }
            }
            AggregateKind::Optional { inner_type } => {
                self.check_type_id(*inner_type, context);
                if fields.len() != 1 {
                    self.record_error(format!(
                        "{context}: OptionalAggregate requires exactly 1 operand"
                    ));
                }
            }
            AggregateKind::MultiReturn => {
                if fields.len() < 2 {
                    self.record_error(format!(
                        "{context}: MultiReturnAggregate requires >= 2 operands"
                    ));
                }
            }
        }
    }

    pub(super) fn verify_statement(
        &mut self,
        statement: &Statement,
        func: &MirFunction,
        context: &str,
    ) {
        match statement {
            Statement::Assign { lvalue, rvalue, .. } => {
                self.verify_lvalue(lvalue, func, context);
                self.verify_rvalue(rvalue, func, context);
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

    fn verify_callee(&mut self, callee: &Callee, func: &MirFunction, context: &str) {
        match callee {
            Callee::Direct { func_id } => self.check_func_id(*func_id, context),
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
                let Some(type_def) = self.check_typedef_id(*trait_def, context) else {
                    return;
                };
                if let TypeDefKind::Trait { methods, .. } = &type_def.kind {
                    if (*method_index as usize) >= methods.len() {
                        self.record_error(format!(
                            "{context}: trait method index {method_index} out of bounds for {}",
                            type_def.name
                        ));
                    }
                }
            }
            Callee::Intrinsic { name } => {
                if !is_known_intrinsic(name) {
                    self.record_error(format!("{context}: unknown intrinsic '{name}'"));
                } else if self.options.post_coroutine_transform && name.starts_with("Coroutine.") {
                    self.record_error(format!(
                        "{context}: Coroutine intrinsic '{name}' remains after coroutine_transform"
                    ));
                }
            }
            Callee::ExternC { .. } => {}
        }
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
                self.verify_operand(value, func, context);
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
                if self.check_block_id(*otherwise, num_blocks, context) {
                    successors.push(*otherwise);
                }
                successors
            }
            Terminator::Call {
                callee,
                args,
                dest,
                next_block,
                ..
            } => {
                self.verify_callee(callee, func, context);
                for arg in args {
                    self.verify_operand(arg, func, context);
                }
                self.verify_lvalue(dest, func, context);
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
                if !matches!(func.kind, FuncKind::Coroutine { .. }) {
                    self.record_error(format!(
                        "{context}: Yield only allowed in Coroutine functions"
                    ));
                }
                self.verify_operand(value, func, context);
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
