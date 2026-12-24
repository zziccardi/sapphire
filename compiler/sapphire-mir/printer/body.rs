//! Function-body MIR printing: lvalues, operands, rvalues, statements, and terminators.

use std::fmt::Write;

use super::{binop_str, quote_string, unop_str, MirPrinter};
use crate::ir::{
    AggregateKind, Callee, CloneOverride, Lvalue, MirFunction, Operand, Projection, Rvalue,
    Statement, Terminator,
};
use crate::types::{ConstValue, FieldDef, MirType, TypeDefKind};

impl<'a> MirPrinter<'a> {
    fn resolve_field_name(
        &self,
        current_type: Option<&MirType>,
        index: u32,
    ) -> (String, Option<MirType>) {
        match current_type {
            Some(MirType::Struct { def_id } | MirType::Proto { def_id }) => {
                let Some(type_def) = self.type_defs.get(def_id) else {
                    return (index.to_string(), None);
                };
                let (TypeDefKind::Struct { fields, .. } | TypeDefKind::Proto { fields, .. }) =
                    &type_def.kind
                else {
                    return (index.to_string(), None);
                };
                if let Some(field) = fields.get(index as usize) {
                    return (field.name.clone(), self.get_type(field.type_id).cloned());
                }
            }
            Some(MirType::MultiReturn { types }) => {
                if let Some(&slot_type_id) = types.get(index as usize) {
                    return (index.to_string(), self.get_type(slot_type_id).cloned());
                }
            }
            _ => {}
        }
        (index.to_string(), None)
    }

    fn resolve_trait_variant(
        &self,
        current_type: Option<&MirType>,
        index: u32,
    ) -> (String, Option<MirType>) {
        let Some(MirType::TraitUnion { def_id }) = current_type else {
            return (format!("variant#{index}"), None);
        };
        let Some(type_def) = self.type_defs.get(def_id) else {
            return (format!("variant#{index}"), None);
        };
        let TypeDefKind::Trait { implementors, .. } = &type_def.kind else {
            return (format!("variant#{index}"), None);
        };
        let Some(&impl_id) = implementors.get(index as usize) else {
            return (format!("variant#{index}"), None);
        };
        let variant_name = self.type_def_name(impl_id);
        let next_type = match self.type_defs.get(&impl_id) {
            Some(impl_def) if matches!(impl_def.kind, TypeDefKind::Proto { .. }) => {
                Some(MirType::Proto { def_id: impl_id })
            }
            _ => Some(MirType::Struct { def_id: impl_id }),
        };
        (variant_name, next_type)
    }

    fn format_lvalue(&self, lvalue: &Lvalue, func: &MirFunction) -> String {
        // Globals render as `@name` whereas locals render as `_id`; tracking
        // `current_type` through projections lets us recover symbolic field and
        // trait-variant names without mutating the IR.
        let (mut text, mut current_type) = if let Some(global_id) = lvalue.global_id {
            if let Some(global) = self.globals.get(&global_id) {
                (
                    format!("@{}", global.name),
                    self.get_type(global.type_id).cloned(),
                )
            } else {
                (format!("@<global#{global_id}>"), None)
            }
        } else {
            (
                format!("_{}", lvalue.local),
                func.locals
                    .get(lvalue.local as usize)
                    .and_then(|local| self.get_type(local.type_id).cloned()),
            )
        };

        for projection in &lvalue.projections {
            match projection {
                Projection::Deref => {
                    text = format!("*{text}");
                    current_type = match current_type {
                        Some(
                            MirType::Borrow { inner, .. }
                            | MirType::Ref { inner }
                            | MirType::SharedRef { inner }
                            | MirType::WeakRef { inner },
                        ) => self.get_type(inner).cloned(),
                        _ => None,
                    };
                }
                Projection::Field { index } => {
                    let (field_name, next_type) =
                        self.resolve_field_name(current_type.as_ref(), *index);
                    text = format!("{text}.{field_name}");
                    current_type = next_type;
                }
                Projection::Index { local } => {
                    text = format!("{text}[_{local}]");
                    current_type = match current_type {
                        Some(MirType::Array { elem } | MirType::FixedArray { elem, .. }) => {
                            self.get_type(elem).cloned()
                        }
                        _ => None,
                    };
                }
                Projection::UnwrapOptional => {
                    text = format!("({text} as value)");
                    current_type = match current_type {
                        Some(MirType::Optional { inner }) => self.get_type(inner).cloned(),
                        _ => None,
                    };
                }
                Projection::TraitVariant { index } => {
                    let (variant_name, next_type) =
                        self.resolve_trait_variant(current_type.as_ref(), *index);
                    text = format!("({text} as {variant_name})");
                    current_type = next_type;
                }
            }
        }
        text
    }

    fn format_operand(&self, operand: &Operand, func: &MirFunction) -> String {
        match operand {
            Operand::Copy { lvalue } => format!("copy {}", self.format_lvalue(lvalue, func)),
            Operand::Move { lvalue } => format!("move {}", self.format_lvalue(lvalue, func)),
            Operand::Const { value, .. } => self.format_const(value),
            Operand::Borrow { lvalue } => format!("borrow {}", self.format_lvalue(lvalue, func)),
            Operand::BorrowVar { lvalue } => {
                format!("borrow var {}", self.format_lvalue(lvalue, func))
            }
        }
    }

    fn format_operand_list(&self, operands: &[Operand], func: &MirFunction) -> String {
        operands
            .iter()
            .map(|operand| self.format_operand(operand, func))
            .collect::<Vec<_>>()
            .join(", ")
    }

    fn proto_fields_for_operand(
        &self,
        operand: &Operand,
        func: &MirFunction,
    ) -> Option<&'a [FieldDef]> {
        let lvalue = match operand {
            Operand::Copy { lvalue }
            | Operand::Move { lvalue }
            | Operand::Borrow { lvalue }
            | Operand::BorrowVar { lvalue } => lvalue,
            Operand::Const { .. } => return None,
        };
        let base_tid = if let Some(global_id) = lvalue.global_id {
            self.globals.get(&global_id)?.type_id
        } else {
            func.locals.get(lvalue.local as usize)?.type_id
        };
        let mut mir_type = self.get_type(base_tid)?;
        if let MirType::Borrow { inner, .. } = mir_type {
            mir_type = self.get_type(*inner)?;
        }
        let MirType::Proto { def_id } = mir_type else {
            return None;
        };
        let TypeDefKind::Proto { fields, .. } = &self.type_defs.get(def_id)?.kind else {
            return None;
        };
        Some(fields.as_slice())
    }

    fn format_aggregate(
        &self,
        kind: &AggregateKind,
        fields: &[Operand],
        func: &MirFunction,
    ) -> String {
        match kind {
            AggregateKind::Struct { def_id } => {
                let name = self.type_def_name(*def_id);
                let field_defs =
                    self.type_defs
                        .get(def_id)
                        .and_then(|type_def| match &type_def.kind {
                            TypeDefKind::Struct { fields, .. } => Some(fields.as_slice()),
                            _ => None,
                        });
                let parts: Vec<String> = fields
                    .iter()
                    .enumerate()
                    .map(|(i, field_operand)| {
                        let field_name = field_defs
                            .and_then(|defs| defs.get(i))
                            .map_or_else(|| i.to_string(), |field_def| field_def.name.clone());
                        format!(
                            "{field_name} = {}",
                            self.format_operand(field_operand, func)
                        )
                    })
                    .collect();
                let inner = if parts.is_empty() {
                    String::new()
                } else {
                    format!(" {} ", parts.join(", "))
                };
                format!("{name} {{{inner}}}")
            }
            AggregateKind::MultiReturn => {
                format!("return_pack({})", self.format_operand_list(fields, func))
            }
            AggregateKind::Array { .. } => {
                format!("[{}]", self.format_operand_list(fields, func))
            }
            AggregateKind::FixedArray { length, .. } => {
                format!("[{}; {length}]", self.format_operand_list(fields, func))
            }
            AggregateKind::Map { .. } => {
                let mut pairs = Vec::new();
                for chunk in fields.chunks(2) {
                    let key_str = self.format_operand(&chunk[0], func);
                    let value_str = chunk.get(1).map_or_else(
                        || "none".to_string(),
                        |operand| self.format_operand(operand, func),
                    );
                    pairs.push(format!("{key_str}: {value_str}"));
                }
                let inner = if pairs.is_empty() {
                    String::new()
                } else {
                    format!(" {} ", pairs.join(", "))
                };
                format!("{{{inner}}}")
            }
            AggregateKind::Optional { .. } => {
                let inner = fields.first().map_or_else(
                    || "none".to_string(),
                    |operand| self.format_operand(operand, func),
                );
                format!("optional({inner})")
            }
        }
    }

    fn format_clone_proto(
        &self,
        proto: &Operand,
        arena: Option<&Lvalue>,
        overrides: &[CloneOverride],
        func: &MirFunction,
    ) -> String {
        let mut base = format!("clone {}", self.format_operand(proto, func));
        if let Some(arena_lvalue) = arena {
            let _ = write!(base, " in {}", self.format_lvalue(arena_lvalue, func));
        }
        let proto_fields = self.proto_fields_for_operand(proto, func);
        let parts: Vec<String> = overrides
            .iter()
            .map(|field_override| {
                let field_name = proto_fields
                    .and_then(|defs| defs.get(field_override.field_index as usize))
                    .map_or_else(
                        || field_override.field_index.to_string(),
                        |field_def| field_def.name.clone(),
                    );
                format!(
                    "{field_name} = {}",
                    self.format_operand(&field_override.value, func)
                )
            })
            .collect();
        let inner = if parts.is_empty() {
            String::new()
        } else {
            format!(" {} ", parts.join(", "))
        };
        format!("{base} {{{inner}}}")
    }

    fn format_rvalue(&self, rvalue: &Rvalue, func: &MirFunction) -> String {
        match rvalue {
            Rvalue::Use { operand } => self.format_operand(operand, func),
            Rvalue::BinaryOp { op, lhs, rhs } => format!(
                "{} {} {}",
                self.format_operand(lhs, func),
                binop_str(*op),
                self.format_operand(rhs, func)
            ),
            Rvalue::UnaryOp { op, operand } => {
                format!("{}{}", unop_str(*op), self.format_operand(operand, func))
            }
            Rvalue::Cast {
                operand,
                target_type,
            } => format!(
                "{} as {}",
                self.format_operand(operand, func),
                self.format_type(*target_type)
            ),
            Rvalue::Aggregate {
                aggregate_kind,
                fields,
            } => self.format_aggregate(aggregate_kind, fields, func),
            Rvalue::Tag { lvalue } => format!("tag({})", self.format_lvalue(lvalue, func)),
            Rvalue::CloneProto {
                proto,
                arena,
                overrides,
            } => self.format_clone_proto(proto, arena.as_ref(), overrides, func),
            Rvalue::ExplicitCopy { lvalue } => {
                format!("explicit_copy {}", self.format_lvalue(lvalue, func))
            }
            Rvalue::MakeClosure { func_id, env } => format!(
                "closure {}({})",
                self.func_name(*func_id),
                self.format_operand(env, func)
            ),
            Rvalue::MakeTraitUnion {
                value, trait_def, ..
            } => format!(
                "trait_union({} as {})",
                self.format_operand(value, func),
                self.type_def_name(*trait_def)
            ),
            Rvalue::MakeDynamicTrait {
                value, trait_def, ..
            } => format!(
                "dynamic_trait({} as Dynamic<{}>)",
                self.format_operand(value, func),
                self.type_def_name(*trait_def)
            ),
        }
    }

    pub(super) fn format_statement(&self, statement: &Statement, func: &MirFunction) -> String {
        match statement {
            Statement::Assign { lvalue, rvalue, .. } => format!(
                "{} = {};",
                self.format_lvalue(lvalue, func),
                self.format_rvalue(rvalue, func)
            ),
            Statement::StartLocal { local } => format!("start _{local};"),
            Statement::EndLocal { local } => format!("end _{local};"),
            Statement::Drop { lvalue, flag, .. } => {
                let target = self.format_lvalue(lvalue, func);
                match flag {
                    Some(flag_local) => format!("drop {target} if _{flag_local};"),
                    None => format!("drop {target};"),
                }
            }
            Statement::SetDropFlag { flag, active } => {
                let flag_value = if *active { "true" } else { "false" };
                format!("drop_flag _{flag} = {flag_value};")
            }
            Statement::ArenaRegister {
                arena,
                value,
                destructor,
            } => {
                let arena_str = self.format_lvalue(arena, func);
                let value_str = self.format_lvalue(value, func);
                match destructor {
                    Some(dtor_id) => format!(
                        "arena_register {arena_str}, {value_str}, dtor {};",
                        self.func_name(*dtor_id)
                    ),
                    None => format!("arena_register {arena_str}, {value_str};"),
                }
            }
            Statement::NoOp => "noop;".to_string(),
        }
    }

    fn format_callee(&self, callee: &Callee, func: &MirFunction) -> String {
        match callee {
            Callee::Direct { func_id } => self.func_name(*func_id),
            Callee::Indirect { operand } => match operand {
                Operand::Copy { lvalue } | Operand::Move { lvalue } => {
                    format!("(*{})", self.format_lvalue(lvalue, func))
                }
                other => format!("({})", self.format_operand(other, func)),
            },
            Callee::TraitMethod {
                trait_def,
                method_index,
            } => {
                let trait_name = self.type_def_name(*trait_def);
                let method_name = self
                    .type_defs
                    .get(trait_def)
                    .and_then(|type_def| match &type_def.kind {
                        TypeDefKind::Trait { methods, .. } => methods.get(*method_index as usize),
                        _ => None,
                    })
                    .map_or_else(
                        || format!("method#{method_index}"),
                        |method| method.name.clone(),
                    );
                format!("{trait_name}.{method_name}")
            }
            Callee::Intrinsic { name } => format!("@intrinsic({name})"),
            Callee::ExternC { symbol } => format!("@extern({})", quote_string(symbol)),
        }
    }

    fn is_bool_operand(&self, operand: &Operand, func: &MirFunction) -> bool {
        match operand {
            Operand::Const { value, .. } => matches!(value, ConstValue::Bool { .. }),
            Operand::Copy { lvalue } | Operand::Move { lvalue }
                if lvalue.projections.is_empty() =>
            {
                let tid = if let Some(global_id) = lvalue.global_id {
                    self.globals.get(&global_id).map(|g| g.type_id)
                } else {
                    func.locals.get(lvalue.local as usize).map(|l| l.type_id)
                };
                tid.and_then(|t| self.get_type(t))
                    .is_some_and(|mir_type| matches!(mir_type, MirType::Bool))
            }
            _ => false,
        }
    }

    pub(super) fn format_terminator(&self, terminator: &Terminator, func: &MirFunction) -> String {
        match terminator {
            Terminator::Goto { target } => format!("goto bb{target};"),
            Terminator::Switch {
                value,
                targets,
                otherwise,
            } => {
                // Render boolean switches as `true`/`false` instead of `1`/`0`
                // so textual MIR stays readable and matches `sapphire/mir/printer.py`.
                let is_bool = self.is_bool_operand(value, func);
                let mut arms: Vec<String> = targets
                    .iter()
                    .map(|switch_target| {
                        let pattern = if is_bool {
                            if switch_target.value != 0 {
                                "true"
                            } else {
                                "false"
                            }
                            .to_string()
                        } else {
                            switch_target.value.to_string()
                        };
                        format!("{pattern} -> bb{}", switch_target.target)
                    })
                    .collect();
                arms.push(format!("... -> bb{otherwise}"));
                format!(
                    "switch {} {{ {} }};",
                    self.format_operand(value, func),
                    arms.join(", ")
                )
            }
            Terminator::Call {
                callee,
                args,
                dest,
                next_block,
                ..
            } => {
                let arg_list = self.format_operand_list(args, func);
                format!(
                    "{} = call {}({arg_list}) -> bb{next_block};",
                    self.format_lvalue(dest, func),
                    self.format_callee(callee, func)
                )
            }
            Terminator::Yield { value, resume, .. } => {
                format!("yield {} -> bb{resume};", self.format_operand(value, func))
            }
            Terminator::Return => "return;".to_string(),
            Terminator::Panic { message, .. } => format!("panic {};", quote_string(message)),
            Terminator::Unreachable => "unreachable;".to_string(),
        }
    }
}
