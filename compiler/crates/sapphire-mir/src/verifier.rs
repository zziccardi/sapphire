//! Structural and type-invariant verifier for Sapphire MIR (`mir_verify`).
//!
//! Enforces every invariant specified in `docs/mir_design.md` before and after
//! MIR transformation passes, mirroring `sapphire/mir/verifier.py`.

use std::collections::{HashMap, HashSet};
use std::fmt;

use crate::ir::{
    AggregateKind, Callee, FuncKind, Lvalue, MirFunction, MirGlobal, MirProgram, Operand,
    Projection, Rvalue, Statement, Terminator, MIR_SCHEMA_VERSION,
};
use crate::types::{
    is_known_intrinsic, ConstValue, GlobalId, MirType, MirTypeDef, TypeDefId, TypeDefKind, TypeId,
};

/// Options controlling post-pass verification invariants.
#[derive(Debug, Clone, Copy, Default)]
pub struct VerifyOptions {
    /// Reject any remaining `MirType::TraitUnion` or `Callee::TraitMethod`.
    pub post_trait_lowering: bool,
    /// Reject any remaining `Terminator::Yield`.
    pub post_coroutine_transform: bool,
}

/// Error returned by `assert_valid_mir` when verification fails.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct MirVerificationError {
    pub errors: Vec<String>,
}

impl fmt::Display for MirVerificationError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        writeln!(f, "MIR verification failed:")?;
        for err in &self.errors {
            writeln!(f, "  - {err}")?;
        }
        Ok(())
    }
}

impl std::error::Error for MirVerificationError {}

fn parse_semver(raw: &str) -> Option<(u32, u32, u32)> {
    let mut parts = raw.split('.');
    let major = parts.next()?.parse().ok()?;
    let minor = parts.next()?.parse().ok()?;
    let patch = parts.next()?.parse().ok()?;
    if parts.next().is_some() {
        return None;
    }
    Some((major, minor, patch))
}

struct MirVerifier<'a> {
    program: &'a MirProgram,
    options: VerifyOptions,
    errors: Vec<String>,
    type_defs: HashMap<TypeDefId, &'a MirTypeDef>,
    func_ids: HashSet<u32>,
    globals: HashMap<GlobalId, &'a MirGlobal>,
}

impl<'a> MirVerifier<'a> {
    fn new(program: &'a MirProgram, options: VerifyOptions) -> Self {
        Self {
            program,
            options,
            errors: Vec::new(),
            type_defs: HashMap::new(),
            func_ids: HashSet::new(),
            globals: HashMap::new(),
        }
    }

    fn err(&mut self, msg: impl Into<String>) {
        self.errors.push(msg.into());
    }

    fn check_type_id(&mut self, type_id: TypeId, ctx: &str) -> Option<&'a MirType> {
        if let Some(t) = self.program.types.get(type_id as usize) {
            Some(t)
        } else {
            self.err(format!("{ctx}: invalid TypeId {type_id}"));
            None
        }
    }

    fn check_typedef_id(&mut self, def_id: TypeDefId, ctx: &str) -> Option<&'a MirTypeDef> {
        if let Some(td) = self.type_defs.get(&def_id).copied() {
            Some(td)
        } else {
            self.err(format!("{ctx}: invalid TypeDefId {def_id}"));
            None
        }
    }

    fn check_func_id(&mut self, func_id: u32, ctx: &str) {
        if !self.func_ids.contains(&func_id) {
            self.err(format!("{ctx}: invalid FuncId {func_id}"));
        }
    }

    fn verify_schema_version(&mut self) {
        let Some((major, _, _)) = parse_semver(&self.program.schema_version) else {
            self.err(format!(
                "invalid SemVer schema_version: {:?}",
                self.program.schema_version
            ));
            return;
        };
        let (expected_major, _, _) = parse_semver(MIR_SCHEMA_VERSION).unwrap_or((0, 0, 0));
        if major != expected_major {
            self.err(format!(
                "incompatible schema_version major {major} (expected {expected_major})"
            ));
        }
    }

    fn verify_tables(&mut self) {
        for (idx, td) in self.program.type_defs.iter().enumerate() {
            if td.id as usize != idx {
                self.err(format!(
                    "type_defs[{idx}]: id {} does not match index {idx}",
                    td.id
                ));
            }
            self.type_defs.insert(td.id, td);
        }
        for (idx, func) in self.program.functions.iter().enumerate() {
            if func.id as usize != idx {
                self.err(format!(
                    "functions[{idx}]: id {} does not match index {idx}",
                    func.id
                ));
            }
            self.func_ids.insert(func.id);
        }
        for (idx, glob) in self.program.globals.iter().enumerate() {
            if glob.id as usize != idx {
                self.err(format!(
                    "globals[{idx}]: id {} does not match index {idx}",
                    glob.id
                ));
            }
            self.globals.insert(glob.id, glob);
        }
        if let Some(id) = self.program.init_globals {
            self.check_func_id(id, "program.init_globals");
        }
        if let Some(id) = self.program.entry_point {
            self.check_func_id(id, "program.entry_point");
        }
    }

    fn verify_types(&mut self) {
        for (idx, typ) in self.program.types.iter().enumerate() {
            let ctx = format!("types[{idx}]");
            match typ {
                MirType::Optional { inner }
                | MirType::WeakRef { inner }
                | MirType::Borrow { inner, .. } => {
                    self.check_type_id(*inner, &ctx);
                }
                MirType::MultiReturn { types } => {
                    if types.len() < 2 {
                        self.err(format!("{ctx}: MultiReturn must have at least 2 types"));
                    }
                    for &st in types {
                        if matches!(
                            self.check_type_id(st, &ctx),
                            Some(MirType::MultiReturn { .. })
                        ) {
                            self.err(format!("{ctx}: nested MultiReturn is prohibited"));
                        }
                    }
                }
                MirType::Function {
                    params,
                    return_type,
                } => {
                    for &p in params {
                        if matches!(
                            self.check_type_id(p, &ctx),
                            Some(MirType::MultiReturn { .. })
                        ) {
                            self.err(format!("{ctx}: MultiReturn cannot be a parameter type"));
                        }
                    }
                    self.check_type_id(*return_type, &ctx);
                }
                MirType::Struct { def_id } => {
                    if let Some(td) = self.check_typedef_id(*def_id, &ctx) {
                        if !matches!(td.kind, TypeDefKind::Struct { .. }) {
                            self.err(format!(
                                "{ctx}: StructType references non-Struct def {def_id}"
                            ));
                        }
                    }
                }
                MirType::Proto { def_id } => {
                    if let Some(td) = self.check_typedef_id(*def_id, &ctx) {
                        if !matches!(td.kind, TypeDefKind::Proto { .. }) {
                            self.err(format!(
                                "{ctx}: ProtoType references non-Proto def {def_id}"
                            ));
                        }
                    }
                }
                MirType::Enum { def_id } => {
                    if let Some(td) = self.check_typedef_id(*def_id, &ctx) {
                        if !matches!(td.kind, TypeDefKind::Enum { .. }) {
                            self.err(format!("{ctx}: EnumType references non-Enum def {def_id}"));
                        }
                    }
                }
                MirType::Array { elem } => {
                    if matches!(
                        self.check_type_id(*elem, &ctx),
                        Some(MirType::MultiReturn { .. })
                    ) {
                        self.err(format!("{ctx}: MultiReturn cannot be an array element"));
                    }
                }
                MirType::FixedArray { elem, length } => {
                    if matches!(
                        self.check_type_id(*elem, &ctx),
                        Some(MirType::MultiReturn { .. })
                    ) {
                        self.err(format!("{ctx}: MultiReturn cannot be an array element"));
                    }
                    if *length < 0 {
                        self.err(format!("{ctx}: FixedArray length must be non-negative"));
                    }
                }
                MirType::Map { key, value } => {
                    let kt = self.check_type_id(*key, &ctx);
                    let vt = self.check_type_id(*value, &ctx);
                    if matches!(kt, Some(MirType::MultiReturn { .. }))
                        || matches!(vt, Some(MirType::MultiReturn { .. }))
                    {
                        self.err(format!("{ctx}: MultiReturn cannot appear in Map type"));
                    }
                }
                MirType::Coroutine { yield_type, .. } => {
                    self.check_type_id(*yield_type, &ctx);
                }
                MirType::Ref { inner } | MirType::SharedRef { inner } => {
                    match self.check_type_id(*inner, &ctx) {
                        Some(MirType::MultiReturn { .. }) => {
                            self.err(format!(
                                "{ctx}: MultiReturn cannot be boxed in Ref/SharedRef"
                            ));
                        }
                        Some(MirType::Proto { .. }) => {
                            self.err(format!("{ctx}: Proto cannot be boxed in Ref/SharedRef"));
                        }
                        Some(MirType::TraitUnion { def_id }) => {
                            if let Some(td) = self.type_defs.get(def_id) {
                                if let TypeDefKind::Trait {
                                    is_arena_safe: true,
                                    ..
                                } = td.kind
                                {
                                    self.err(format!(
                                        "{ctx}: arena_safe trait '{}' cannot be boxed in Ref/SharedRef",
                                        td.name
                                    ));
                                }
                            }
                        }
                        _ => {}
                    }
                }
                MirType::TraitUnion { def_id } => {
                    if self.options.post_trait_lowering {
                        self.err(format!("{ctx}: TraitUnion remains after trait_lowering"));
                    }
                    if let Some(td) = self.check_typedef_id(*def_id, &ctx) {
                        if !matches!(td.kind, TypeDefKind::Trait { .. }) {
                            self.err(format!(
                                "{ctx}: TraitUnion references non-Trait def {def_id}"
                            ));
                        }
                    }
                }
                MirType::DynamicTrait { def_id } => {
                    if let Some(td) = self.check_typedef_id(*def_id, &ctx) {
                        if !matches!(td.kind, TypeDefKind::Trait { .. }) {
                            self.err(format!(
                                "{ctx}: DynamicTrait references non-Trait def {def_id}"
                            ));
                        }
                    }
                }
                MirType::Int
                | MirType::Float
                | MirType::Bool
                | MirType::Void
                | MirType::String
                | MirType::Arena
                | MirType::Range => {}
            }
        }
    }

    fn verify_type_defs(&mut self) {
        for td in &self.program.type_defs {
            let ctx = format!("type_defs[{}]({})", td.id, td.name);
            match &td.kind {
                TypeDefKind::Struct {
                    fields,
                    destructor,
                    copy_hook,
                    parent_destructors,
                    traits,
                    ..
                } => {
                    for f in fields {
                        if matches!(
                            self.check_type_id(f.type_id, &format!("{ctx}.{}", f.name)),
                            Some(MirType::MultiReturn { .. })
                        ) {
                            self.err(format!(
                                "{ctx}.{}: MultiReturn cannot be a struct field",
                                f.name
                            ));
                        }
                    }
                    if let Some(d) = destructor {
                        self.check_func_id(*d, &format!("{ctx}.destructor"));
                    }
                    if let Some(c) = copy_hook {
                        self.check_func_id(*c, &format!("{ctx}.copy_hook"));
                    }
                    for &pd in parent_destructors {
                        self.check_func_id(pd, &format!("{ctx}.parent_destructors"));
                    }
                    for te in traits {
                        self.check_typedef_id(te.trait_def, &format!("{ctx}.traits"));
                        for &mid in &te.methods {
                            self.check_func_id(mid, &format!("{ctx}.traits"));
                        }
                    }
                }
                TypeDefKind::Proto {
                    fields,
                    parent,
                    destructor,
                    traits,
                } => {
                    for f in fields {
                        if matches!(
                            self.check_type_id(f.type_id, &format!("{ctx}.{}", f.name)),
                            Some(MirType::MultiReturn { .. })
                        ) {
                            self.err(format!(
                                "{ctx}.{}: MultiReturn cannot be a proto field",
                                f.name
                            ));
                        }
                    }
                    if let Some(p) = parent {
                        if let Some(ptd) = self.check_typedef_id(*p, &format!("{ctx}.parent")) {
                            if !matches!(ptd.kind, TypeDefKind::Proto { .. }) {
                                self.err(format!("{ctx}: proto parent {p} is not a Proto"));
                            }
                        }
                    }
                    if let Some(d) = destructor {
                        self.check_func_id(*d, &format!("{ctx}.destructor"));
                    }
                    for te in traits {
                        if let Some(ttd) =
                            self.check_typedef_id(te.trait_def, &format!("{ctx}.traits"))
                        {
                            if let TypeDefKind::Trait {
                                is_arena_safe: false,
                                ..
                            } = ttd.kind
                            {
                                self.err(format!(
                                    "{ctx}: proto implements non-arena_safe trait '{}'",
                                    ttd.name
                                ));
                            }
                        }
                        for &mid in &te.methods {
                            self.check_func_id(mid, &format!("{ctx}.traits"));
                        }
                    }
                }
                TypeDefKind::Enum { .. } => {}
                TypeDefKind::Trait {
                    is_arena_safe,
                    methods,
                    implementors,
                } => {
                    for m in methods {
                        let mctx = format!("{ctx}.{}", m.name);
                        for &p in &m.params {
                            self.check_type_id(p, &mctx);
                        }
                        self.check_type_id(m.return_type, &mctx);
                    }
                    for &impl_id in implementors {
                        if let Some(itd) =
                            self.check_typedef_id(impl_id, &format!("{ctx}.implementors"))
                        {
                            if matches!(itd.kind, TypeDefKind::Proto { .. }) && !is_arena_safe {
                                self.err(format!(
                                    "{ctx}: non-arena_safe trait lists proto implementor '{}'",
                                    itd.name
                                ));
                            }
                        }
                    }
                }
            }
        }
    }

    fn verify_globals(&mut self) {
        for (idx, g) in self.program.globals.iter().enumerate() {
            let ctx = format!("globals[{idx}]({})", g.name);
            if g.id as usize != idx {
                self.err(format!("{ctx}: id {} does not match index {idx}", g.id));
            }
            if matches!(
                self.check_type_id(g.type_id, &ctx),
                Some(MirType::MultiReturn { .. })
            ) {
                self.err(format!("{ctx}: MultiReturn cannot be a global type"));
            }
            match &g.initializer {
                Some(ConstValue::EnumVariant { def_id, .. }) => {
                    self.check_typedef_id(*def_id, &ctx);
                }
                Some(ConstValue::FuncItem { func_id }) => {
                    self.check_func_id(*func_id, &ctx);
                }
                _ => {}
            }
        }
    }

    fn verify_lvalue(&mut self, lv: &Lvalue, func: &MirFunction, ctx: &str) -> Option<MirType> {
        let mut cur_type = if let Some(gid) = lv.global_id {
            let Some(glob) = self.globals.get(&gid).copied() else {
                self.err(format!("{ctx}: invalid GlobalId @{gid}"));
                return None;
            };
            self.check_type_id(glob.type_id, ctx).cloned()?
        } else {
            let Some(loc) = func.locals.get(lv.local as usize) else {
                self.err(format!("{ctx}: invalid LocalId _{}", lv.local));
                return None;
            };
            self.check_type_id(loc.type_id, ctx).cloned()?
        };

        for proj in &lv.projections {
            match proj {
                Projection::Deref => match cur_type {
                    MirType::Borrow { inner, .. }
                    | MirType::Ref { inner }
                    | MirType::SharedRef { inner }
                    | MirType::WeakRef { inner } => {
                        cur_type = self.check_type_id(inner, ctx).cloned()?;
                    }
                    other => {
                        self.err(format!("{ctx}: Deref applied to non-reference {other:?}"));
                        return None;
                    }
                },
                Projection::Field { index } => match &cur_type {
                    MirType::Struct { def_id } | MirType::Proto { def_id } => {
                        let td = *self.type_defs.get(def_id)?;
                        let (TypeDefKind::Struct { fields, .. }
                        | TypeDefKind::Proto { fields, .. }) = &td.kind
                        else {
                            return None;
                        };
                        let Some(fld) = fields.get(*index as usize) else {
                            self.err(format!(
                                "{ctx}: field index {index} out of range for {}",
                                td.name
                            ));
                            return None;
                        };
                        cur_type = self.check_type_id(fld.type_id, ctx).cloned()?;
                    }
                    MirType::MultiReturn { types } => {
                        let Some(&tid) = types.get(*index as usize) else {
                            self.err(format!("{ctx}: MultiReturn slot {index} out of range"));
                            return None;
                        };
                        cur_type = self.check_type_id(tid, ctx).cloned()?;
                    }
                    other => {
                        self.err(format!(
                            "{ctx}: Field projection on non-aggregate {other:?}"
                        ));
                        return None;
                    }
                },
                Projection::Index { local } => {
                    let Some(idx_loc) = func.locals.get(*local as usize) else {
                        self.err(format!("{ctx}: invalid index LocalId _{local}"));
                        return None;
                    };
                    if !matches!(self.check_type_id(idx_loc.type_id, ctx), Some(MirType::Int)) {
                        self.err(format!(
                            "{ctx}: Index projection local _{local} must be Int"
                        ));
                    }
                    match cur_type {
                        MirType::Array { elem } | MirType::FixedArray { elem, .. } => {
                            cur_type = self.check_type_id(elem, ctx).cloned()?;
                        }
                        other => {
                            self.err(format!("{ctx}: Index projection on non-array {other:?}"));
                            return None;
                        }
                    }
                }
                Projection::UnwrapOptional => match cur_type {
                    MirType::Optional { inner } => {
                        cur_type = self.check_type_id(inner, ctx).cloned()?;
                    }
                    other => {
                        self.err(format!(
                            "{ctx}: UnwrapOptional requires Optional, got {other:?}"
                        ));
                        return None;
                    }
                },
                Projection::TraitVariant { index } => {
                    let MirType::TraitUnion { def_id } = cur_type else {
                        self.err(format!(
                            "{ctx}: TraitVariant requires TraitUnion, got {cur_type:?}"
                        ));
                        return None;
                    };
                    let td = *self.type_defs.get(&def_id)?;
                    let TypeDefKind::Trait { implementors, .. } = &td.kind else {
                        return None;
                    };
                    let Some(&impl_id) = implementors.get(*index as usize) else {
                        self.err(format!(
                            "{ctx}: TraitVariant index {index} out of bounds for {}",
                            td.name
                        ));
                        return None;
                    };
                    cur_type = match self.type_defs.get(&impl_id) {
                        Some(itd) if matches!(itd.kind, TypeDefKind::Proto { .. }) => {
                            MirType::Proto { def_id: impl_id }
                        }
                        _ => MirType::Struct { def_id: impl_id },
                    };
                }
            }
        }
        Some(cur_type)
    }

    fn verify_operand(&mut self, op: &Operand, func: &MirFunction, ctx: &str) {
        match op {
            Operand::Copy { lvalue }
            | Operand::Move { lvalue }
            | Operand::Borrow { lvalue }
            | Operand::BorrowVar { lvalue } => {
                self.verify_lvalue(lvalue, func, ctx);
            }
            Operand::Const { value, type_id } => {
                self.check_type_id(*type_id, ctx);
                match value {
                    ConstValue::EnumVariant { def_id, .. } => {
                        self.check_typedef_id(*def_id, ctx);
                    }
                    ConstValue::FuncItem { func_id } => {
                        self.check_func_id(*func_id, ctx);
                    }
                    _ => {}
                }
            }
        }
    }

    fn verify_rvalue(&mut self, rv: &Rvalue, func: &MirFunction, ctx: &str) {
        match rv {
            Rvalue::Use { operand } | Rvalue::UnaryOp { operand, .. } => {
                self.verify_operand(operand, func, ctx);
            }
            Rvalue::BinaryOp { lhs, rhs, .. } => {
                self.verify_operand(lhs, func, ctx);
                self.verify_operand(rhs, func, ctx);
            }
            Rvalue::Cast {
                operand,
                target_type,
            } => {
                self.verify_operand(operand, func, ctx);
                self.check_type_id(*target_type, ctx);
            }
            Rvalue::Aggregate {
                aggregate_kind,
                fields,
            } => {
                for f in fields {
                    self.verify_operand(f, func, ctx);
                }
                match aggregate_kind {
                    AggregateKind::Struct { def_id } => {
                        self.check_typedef_id(*def_id, ctx);
                    }
                    AggregateKind::Array { elem_type } => {
                        self.check_type_id(*elem_type, ctx);
                    }
                    AggregateKind::FixedArray { elem_type, length } => {
                        self.check_type_id(*elem_type, ctx);
                        if i64::try_from(fields.len()).ok() != Some(*length) {
                            self.err(format!(
                                "{ctx}: FixedArrayAggregate expects {length} elements, got {}",
                                fields.len()
                            ));
                        }
                    }
                    AggregateKind::Map {
                        key_type,
                        value_type,
                    } => {
                        self.check_type_id(*key_type, ctx);
                        self.check_type_id(*value_type, ctx);
                        if fields.len() % 2 != 0 {
                            self.err(format!(
                                "{ctx}: MapAggregate requires even key/value operands"
                            ));
                        }
                    }
                    AggregateKind::Optional { inner_type } => {
                        self.check_type_id(*inner_type, ctx);
                        if fields.len() != 1 {
                            self.err(format!(
                                "{ctx}: OptionalAggregate requires exactly 1 operand"
                            ));
                        }
                    }
                    AggregateKind::MultiReturn => {
                        if fields.len() < 2 {
                            self.err(format!(
                                "{ctx}: MultiReturnAggregate requires >= 2 operands"
                            ));
                        }
                    }
                }
            }
            Rvalue::Tag { lvalue } => {
                if let Some(t) = self.verify_lvalue(lvalue, func, ctx) {
                    if !matches!(t, MirType::Optional { .. } | MirType::TraitUnion { .. }) {
                        self.err(format!(
                            "{ctx}: Tag requires Optional or TraitUnion, got {t:?}"
                        ));
                    }
                }
            }
            Rvalue::CloneProto {
                proto,
                arena,
                overrides,
            } => {
                self.verify_operand(proto, func, ctx);
                if let Some(a) = arena {
                    if let Some(at) = self.verify_lvalue(a, func, ctx) {
                        if !matches!(at, MirType::Arena) {
                            self.err(format!("{ctx}: CloneProto arena must be Arena, got {at:?}"));
                        }
                    }
                }
                for ov in overrides {
                    self.verify_operand(&ov.value, func, ctx);
                }
            }
            Rvalue::ExplicitCopy { lvalue } => {
                self.verify_lvalue(lvalue, func, ctx);
            }
            Rvalue::MakeClosure { func_id, env } => {
                self.check_func_id(*func_id, ctx);
                self.verify_operand(env, func, ctx);
            }
            Rvalue::MakeTraitUnion {
                value,
                trait_def,
                concrete_def,
            }
            | Rvalue::MakeDynamicTrait {
                value,
                trait_def,
                concrete_def,
            } => {
                self.verify_operand(value, func, ctx);
                self.check_typedef_id(*trait_def, ctx);
                self.check_typedef_id(*concrete_def, ctx);
            }
        }
    }

    fn verify_stmt(&mut self, stmt: &Statement, func: &MirFunction, ctx: &str) {
        match stmt {
            Statement::Assign { lvalue, rvalue, .. } => {
                self.verify_lvalue(lvalue, func, ctx);
                self.verify_rvalue(rvalue, func, ctx);
            }
            Statement::StartLocal { local } | Statement::EndLocal { local } => {
                if (*local as usize) >= func.locals.len() {
                    self.err(format!("{ctx}: invalid LocalId _{local}"));
                }
            }
            Statement::Drop { lvalue, flag, .. } => {
                self.verify_lvalue(lvalue, func, ctx);
                if let Some(f) = flag {
                    self.verify_bool_flag(*f, func, ctx);
                }
            }
            Statement::SetDropFlag { flag, .. } => {
                self.verify_bool_flag(*flag, func, ctx);
            }
            Statement::ArenaRegister {
                arena,
                value,
                destructor,
            } => {
                if let Some(at) = self.verify_lvalue(arena, func, ctx) {
                    if !matches!(at, MirType::Arena) {
                        self.err(format!(
                            "{ctx}: ArenaRegister arena must be Arena, got {at:?}"
                        ));
                    }
                }
                self.verify_lvalue(value, func, ctx);
                if let Some(d) = destructor {
                    self.check_func_id(*d, ctx);
                }
            }
            Statement::NoOp => {}
        }
    }

    fn verify_bool_flag(&mut self, flag: u32, func: &MirFunction, ctx: &str) {
        let Some(loc) = func.locals.get(flag as usize) else {
            self.err(format!("{ctx}: invalid drop flag LocalId _{flag}"));
            return;
        };
        if !matches!(self.check_type_id(loc.type_id, ctx), Some(MirType::Bool)) {
            self.err(format!("{ctx}: drop flag _{flag} must have Bool type"));
        }
    }

    fn verify_term(
        &mut self,
        term: &Terminator,
        func: &MirFunction,
        num_blocks: usize,
        ctx: &str,
    ) -> Vec<u32> {
        let check_bb = |bb_id: u32, errs: &mut Vec<String>| -> bool {
            if (bb_id as usize) < num_blocks {
                true
            } else {
                errs.push(format!("{ctx}: invalid BlockId bb{bb_id}"));
                false
            }
        };

        match term {
            Terminator::Goto { target } => {
                if check_bb(*target, &mut self.errors) {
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
                self.verify_operand(value, func, ctx);
                let mut succs = Vec::new();
                let mut seen = HashSet::new();
                for st in targets {
                    if !seen.insert(st.value) {
                        self.err(format!("{ctx}: duplicate switch case value {}", st.value));
                    }
                    if check_bb(st.target, &mut self.errors) {
                        succs.push(st.target);
                    }
                }
                if check_bb(*otherwise, &mut self.errors) {
                    succs.push(*otherwise);
                }
                succs
            }
            Terminator::Call {
                callee,
                args,
                dest,
                next_block,
                ..
            } => {
                match callee {
                    Callee::Direct { func_id } => self.check_func_id(*func_id, ctx),
                    Callee::Indirect { operand } => self.verify_operand(operand, func, ctx),
                    Callee::TraitMethod {
                        trait_def,
                        method_index,
                    } => {
                        if self.options.post_trait_lowering {
                            self.err(format!(
                                "{ctx}: TraitMethod call remains after trait_lowering"
                            ));
                        }
                        if let Some(td) = self.check_typedef_id(*trait_def, ctx) {
                            if let TypeDefKind::Trait { methods, .. } = &td.kind {
                                if (*method_index as usize) >= methods.len() {
                                    self.err(format!(
                                        "{ctx}: trait method index {method_index} out of bounds for {}",
                                        td.name
                                    ));
                                }
                            }
                        }
                    }
                    Callee::Intrinsic { name } => {
                        if !is_known_intrinsic(name) {
                            self.err(format!("{ctx}: unknown intrinsic '{name}'"));
                        }
                    }
                    Callee::ExternC { .. } => {}
                }
                for arg in args {
                    self.verify_operand(arg, func, ctx);
                }
                self.verify_lvalue(dest, func, ctx);
                if check_bb(*next_block, &mut self.errors) {
                    vec![*next_block]
                } else {
                    Vec::new()
                }
            }
            Terminator::Yield { value, resume, .. } => {
                if self.options.post_coroutine_transform {
                    self.err(format!("{ctx}: Yield remains after coroutine_transform"));
                }
                if !matches!(func.kind, FuncKind::Coroutine { .. }) {
                    self.err(format!("{ctx}: Yield only allowed in Coroutine functions"));
                }
                self.verify_operand(value, func, ctx);
                if check_bb(*resume, &mut self.errors) {
                    vec![*resume]
                } else {
                    Vec::new()
                }
            }
            Terminator::Return | Terminator::Panic { .. } | Terminator::Unreachable => Vec::new(),
        }
    }

    fn verify_return_assigned(
        &mut self,
        func: &MirFunction,
        succs: &HashMap<u32, Vec<u32>>,
        ctx: &str,
    ) {
        if matches!(
            self.check_type_id(func.return_type, ctx),
            Some(MirType::Void)
        ) || func.blocks.is_empty()
        {
            return;
        }
        let assigns_zero: HashMap<u32, bool> = func
            .blocks
            .iter()
            .map(|bb| {
                let assigned = bb.statements.iter().any(|s| {
                    matches!(
                        s,
                        Statement::Assign { lvalue, .. }
                            if lvalue.global_id.is_none()
                                && lvalue.local == 0
                                && lvalue.projections.is_empty()
                    )
                }) || matches!(
                    &bb.terminator,
                    Terminator::Call { dest, .. }
                        if dest.global_id.is_none()
                            && dest.local == 0
                            && dest.projections.is_empty()
                );
                (bb.id, assigned)
            })
            .collect();

        let mut in_assigned: HashMap<u32, bool> = HashMap::from([(0, false)]);
        let mut out_assigned: HashMap<u32, bool> = HashMap::new();
        let mut changed = true;
        while changed {
            changed = false;
            for bb in &func.blocks {
                let Some(&in_val) = in_assigned.get(&bb.id) else {
                    continue;
                };
                let out_val = in_val || assigns_zero[&bb.id];
                if out_assigned.get(&bb.id).copied() != Some(out_val) {
                    out_assigned.insert(bb.id, out_val);
                    changed = true;
                }
                if let Some(nexts) = succs.get(&bb.id) {
                    for &nxt in nexts {
                        let prev = in_assigned.get(&nxt).copied();
                        let merged = prev.map_or(out_val, |p| p && out_val);
                        if prev != Some(merged) {
                            in_assigned.insert(nxt, merged);
                            changed = true;
                        }
                    }
                }
            }
        }

        for bb in &func.blocks {
            if let Some(&in_val) = in_assigned.get(&bb.id) {
                if matches!(bb.terminator, Terminator::Return) && !(in_val || assigns_zero[&bb.id])
                {
                    self.err(format!(
                        "{ctx}.bb{}: Return reached without definite assignment to return lvalue _0",
                        bb.id
                    ));
                }
            }
        }
    }

    fn verify_function(&mut self, func: &MirFunction) {
        let ctx = format!("functions[{}]({})", func.id, func.name);
        self.check_type_id(func.return_type, &ctx);
        match func.kind {
            FuncKind::Coroutine {
                yield_type,
                state_def,
            } => {
                self.check_type_id(yield_type, &format!("{ctx}.kind"));
                if let Some(sd) = state_def {
                    self.check_typedef_id(sd, &format!("{ctx}.kind"));
                }
            }
            FuncKind::Destructor { owner } => {
                self.check_typedef_id(owner, &format!("{ctx}.kind"));
            }
            FuncKind::Closure { env_def } => {
                self.check_typedef_id(env_def, &format!("{ctx}.kind"));
            }
            FuncKind::Normal | FuncKind::Test | FuncKind::ExternC { .. } => {}
        }

        for (idx, loc) in func.locals.iter().enumerate() {
            if loc.id as usize != idx {
                self.err(format!("{ctx}: locals[{idx}].id is {}", loc.id));
            }
            self.check_type_id(loc.type_id, &format!("{ctx}._{}", loc.id));
        }
        for &p in &func.params {
            if (p as usize) >= func.locals.len() {
                self.err(format!("{ctx}: invalid param LocalId _{p}"));
            }
        }

        if matches!(func.kind, FuncKind::ExternC { .. }) {
            if !func.blocks.is_empty() {
                self.err(format!(
                    "{ctx}: ExternC function must not have basic blocks"
                ));
            }
            return;
        }

        if func.locals.is_empty() {
            self.err(format!(
                "{ctx}: non-extern function must declare return local _0"
            ));
        } else if func.locals[0].type_id != func.return_type {
            self.err(format!(
                "{ctx}: _0 type {} does not match return_type {}",
                func.locals[0].type_id, func.return_type
            ));
        }

        if func.blocks.is_empty() {
            self.err(format!(
                "{ctx}: non-extern function must have at least entry bb0"
            ));
            return;
        }

        let call_dest_locals: HashSet<u32> = func
            .blocks
            .iter()
            .filter_map(|bb| match &bb.terminator {
                Terminator::Call { dest, .. }
                    if dest.global_id.is_none() && dest.projections.is_empty() =>
                {
                    Some(dest.local)
                }
                _ => None,
            })
            .collect();

        for loc in &func.locals {
            if matches!(
                self.check_type_id(loc.type_id, &format!("{ctx}._{}", loc.id)),
                Some(MirType::MultiReturn { .. })
            ) && loc.id != 0
                && !call_dest_locals.contains(&loc.id)
            {
                self.err(format!(
                    "{ctx}._{}: MultiReturn local is only allowed as _0 or an immediate Call destination",
                    loc.id
                ));
            }
        }

        let mut succs = HashMap::new();
        let num_blocks = func.blocks.len();
        for (idx, bb) in func.blocks.iter().enumerate() {
            if bb.id as usize != idx {
                self.err(format!("{ctx}: blocks[{idx}].id is {}", bb.id));
            }
            let bb_ctx = format!("{ctx}.bb{}", bb.id);
            for (s_idx, stmt) in bb.statements.iter().enumerate() {
                self.verify_stmt(stmt, func, &format!("{bb_ctx}.stmt[{s_idx}]"));
            }
            let bb_succs = self.verify_term(&bb.terminator, func, num_blocks, &bb_ctx);
            succs.insert(bb.id, bb_succs);
        }

        self.verify_return_assigned(func, &succs, &ctx);
    }

    fn verify(mut self) -> Vec<String> {
        self.verify_schema_version();
        self.verify_tables();
        self.verify_types();
        self.verify_type_defs();
        self.verify_globals();
        for func in &self.program.functions {
            self.verify_function(func);
        }
        self.errors
    }
}

/// Verifies `program` and returns all structural invariant violations.
pub fn verify_mir(program: &MirProgram, options: VerifyOptions) -> Vec<String> {
    MirVerifier::new(program, options).verify()
}

/// Returns `Ok(())` if `program` is valid, or `Err(MirVerificationError)`.
pub fn assert_valid_mir(
    program: &MirProgram,
    options: VerifyOptions,
) -> Result<(), MirVerificationError> {
    let errors = verify_mir(program, options);
    if errors.is_empty() {
        Ok(())
    } else {
        Err(MirVerificationError { errors })
    }
}

#[cfg(test)]
#[path = "verifier_test.rs"]
mod tests;
