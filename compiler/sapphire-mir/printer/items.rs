//! Top-level MIR item printing: type definitions, globals, and functions.

use std::collections::HashSet;
use std::fmt::Write;

use super::MirPrinter;
use crate::ir::{FuncKind, LocalDecl, MirFunction, MirGlobal};
use crate::types::{
    EnumVariantDef, FieldDef, FuncId, LocalId, MirTypeDef, ReceiverKind, TraitMethodSig, TypeDefId,
    TypeDefKind,
};

impl MirPrinter<'_> {
    pub(super) fn write_type_def(&self, type_def: &MirTypeDef, out: &mut String) {
        match &type_def.kind {
            TypeDefKind::Struct {
                fields,
                destructor,
                copy_hook,
                has_diamond_destructor,
                ..
            } => self.write_struct_def(
                &type_def.name,
                fields,
                *destructor,
                *copy_hook,
                *has_diamond_destructor,
                out,
            ),
            TypeDefKind::Proto {
                fields,
                parent,
                destructor,
                ..
            } => self.write_proto_def(&type_def.name, fields, *parent, *destructor, out),
            TypeDefKind::Enum {
                is_string_backed,
                variants,
            } => self.write_enum_def(&type_def.name, *is_string_backed, variants, out),
            TypeDefKind::Trait {
                is_arena_safe,
                methods,
                implementors,
            } => self.write_trait_def(&type_def.name, *is_arena_safe, methods, implementors, out),
        }
    }

    fn format_field_list(&self, fields: &[FieldDef]) -> String {
        if fields.is_empty() {
            return String::new();
        }
        let joined = fields
            .iter()
            .map(|field| format!("{}: {}", field.name, self.format_type(field.type_id)))
            .collect::<Vec<_>>()
            .join(", ");
        format!(" {joined} ")
    }

    fn write_struct_def(
        &self,
        name: &str,
        fields: &[FieldDef],
        destructor: Option<FuncId>,
        copy_hook: Option<FuncId>,
        has_diamond_destructor: bool,
        out: &mut String,
    ) {
        let mut attrs = Vec::new();
        if let Some(dtor_id) = destructor {
            attrs.push(format!("dtor: {}", self.func_name(dtor_id)));
        }
        if let Some(copy_id) = copy_hook {
            attrs.push(format!("copy: {}", self.func_name(copy_id)));
        }
        if has_diamond_destructor {
            attrs.push("diamond_dtor".to_string());
        }
        let attr_str = if attrs.is_empty() {
            String::new()
        } else {
            format!(" [{}]", attrs.join(", "))
        };
        let body = self.format_field_list(fields);
        let _ = write!(out, "struct {name}{attr_str} {{{body}}};");
    }

    fn write_proto_def(
        &self,
        name: &str,
        fields: &[FieldDef],
        parent: Option<TypeDefId>,
        destructor: Option<FuncId>,
        out: &mut String,
    ) {
        let parent_str =
            parent.map_or_default(|parent_id| format!(": {}", self.type_def_name(parent_id)));
        let attr_str =
            destructor.map_or_default(|dtor_id| format!(" [dtor: {}]", self.func_name(dtor_id)));
        let body = self.format_field_list(fields);
        let _ = write!(out, "proto {name}{parent_str}{attr_str} {{{body}}};");
    }

    fn write_enum_def(
        &self,
        name: &str,
        is_string_backed: bool,
        variants: &[EnumVariantDef],
        out: &mut String,
    ) {
        let backing = if is_string_backed { "String" } else { "int" };
        let body = if variants.is_empty() {
            String::new()
        } else {
            let joined = variants
                .iter()
                .map(|variant| format!("{} = {}", variant.name, self.format_const(&variant.value)))
                .collect::<Vec<_>>()
                .join(", ");
            format!(" {joined} ")
        };
        let _ = write!(out, "enum {name}: {backing} {{{body}}};");
    }

    fn write_trait_def(
        &self,
        name: &str,
        is_arena_safe: bool,
        methods: &[TraitMethodSig],
        implementors: &[TypeDefId],
        out: &mut String,
    ) {
        let mut attrs = Vec::new();
        if is_arena_safe {
            attrs.push("arena_safe".to_string());
        }
        if !implementors.is_empty() {
            let impl_names = implementors
                .iter()
                .map(|impl_id| self.type_def_name(*impl_id))
                .collect::<Vec<_>>()
                .join(", ");
            attrs.push(format!("impls: {impl_names}"));
        }
        let attr_str = if attrs.is_empty() {
            String::new()
        } else {
            format!(" [{}]", attrs.join(", "))
        };
        let _ = write!(out, "trait {name}{attr_str} {{");
        for method in methods {
            let prefix = match method.receiver_kind {
                ReceiverKind::Immutable => "func",
                ReceiverKind::Mutable => "var func",
                ReceiverKind::Static => "static func",
            };
            let param_list = method
                .params
                .iter()
                .map(|param_id| self.format_type(*param_id))
                .collect::<Vec<_>>()
                .join(", ");
            let _ = write!(
                out,
                "\n  {prefix} {}({param_list}): {};",
                method.name,
                self.format_type(method.return_type)
            );
        }
        out.push_str("\n}");
    }

    pub(super) fn write_global(&self, global: &MirGlobal, out: &mut String) {
        let keyword = if global.mutable { "var" } else { "let" };
        let type_str = self.format_type(global.type_id);
        match &global.initializer {
            Some(initializer) => {
                let _ = write!(
                    out,
                    "global {keyword} {}: {type_str} = {};",
                    global.name,
                    self.format_const(initializer)
                );
            }
            None => {
                let _ = write!(out, "global {keyword} {}: {type_str};", global.name);
            }
        }
    }

    fn format_function_header(&self, func: &MirFunction) -> String {
        let params = func
            .params
            .iter()
            .map(|&param_id| {
                let param_type = func.locals.get(param_id as usize).map_or_else(
                    || "<unknown>".to_string(),
                    |local| self.format_type(local.type_id),
                );
                format!("_{param_id}: {param_type}")
            })
            .collect::<Vec<_>>()
            .join(", ");
        let return_type = self.format_type(func.return_type);
        let prefix = match func.kind {
            FuncKind::Normal => "func",
            FuncKind::Test => "test func",
            FuncKind::Coroutine { .. } => "coro func",
            FuncKind::Destructor { .. } => "dtor func",
            FuncKind::Closure { .. } => "closure func",
            FuncKind::ExternC { .. } => "extern \"C\" func",
        };
        format!("{prefix} {}({params}): {return_type}", func.name)
    }

    fn write_local_decl(&self, local: &LocalDecl, out: &mut String) {
        let keyword = if local.mutable { "var" } else { "let" };
        let type_str = self.format_type(local.type_id);
        let mut tags = Vec::new();
        if local.is_borrowed_local {
            tags.push("borrowed");
        }
        if local.needs_drop {
            tags.push("needs_drop");
        }
        let _ = write!(out, "\n  {keyword} _{}: {type_str};", local.id);
        if !tags.is_empty() {
            let _ = write!(out, "  // {}", tags.join(", "));
        }
    }

    pub(super) fn write_function(&self, func: &MirFunction, out: &mut String) {
        let header = self.format_function_header(func);
        if matches!(func.kind, FuncKind::ExternC { .. }) {
            let _ = write!(out, "{header};");
            return;
        }

        let _ = write!(out, "{header} {{");
        let param_set: HashSet<LocalId> = func.params.iter().copied().collect();
        for local in &func.locals {
            if !param_set.contains(&local.id) {
                self.write_local_decl(local, out);
            }
        }

        for block in &func.blocks {
            let _ = write!(out, "\n\n  bb{}: {{", block.id);
            for statement in &block.statements {
                let _ = write!(out, "\n    {}", self.format_statement(statement, func));
            }
            let _ = write!(
                out,
                "\n    {}\n  }}",
                self.format_terminator(&block.terminator, func)
            );
        }
        out.push_str("\n}");
    }
}
