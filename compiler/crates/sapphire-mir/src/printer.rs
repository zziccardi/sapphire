//! Canonical Sapphire-aligned textual printer for Sapphire MIR.
//!
//! Output is byte-for-byte identical to `sapphire/mir/printer.py` and follows
//! `docs/mir_design.md` (ADR-5).

use std::collections::{HashMap, HashSet};
use std::fmt::Write;

use crate::ir::{
    AggregateKind, BinOp, Callee, FuncKind, Lvalue, MirFunction, MirGlobal, MirProgram, Operand,
    Projection, Rvalue, Statement, Terminator, UnOp,
};
use crate::types::{
    ConstValue, FieldDef, FuncId, GlobalId, MirType, MirTypeDef, ReceiverKind, TypeDefId,
    TypeDefKind, TypeId,
};

fn binop_str(op: BinOp) -> &'static str {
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

fn unop_str(op: UnOp) -> &'static str {
    match op {
        UnOp::Neg => "-",
        UnOp::Not => "!",
    }
}

fn quote_string(s: &str) -> String {
    serde_json::to_string(s).unwrap_or_else(|_| format!("\"{s}\""))
}

struct MirPrinter<'a> {
    program: &'a MirProgram,
    type_defs: HashMap<TypeDefId, &'a MirTypeDef>,
    funcs: HashMap<FuncId, &'a MirFunction>,
    globals: HashMap<GlobalId, &'a MirGlobal>,
}

impl<'a> MirPrinter<'a> {
    fn new(program: &'a MirProgram) -> Self {
        let type_defs = program.type_defs.iter().map(|td| (td.id, td)).collect();
        let funcs = program.functions.iter().map(|f| (f.id, f)).collect();
        let globals = program.globals.iter().map(|g| (g.id, g)).collect();
        Self {
            program,
            type_defs,
            funcs,
            globals,
        }
    }

    fn type_def_name(&self, def_id: TypeDefId) -> String {
        self.type_defs
            .get(&def_id)
            .map_or_else(|| format!("<typedef#{def_id}>"), |td| td.name.clone())
    }

    fn func_name(&self, func_id: FuncId) -> String {
        self.funcs
            .get(&func_id)
            .map_or_else(|| format!("<func#{func_id}>"), |f| f.name.clone())
    }

    fn get_type(&self, type_id: TypeId) -> Option<&'a MirType> {
        self.program.types.get(type_id as usize)
    }

    fn format_type(&self, type_id: TypeId) -> String {
        let Some(typ) = self.get_type(type_id) else {
            return format!("<type#{type_id}>");
        };
        match typ {
            MirType::Int => "int".to_string(),
            MirType::Float => "float".to_string(),
            MirType::Bool => "bool".to_string(),
            MirType::Void => "void".to_string(),
            MirType::String => "String".to_string(),
            MirType::Optional { inner } => format!("{}?", self.format_type(*inner)),
            MirType::MultiReturn { types } => types
                .iter()
                .map(|t| self.format_type(*t))
                .collect::<Vec<_>>()
                .join(", "),
            MirType::Function {
                params,
                return_type,
            } => {
                let p_str = params
                    .iter()
                    .map(|p| self.format_type(*p))
                    .collect::<Vec<_>>()
                    .join(", ");
                format!("({p_str}) -> {}", self.format_type(*return_type))
            }
            MirType::Struct { def_id }
            | MirType::Proto { def_id }
            | MirType::Enum { def_id }
            | MirType::TraitUnion { def_id } => self.type_def_name(*def_id),
            MirType::Array { elem } => format!("[{}]", self.format_type(*elem)),
            MirType::FixedArray { elem, length } => {
                format!("[{}; {length}]", self.format_type(*elem))
            }
            MirType::Map { key, value } => {
                format!("[{}: {}]", self.format_type(*key), self.format_type(*value))
            }
            MirType::Arena => "Arena".to_string(),
            MirType::Range => "Range".to_string(),
            MirType::Coroutine { yield_type, .. } => {
                format!("Coroutine<{}>", self.format_type(*yield_type))
            }
            MirType::Ref { inner } => format!("Ref<{}>", self.format_type(*inner)),
            MirType::SharedRef { inner } => format!("SharedRef<{}>", self.format_type(*inner)),
            MirType::WeakRef { inner } => format!("WeakRef<{}>", self.format_type(*inner)),
            MirType::DynamicTrait { def_id } => {
                format!("Dynamic<{}>", self.type_def_name(*def_id))
            }
            MirType::Borrow { inner, mutable } => {
                let prefix = if *mutable { "borrow var" } else { "borrow" };
                format!("{prefix} {}", self.format_type(*inner))
            }
        }
    }

    fn format_const(&self, val: &ConstValue) -> String {
        match val {
            ConstValue::Int { value } => value.to_string(),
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

    fn resolve_field_name(
        &self,
        current_type: Option<&MirType>,
        index: u32,
    ) -> (String, Option<MirType>) {
        match current_type {
            Some(MirType::Struct { def_id } | MirType::Proto { def_id }) => {
                if let Some(td) = self.type_defs.get(def_id) {
                    let fields: Option<&[FieldDef]> = match &td.kind {
                        TypeDefKind::Struct { fields, .. } | TypeDefKind::Proto { fields, .. } => {
                            Some(fields)
                        }
                        _ => None,
                    };
                    if let Some(fld) = fields.and_then(|fs| fs.get(index as usize)) {
                        return (fld.name.clone(), self.get_type(fld.type_id).cloned());
                    }
                }
            }
            Some(MirType::MultiReturn { types }) => {
                if let Some(&tid) = types.get(index as usize) {
                    return (index.to_string(), self.get_type(tid).cloned());
                }
            }
            _ => {}
        }
        (index.to_string(), None)
    }

    fn format_lvalue(&self, lv: &Lvalue, func: &MirFunction) -> String {
        let (mut text, mut cur_type) = if let Some(gid) = lv.global_id {
            if let Some(glob) = self.globals.get(&gid) {
                (
                    format!("@{}", glob.name),
                    self.get_type(glob.type_id).cloned(),
                )
            } else {
                (format!("@<global#{gid}>"), None)
            }
        } else {
            (
                format!("_{}", lv.local),
                func.locals
                    .get(lv.local as usize)
                    .and_then(|loc| self.get_type(loc.type_id).cloned()),
            )
        };

        for proj in &lv.projections {
            match proj {
                Projection::Deref => {
                    text = format!("*{text}");
                    cur_type = match cur_type {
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
                    let (fname, next_ty) = self.resolve_field_name(cur_type.as_ref(), *index);
                    text = format!("{text}.{fname}");
                    cur_type = next_ty;
                }
                Projection::Index { local } => {
                    text = format!("{text}[_{local}]");
                    cur_type = match cur_type {
                        Some(MirType::Array { elem } | MirType::FixedArray { elem, .. }) => {
                            self.get_type(elem).cloned()
                        }
                        _ => None,
                    };
                }
                Projection::UnwrapOptional => {
                    text = format!("({text} as value)");
                    cur_type = match cur_type {
                        Some(MirType::Optional { inner }) => self.get_type(inner).cloned(),
                        _ => None,
                    };
                }
                Projection::TraitVariant { index } => {
                    let mut variant_name = format!("variant#{index}");
                    let mut next_type = None;
                    if let Some(MirType::TraitUnion { def_id }) = cur_type {
                        if let Some(td) = self.type_defs.get(&def_id) {
                            if let TypeDefKind::Trait { implementors, .. } = &td.kind {
                                if let Some(&impl_id) = implementors.get(*index as usize) {
                                    variant_name = self.type_def_name(impl_id);
                                    next_type = match self.type_defs.get(&impl_id) {
                                        Some(itd)
                                            if matches!(itd.kind, TypeDefKind::Proto { .. }) =>
                                        {
                                            Some(MirType::Proto { def_id: impl_id })
                                        }
                                        _ => Some(MirType::Struct { def_id: impl_id }),
                                    };
                                }
                            }
                        }
                    }
                    text = format!("({text} as {variant_name})");
                    cur_type = next_type;
                }
            }
        }
        text
    }

    fn format_operand(&self, op: &Operand, func: &MirFunction) -> String {
        match op {
            Operand::Copy { lvalue } => format!("copy {}", self.format_lvalue(lvalue, func)),
            Operand::Move { lvalue } => format!("move {}", self.format_lvalue(lvalue, func)),
            Operand::Const { value, .. } => self.format_const(value),
            Operand::Borrow { lvalue } => format!("borrow {}", self.format_lvalue(lvalue, func)),
            Operand::BorrowVar { lvalue } => {
                format!("borrow var {}", self.format_lvalue(lvalue, func))
            }
        }
    }

    fn proto_fields_for_operand(&self, op: &Operand, func: &MirFunction) -> Option<&'a [FieldDef]> {
        let lv = match op {
            Operand::Copy { lvalue }
            | Operand::Move { lvalue }
            | Operand::Borrow { lvalue }
            | Operand::BorrowVar { lvalue } => lvalue,
            Operand::Const { .. } => return None,
        };
        let mut typ = self.get_type(func.locals.get(lv.local as usize)?.type_id)?;
        if let MirType::Borrow { inner, .. } = typ {
            typ = self.get_type(*inner)?;
        }
        if let MirType::Proto { def_id } = typ {
            if let TypeDefKind::Proto { fields, .. } = &self.type_defs.get(def_id)?.kind {
                return Some(fields.as_slice());
            }
        }
        None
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
                let field_defs = self.type_defs.get(def_id).and_then(|td| match &td.kind {
                    TypeDefKind::Struct { fields, .. } => Some(fields.as_slice()),
                    _ => None,
                });
                let parts: Vec<String> = fields
                    .iter()
                    .enumerate()
                    .map(|(i, f)| {
                        let fname = field_defs
                            .and_then(|fs| fs.get(i))
                            .map_or_else(|| i.to_string(), |fd| fd.name.clone());
                        format!("{fname} = {}", self.format_operand(f, func))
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
                let inner = fields
                    .iter()
                    .map(|f| self.format_operand(f, func))
                    .collect::<Vec<_>>()
                    .join(", ");
                format!("return_pack({inner})")
            }
            AggregateKind::Array { .. } => {
                let inner = fields
                    .iter()
                    .map(|f| self.format_operand(f, func))
                    .collect::<Vec<_>>()
                    .join(", ");
                format!("[{inner}]")
            }
            AggregateKind::FixedArray { length, .. } => {
                let inner = fields
                    .iter()
                    .map(|f| self.format_operand(f, func))
                    .collect::<Vec<_>>()
                    .join(", ");
                format!("[{inner}; {length}]")
            }
            AggregateKind::Map { .. } => {
                let mut pairs = Vec::new();
                for chunk in fields.chunks(2) {
                    let k = self.format_operand(&chunk[0], func);
                    let v = chunk
                        .get(1)
                        .map_or_else(|| "none".to_string(), |op| self.format_operand(op, func));
                    pairs.push(format!("{k}: {v}"));
                }
                let inner = if pairs.is_empty() {
                    String::new()
                } else {
                    format!(" {} ", pairs.join(", "))
                };
                format!("{{{inner}}}")
            }
            AggregateKind::Optional { .. } => {
                let inner = fields
                    .first()
                    .map_or_else(|| "none".to_string(), |op| self.format_operand(op, func));
                format!("optional({inner})")
            }
        }
    }

    fn format_rvalue(&self, rv: &Rvalue, func: &MirFunction) -> String {
        match rv {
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
            } => {
                let mut base = format!("clone {}", self.format_operand(proto, func));
                if let Some(a) = arena {
                    let _ = write!(base, " in {}", self.format_lvalue(a, func));
                }
                let pfields = self.proto_fields_for_operand(proto, func);
                let parts: Vec<String> = overrides
                    .iter()
                    .map(|ov| {
                        let fname = pfields
                            .and_then(|fs| fs.get(ov.field_index as usize))
                            .map_or_else(|| ov.field_index.to_string(), |fd| fd.name.clone());
                        format!("{fname} = {}", self.format_operand(&ov.value, func))
                    })
                    .collect();
                let inner = if parts.is_empty() {
                    String::new()
                } else {
                    format!(" {} ", parts.join(", "))
                };
                format!("{base} {{{inner}}}")
            }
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

    fn format_stmt(&self, stmt: &Statement, func: &MirFunction) -> String {
        match stmt {
            Statement::Assign { lvalue, rvalue, .. } => format!(
                "{} = {};",
                self.format_lvalue(lvalue, func),
                self.format_rvalue(rvalue, func)
            ),
            Statement::StartLocal { local } => format!("start _{local};"),
            Statement::EndLocal { local } => format!("end _{local};"),
            Statement::Drop { lvalue, flag, .. } => {
                let lv = self.format_lvalue(lvalue, func);
                match flag {
                    Some(f) => format!("drop {lv} if _{f};"),
                    None => format!("drop {lv};"),
                }
            }
            Statement::SetDropFlag { flag, active } => {
                let val = if *active { "true" } else { "false" };
                format!("drop_flag _{flag} = {val};")
            }
            Statement::ArenaRegister {
                arena,
                value,
                destructor,
            } => {
                let a = self.format_lvalue(arena, func);
                let v = self.format_lvalue(value, func);
                match destructor {
                    Some(dtor) => {
                        format!("arena_register {a}, {v}, dtor {};", self.func_name(*dtor))
                    }
                    None => format!("arena_register {a}, {v};"),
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
                let tname = self.type_def_name(*trait_def);
                let mname = self
                    .type_defs
                    .get(trait_def)
                    .and_then(|td| match &td.kind {
                        TypeDefKind::Trait { methods, .. } => methods.get(*method_index as usize),
                        _ => None,
                    })
                    .map_or_else(|| format!("method#{method_index}"), |m| m.name.clone());
                format!("{tname}.{mname}")
            }
            Callee::Intrinsic { name } => format!("@intrinsic({name})"),
            Callee::ExternC { symbol } => format!("@extern({})", quote_string(symbol)),
        }
    }

    fn is_bool_operand(&self, op: &Operand, func: &MirFunction) -> bool {
        match op {
            Operand::Const { value, .. } => matches!(value, ConstValue::Bool { .. }),
            Operand::Copy { lvalue } | Operand::Move { lvalue }
                if lvalue.projections.is_empty() =>
            {
                func.locals
                    .get(lvalue.local as usize)
                    .and_then(|loc| self.get_type(loc.type_id))
                    .is_some_and(|t| matches!(t, MirType::Bool))
            }
            _ => false,
        }
    }

    fn format_term(&self, term: &Terminator, func: &MirFunction) -> String {
        match term {
            Terminator::Goto { target } => format!("goto bb{target};"),
            Terminator::Switch {
                value,
                targets,
                otherwise,
            } => {
                let is_bool = self.is_bool_operand(value, func);
                let mut arms: Vec<String> = targets
                    .iter()
                    .map(|st| {
                        let pat = if is_bool {
                            if st.value != 0 { "true" } else { "false" }.to_string()
                        } else {
                            st.value.to_string()
                        };
                        format!("{pat} -> bb{}", st.target)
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
                let a_str = args
                    .iter()
                    .map(|a| self.format_operand(a, func))
                    .collect::<Vec<_>>()
                    .join(", ");
                format!(
                    "{} = call {}({a_str}) -> bb{next_block};",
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

    fn format_type_def(&self, td: &MirTypeDef) -> Vec<String> {
        match &td.kind {
            TypeDefKind::Struct {
                fields,
                destructor,
                copy_hook,
                has_diamond_destructor,
                ..
            } => {
                let mut attrs = Vec::new();
                if let Some(d) = destructor {
                    attrs.push(format!("dtor: {}", self.func_name(*d)));
                }
                if let Some(c) = copy_hook {
                    attrs.push(format!("copy: {}", self.func_name(*c)));
                }
                if *has_diamond_destructor {
                    attrs.push("diamond_dtor".to_string());
                }
                let attr_str = if attrs.is_empty() {
                    String::new()
                } else {
                    format!(" [{}]", attrs.join(", "))
                };
                let f_str = fields
                    .iter()
                    .map(|f| format!("{}: {}", f.name, self.format_type(f.type_id)))
                    .collect::<Vec<_>>()
                    .join(", ");
                let body = if f_str.is_empty() {
                    String::new()
                } else {
                    format!(" {f_str} ")
                };
                vec![format!("struct {}{attr_str} {{{body}}};", td.name)]
            }
            TypeDefKind::Proto {
                fields,
                parent,
                destructor,
                ..
            } => {
                let par_str = parent.map_or_default(|p| format!(": {}", self.type_def_name(p)));
                let attr_str =
                    destructor.map_or_default(|d| format!(" [dtor: {}]", self.func_name(d)));
                let f_str = fields
                    .iter()
                    .map(|f| format!("{}: {}", f.name, self.format_type(f.type_id)))
                    .collect::<Vec<_>>()
                    .join(", ");
                let body = if f_str.is_empty() {
                    String::new()
                } else {
                    format!(" {f_str} ")
                };
                vec![format!("proto {}{par_str}{attr_str} {{{body}}};", td.name)]
            }
            TypeDefKind::Enum {
                is_string_backed,
                variants,
            } => {
                let backing = if *is_string_backed { "String" } else { "int" };
                let v_str = variants
                    .iter()
                    .map(|v| format!("{} = {}", v.name, self.format_const(&v.value)))
                    .collect::<Vec<_>>()
                    .join(", ");
                let body = if v_str.is_empty() {
                    String::new()
                } else {
                    format!(" {v_str} ")
                };
                vec![format!("enum {}: {backing} {{{body}}};", td.name)]
            }
            TypeDefKind::Trait {
                is_arena_safe,
                methods,
                implementors,
            } => {
                let mut attrs = Vec::new();
                if *is_arena_safe {
                    attrs.push("arena_safe".to_string());
                }
                if !implementors.is_empty() {
                    let impls = implementors
                        .iter()
                        .map(|i| self.type_def_name(*i))
                        .collect::<Vec<_>>()
                        .join(", ");
                    attrs.push(format!("impls: {impls}"));
                }
                let attr_str = if attrs.is_empty() {
                    String::new()
                } else {
                    format!(" [{}]", attrs.join(", "))
                };
                let mut lines = vec![format!("trait {}{attr_str} {{", td.name)];
                for m in methods {
                    let prefix = match m.receiver_kind {
                        ReceiverKind::Immutable => "func",
                        ReceiverKind::Mutable => "var func",
                        ReceiverKind::Static => "static func",
                    };
                    let p_str = m
                        .params
                        .iter()
                        .map(|p| self.format_type(*p))
                        .collect::<Vec<_>>()
                        .join(", ");
                    lines.push(format!(
                        "  {prefix} {}({p_str}): {};",
                        m.name,
                        self.format_type(m.return_type)
                    ));
                }
                lines.push("}".to_string());
                lines
            }
        }
    }

    fn format_global(&self, g: &MirGlobal) -> String {
        let kw = if g.mutable { "var" } else { "let" };
        let ty = self.format_type(g.type_id);
        match &g.initializer {
            Some(init) => format!(
                "global {kw} {}: {ty} = {};",
                g.name,
                self.format_const(init)
            ),
            None => format!("global {kw} {}: {ty};", g.name),
        }
    }

    fn format_function(&self, func: &MirFunction) -> Vec<String> {
        let params = func
            .params
            .iter()
            .map(|&pid| {
                let p_ty = func.locals.get(pid as usize).map_or_else(
                    || "<unknown>".to_string(),
                    |loc| self.format_type(loc.type_id),
                );
                format!("_{pid}: {p_ty}")
            })
            .collect::<Vec<_>>()
            .join(", ");
        let ret = self.format_type(func.return_type);
        let prefix = match func.kind {
            FuncKind::Normal => "func",
            FuncKind::Test => "test func",
            FuncKind::Coroutine { .. } => "coro func",
            FuncKind::Destructor { .. } => "dtor func",
            FuncKind::Closure { .. } => "closure func",
            FuncKind::ExternC { .. } => "extern \"C\" func",
        };
        let header = format!("{prefix} {}({params}): {ret}", func.name);
        if matches!(func.kind, FuncKind::ExternC { .. }) {
            return vec![format!("{header};")];
        }

        let mut lines = vec![format!("{header} {{")];
        let param_set: HashSet<u32> = func.params.iter().copied().collect();
        for loc in &func.locals {
            if param_set.contains(&loc.id) {
                continue;
            }
            let kw = if loc.mutable { "var" } else { "let" };
            let ty = self.format_type(loc.type_id);
            let mut tags = Vec::new();
            if loc.is_borrowed_local {
                tags.push("borrowed");
            }
            if loc.needs_drop {
                tags.push("needs_drop");
            }
            let comment = if tags.is_empty() {
                String::new()
            } else {
                format!("  // {}", tags.join(", "))
            };
            lines.push(format!("  {kw} _{}: {ty};{comment}", loc.id));
        }

        for bb in &func.blocks {
            lines.push(String::new());
            lines.push(format!("  bb{}: {{", bb.id));
            for stmt in &bb.statements {
                lines.push(format!("    {}", self.format_stmt(stmt, func)));
            }
            lines.push(format!("    {}", self.format_term(&bb.terminator, func)));
            lines.push("  }".to_string());
        }
        lines.push("}".to_string());
        lines
    }

    fn render(&self) -> String {
        let mut sections = vec![format!("mir_version {};", self.program.schema_version)];
        if !self.program.type_defs.is_empty() {
            let mut td_lines = Vec::new();
            for td in &self.program.type_defs {
                td_lines.extend(self.format_type_def(td));
            }
            sections.push(td_lines.join("\n"));
        }
        if !self.program.globals.is_empty() {
            sections.push(
                self.program
                    .globals
                    .iter()
                    .map(|g| self.format_global(g))
                    .collect::<Vec<_>>()
                    .join("\n"),
            );
        }
        for func in &self.program.functions {
            sections.push(self.format_function(func).join("\n"));
        }
        format!("{}\n", sections.join("\n\n"))
    }
}

/// Renders `program` in Sapphire's canonical textual MIR format.
pub fn print_mir(program: &MirProgram) -> String {
    MirPrinter::new(program).render()
}

#[cfg(test)]
#[path = "printer_test.rs"]
mod tests;
