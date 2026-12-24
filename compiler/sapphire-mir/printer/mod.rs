//! Canonical Sapphire-aligned textual printer for Sapphire MIR.
//!
//! Output is byte-for-byte identical to `sapphire/mir/printer.py` and follows
//! `docs/mir_design.md` (ADR-5).

mod body;
mod items;

use std::collections::HashMap;
use std::fmt::Write;

use crate::ir::{BinOp, MirFunction, MirGlobal, MirProgram, UnOp};
use crate::types::{ConstValue, FuncId, GlobalId, MirType, MirTypeDef, TypeDefId, TypeId};

pub(super) const fn binop_str(op: BinOp) -> &'static str {
    match op {
        BinOp::Add => "+",
        BinOp::Sub => "-",
        BinOp::Mul => "*",
        BinOp::Div => "/",
        BinOp::Rem => "%",
        BinOp::Eq => "==",
        BinOp::Ne => "!=",
        BinOp::Lt => "<",
        BinOp::Le => "<=",
        BinOp::Gt => ">",
        BinOp::Ge => ">=",
    }
}

pub(super) const fn unop_str(op: UnOp) -> &'static str {
    match op {
        UnOp::Neg => "-",
        UnOp::Not => "!",
    }
}

/// Formats a string literal using JSON escaping to stay byte-for-byte identical
/// with Python's `json.dumps(value, ensure_ascii=False)`.
pub(super) fn quote_string(text: &str) -> String {
    serde_json::to_string(text).unwrap_or_else(|_| format!("\"{text}\""))
}

struct MirPrinter<'a> {
    program: &'a MirProgram,
    type_defs: HashMap<TypeDefId, &'a MirTypeDef>,
    funcs: HashMap<FuncId, &'a MirFunction>,
    globals: HashMap<GlobalId, &'a MirGlobal>,
}

impl<'a> MirPrinter<'a> {
    fn new(program: &'a MirProgram) -> Self {
        let type_defs = program
            .type_defs
            .iter()
            .map(|type_def| (type_def.id, type_def))
            .collect();
        let funcs = program
            .functions
            .iter()
            .map(|func| (func.id, func))
            .collect();
        let globals = program
            .globals
            .iter()
            .map(|global| (global.id, global))
            .collect();
        Self {
            program,
            type_defs,
            funcs,
            globals,
        }
    }

    pub(super) fn type_def_name(&self, def_id: TypeDefId) -> String {
        self.type_defs
            .get(&def_id)
            .map_or_else(|| format!("<typedef#{def_id}>"), |def| def.name.clone())
    }

    pub(super) fn func_name(&self, func_id: FuncId) -> String {
        self.funcs
            .get(&func_id)
            .map_or_else(|| format!("<func#{func_id}>"), |func| func.name.clone())
    }

    pub(super) fn get_type(&self, type_id: TypeId) -> Option<&'a MirType> {
        self.program.types.get(type_id as usize)
    }

    pub(super) fn format_type(&self, type_id: TypeId) -> String {
        let mut visiting = std::collections::HashSet::new();
        let mut budget = 4096_usize;
        self.format_type_bounded(type_id, 0, &mut visiting, &mut budget)
    }

    fn format_type_bounded(
        &self,
        type_id: TypeId,
        depth: usize,
        visiting: &mut std::collections::HashSet<TypeId>,
        budget: &mut usize,
    ) -> String {
        let Some(mir_type) = self.get_type(type_id) else {
            return format!("<type#{type_id}>");
        };
        if depth > 128 || *budget == 0 {
            return format!("<type#{type_id}:truncated>");
        }
        if !visiting.insert(type_id) {
            return format!("<cycle#{type_id}>");
        }
        *budget -= 1;
        let rendered = self.format_mir_type(mir_type, depth, visiting, budget);
        visiting.remove(&type_id);
        rendered
    }

    fn format_mir_type(
        &self,
        mir_type: &MirType,
        depth: usize,
        visiting: &mut std::collections::HashSet<TypeId>,
        budget: &mut usize,
    ) -> String {
        let mut sub = |tid| self.format_type_bounded(tid, depth + 1, visiting, budget);
        match mir_type {
            MirType::Int => "int".to_string(),
            MirType::Float => "float".to_string(),
            MirType::Bool => "bool".to_string(),
            MirType::Void => "void".to_string(),
            MirType::String => "String".to_string(),
            MirType::Arena => "Arena".to_string(),
            MirType::Range => "Range".to_string(),
            MirType::Optional { inner } => format!("{}?", sub(*inner)),
            MirType::MultiReturn { types } => {
                types.iter().map(|&t| sub(t)).collect::<Vec<_>>().join(", ")
            }
            MirType::Function {
                params,
                return_type,
            } => {
                let param_list = params
                    .iter()
                    .map(|&p| sub(p))
                    .collect::<Vec<_>>()
                    .join(", ");
                format!("({param_list}) -> {}", sub(*return_type))
            }
            MirType::Struct { def_id }
            | MirType::Proto { def_id }
            | MirType::Enum { def_id }
            | MirType::TraitUnion { def_id } => self.type_def_name(*def_id),
            MirType::Array { elem } => format!("[{}]", sub(*elem)),
            MirType::FixedArray { elem, length } => format!("[{}; {length}]", sub(*elem)),
            MirType::Map { key, value } => format!("[{}: {}]", sub(*key), sub(*value)),
            MirType::Coroutine { yield_type, .. } => format!("Coroutine<{}>", sub(*yield_type)),
            MirType::Ref { inner } => format!("Ref<{}>", sub(*inner)),
            MirType::SharedRef { inner } => format!("SharedRef<{}>", sub(*inner)),
            MirType::WeakRef { inner } => format!("WeakRef<{}>", sub(*inner)),
            MirType::DynamicTrait { def_id } => format!("Dynamic<{}>", self.type_def_name(*def_id)),
            MirType::Borrow { inner, mutable } => {
                let prefix = if *mutable { "borrow var" } else { "borrow" };
                format!("{prefix} {}", sub(*inner))
            }
        }
    }

    pub(super) fn format_const(&self, value: &ConstValue) -> String {
        match value {
            ConstValue::Int { value } => value.to_string(),
            // Rust Debug formatting matches Python's shortest round-trip repr for finite f64.
            ConstValue::Float { value } => format!("{value:?}"),
            ConstValue::Bool { value } => if *value { "true" } else { "false" }.to_string(),
            ConstValue::String { value } => quote_string(value),
            ConstValue::Void => "void".to_string(),
            ConstValue::None => "none".to_string(),
            ConstValue::EnumVariant { def_id, variant } => {
                format!("{}.{variant}", self.type_def_name(*def_id))
            }
            ConstValue::FuncItem { func_id } => self.func_name(*func_id),
        }
    }

    fn render(&self) -> String {
        let mut out = String::new();
        let _ = write!(out, "mir_version {};", self.program.schema_version);

        if !self.program.type_defs.is_empty() {
            out.push_str("\n\n");
            for (index, type_def) in self.program.type_defs.iter().enumerate() {
                if index > 0 {
                    out.push('\n');
                }
                self.write_type_def(type_def, &mut out);
            }
        }
        if !self.program.globals.is_empty() {
            out.push_str("\n\n");
            for (index, global) in self.program.globals.iter().enumerate() {
                if index > 0 {
                    out.push('\n');
                }
                self.write_global(global, &mut out);
            }
        }
        for func in &self.program.functions {
            out.push_str("\n\n");
            self.write_function(func, &mut out);
        }
        out.push('\n');
        out
    }
}

/// Renders `program` in Sapphire's canonical textual MIR format.
#[must_use]
pub fn print_mir(program: &MirProgram) -> String {
    MirPrinter::new(program).render()
}

#[cfg(test)]
#[path = "../printer_test.rs"]
mod tests;
