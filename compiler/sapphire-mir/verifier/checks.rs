//! Strict type-compatibility verification helpers mirroring
//! `sapphire/mir/verifier_checks.py`.

use super::MirVerifier;
use crate::ir::{AggregateKind, BinOp, Callee, FuncKind, UnOp};
use crate::types::{ConstValue, FuncId, MirType, TypeDefId, TypeDefKind, TypeId};

/// Resolved type of an operand (preserving borrow mutability for `Borrow`/`BorrowVar`).
#[derive(Debug, Clone)]
pub(super) enum ResolvedType {
    Concrete(MirType),
    Borrowed { inner: MirType, mutable: bool },
}

pub(super) const fn is_valid_map_key_type(mir_type: &MirType) -> bool {
    matches!(
        mir_type,
        MirType::String | MirType::Int | MirType::Enum { .. }
    )
}

const fn is_none_const_target(typ: &MirType) -> bool {
    matches!(
        typ,
        MirType::Optional { .. }
            | MirType::Arena
            | MirType::Proto { .. }
            | MirType::Array { .. }
            | MirType::Map { .. }
            | MirType::Ref { .. }
            | MirType::SharedRef { .. }
            | MirType::WeakRef { .. }
            | MirType::Function { .. }
            | MirType::Coroutine { .. }
            | MirType::TraitUnion { .. }
            | MirType::DynamicTrait { .. }
            | MirType::Struct { .. }
            | MirType::FixedArray { .. }
    )
}

impl<'a> MirVerifier<'a> {
    pub(super) fn type_at(&self, type_id: TypeId) -> Option<&'a MirType> {
        self.program.types.get(type_id as usize)
    }

    fn is_string_backed_enum(&self, def_id: TypeDefId) -> bool {
        matches!(
            self.type_defs.get(&def_id).map(|type_def| &type_def.kind),
            Some(TypeDefKind::Enum {
                is_string_backed: true,
                ..
            })
        )
    }

    fn type_ids_match(&self, actual_id: TypeId, expected_id: TypeId, depth: usize) -> bool {
        match (self.type_at(actual_id), self.type_at(expected_id)) {
            (Some(actual_type), Some(expected_type)) => {
                self.mir_types_match(actual_type, expected_type, depth + 1)
            }
            _ => false,
        }
    }

    pub(super) fn resolved_matches_mir(&self, actual: &ResolvedType, expected: &MirType) -> bool {
        match actual {
            ResolvedType::Concrete(mir) => self.mir_types_match(mir, expected, 0),
            ResolvedType::Borrowed { inner, mutable } => {
                let MirType::Borrow {
                    inner: expected_inner,
                    mutable: expected_mut,
                } = expected
                else {
                    return false;
                };
                if *expected_mut && !*mutable {
                    return false;
                }
                self.type_at(*expected_inner)
                    .is_some_and(|expected_type| self.mir_types_match(inner, expected_type, 1))
            }
        }
    }

    pub(super) fn mir_types_match(
        &self,
        actual: &MirType,
        expected: &MirType,
        depth: usize,
    ) -> bool {
        // Bound recursion on malformed cyclic type tables (which `verify_types`
        // reports separately) so type comparison never stack-overflows.
        if depth > 64 {
            return true;
        }
        match (actual, expected) {
            (
                MirType::Borrow {
                    inner: actual_inner,
                    mutable: actual_mut,
                },
                MirType::Borrow {
                    inner: expected_inner,
                    mutable: expected_mut,
                },
            ) => {
                (!*expected_mut || *actual_mut)
                    && self.type_ids_match(*actual_inner, *expected_inner, depth)
            }
            (MirType::Int, MirType::Int)
            | (MirType::Float, MirType::Float)
            | (MirType::Bool, MirType::Bool)
            | (MirType::Void, MirType::Void)
            | (MirType::String, MirType::String)
            | (MirType::Arena, MirType::Arena)
            | (MirType::Range, MirType::Range) => true,
            (MirType::Struct { def_id: a }, MirType::Struct { def_id: e })
            | (MirType::Proto { def_id: a }, MirType::Proto { def_id: e })
            | (MirType::Enum { def_id: a }, MirType::Enum { def_id: e })
            | (MirType::TraitUnion { def_id: a }, MirType::TraitUnion { def_id: e })
            | (MirType::DynamicTrait { def_id: a }, MirType::DynamicTrait { def_id: e }) => a == e,
            (MirType::Optional { inner: a }, MirType::Optional { inner: e })
            | (MirType::Ref { inner: a }, MirType::Ref { inner: e })
            | (MirType::SharedRef { inner: a }, MirType::SharedRef { inner: e })
            | (MirType::WeakRef { inner: a }, MirType::WeakRef { inner: e })
            | (MirType::Array { elem: a }, MirType::Array { elem: e })
            | (
                MirType::Coroutine { yield_type: a, .. },
                MirType::Coroutine { yield_type: e, .. },
            ) => self.type_ids_match(*a, *e, depth),
            (
                MirType::FixedArray {
                    elem: ae,
                    length: al,
                },
                MirType::FixedArray {
                    elem: ee,
                    length: el,
                },
            ) => al == el && self.type_ids_match(*ae, *ee, depth),
            (MirType::Map { key: ak, value: av }, MirType::Map { key: ek, value: ev }) => {
                self.type_ids_match(*ak, *ek, depth) && self.type_ids_match(*av, *ev, depth)
            }
            (MirType::MultiReturn { types: a }, MirType::MultiReturn { types: e }) => {
                a.len() == e.len()
                    && a.iter()
                        .zip(e.iter())
                        .all(|(&x, &y)| self.type_ids_match(x, y, depth))
            }
            (
                MirType::Function {
                    params: ap,
                    return_type: ar,
                },
                MirType::Function {
                    params: ep,
                    return_type: er,
                },
            ) => {
                ap.len() == ep.len()
                    && self.type_ids_match(*ar, *er, depth)
                    && ap
                        .iter()
                        .zip(ep.iter())
                        .all(|(&x, &y)| self.type_ids_match(x, y, depth))
            }
            _ => false,
        }
    }

    fn verify_enum_variant_const(
        &mut self,
        def_id: TypeDefId,
        variant: &str,
        typ: &MirType,
        context: &str,
    ) {
        let td = self.check_typedef_id(def_id, context);
        if !matches!(typ, MirType::Enum { def_id: d } if *d == def_id) {
            self.record_error(format!(
                "{context}: EnumVariantConst def {def_id} does not match {typ:?}"
            ));
            return;
        }
        if let Some(td) = td {
            if let TypeDefKind::Enum { variants, .. } = &td.kind {
                if !variants.iter().any(|v| v.name == variant) {
                    self.record_error(format!(
                        "{context}: unknown variant {variant:?} for enum {}",
                        td.name
                    ));
                }
            }
        }
    }

    pub(super) fn verify_const_matches_type(
        &mut self,
        value: &ConstValue,
        mir_type: Option<&MirType>,
        context: &str,
    ) {
        if let ConstValue::Float { value: f } = value {
            if !f.is_finite() {
                self.record_error(format!(
                    "{context}: non-finite FloatConst {f:?} is prohibited"
                ));
            }
        }
        let Some(typ) = mir_type else {
            return;
        };
        match value {
            ConstValue::Int { .. } if !matches!(typ, MirType::Int) => {
                self.record_error(format!("{context}: IntConst requires Int, got {typ:?}"));
            }
            ConstValue::Float { .. } if !matches!(typ, MirType::Float) => {
                self.record_error(format!("{context}: FloatConst requires Float, got {typ:?}"));
            }
            ConstValue::Bool { .. } if !matches!(typ, MirType::Bool) => {
                self.record_error(format!("{context}: BoolConst requires Bool, got {typ:?}"));
            }
            ConstValue::String { .. } if !matches!(typ, MirType::String) => {
                self.record_error(format!(
                    "{context}: StringConst requires String, got {typ:?}"
                ));
            }
            ConstValue::Void if !matches!(typ, MirType::Void) => {
                self.record_error(format!("{context}: VoidConst requires Void, got {typ:?}"));
            }
            ConstValue::None if !is_none_const_target(typ) => {
                self.record_error(format!(
                    "{context}: NoneConst requires Optional/handle, got {typ:?}"
                ));
            }
            ConstValue::EnumVariant { def_id, variant } => {
                self.verify_enum_variant_const(*def_id, variant, typ, context);
            }
            ConstValue::FuncItem { func_id } => {
                self.check_func_id(*func_id, context);
                if !matches!(typ, MirType::Function { .. }) {
                    self.record_error(format!(
                        "{context}: FuncItemConst requires Function type, got {typ:?}"
                    ));
                }
            }
            _ => {}
        }
    }

    pub(super) fn verify_binary_op_types(
        &mut self,
        op: BinOp,
        lhs: Option<&ResolvedType>,
        rhs: Option<&ResolvedType>,
        context: &str,
    ) -> Option<ResolvedType> {
        let (Some(lt), Some(rt)) = (lhs, rhs) else {
            return None;
        };
        let (ResolvedType::Concrete(lm), ResolvedType::Concrete(rm)) = (lt, rt) else {
            self.record_error(format!(
                "{context}: BinaryOp {op:?} cannot operate on borrowed operands"
            ));
            return None;
        };
        if !self.mir_types_match(lm, rm, 0) {
            self.record_error(format!(
                "{context}: BinaryOp {op:?} operand type mismatch ({lm:?} vs {rm:?})"
            ));
            return None;
        }
        match op {
            BinOp::Add | BinOp::Sub | BinOp::Mul | BinOp::Div | BinOp::Rem => {
                if !matches!(lm, MirType::Int | MirType::Float) {
                    self.record_error(format!(
                        "{context}: BinaryOp {op:?} requires Int or Float, got {lm:?}"
                    ));
                    return None;
                }
                Some(ResolvedType::Concrete(lm.clone()))
            }
            BinOp::Lt | BinOp::Le | BinOp::Gt | BinOp::Ge => {
                if !matches!(lm, MirType::Int | MirType::Float) {
                    self.record_error(format!(
                        "{context}: BinaryOp {op:?} requires Int or Float, got {lm:?}"
                    ));
                    return None;
                }
                Some(ResolvedType::Concrete(MirType::Bool))
            }
            BinOp::Eq | BinOp::Ne => {
                if !matches!(
                    lm,
                    MirType::Int
                        | MirType::Float
                        | MirType::Bool
                        | MirType::Enum { .. }
                        | MirType::Proto { .. }
                        | MirType::Ref { .. }
                        | MirType::SharedRef { .. }
                        | MirType::WeakRef { .. }
                ) {
                    self.record_error(format!(
                        "{context}: BinaryOp {op:?} unsupported operand type {lm:?}"
                    ));
                    return None;
                }
                Some(ResolvedType::Concrete(MirType::Bool))
            }
        }
    }

    pub(super) fn verify_unary_op_types(
        &mut self,
        op: UnOp,
        operand: Option<&ResolvedType>,
        context: &str,
    ) -> Option<ResolvedType> {
        let op_t = operand?;
        let ResolvedType::Concrete(mir) = op_t else {
            self.record_error(format!(
                "{context}: UnaryOp {op:?} cannot operate on borrowed operand"
            ));
            return None;
        };
        match op {
            UnOp::Neg => {
                if !matches!(mir, MirType::Int | MirType::Float) {
                    self.record_error(format!(
                        "{context}: UnaryOp Neg requires Int or Float, got {mir:?}"
                    ));
                    return None;
                }
                Some(ResolvedType::Concrete(mir.clone()))
            }
            UnOp::Not => {
                if !matches!(mir, MirType::Bool) {
                    self.record_error(format!("{context}: UnaryOp Not requires Bool, got {mir:?}"));
                    return None;
                }
                Some(ResolvedType::Concrete(MirType::Bool))
            }
        }
    }

    pub(super) fn verify_cast_types(
        &mut self,
        src: Option<&ResolvedType>,
        target_tid: TypeId,
        context: &str,
    ) -> Option<ResolvedType> {
        let tgt = self.check_type_id(target_tid, context).cloned()?;
        let Some(src_t) = src else {
            return Some(ResolvedType::Concrete(tgt));
        };
        let ResolvedType::Concrete(sm) = src_t else {
            self.record_error(format!(
                "{context}: Cast cannot operate on borrowed operand"
            ));
            return Some(ResolvedType::Concrete(tgt));
        };
        let ok = match (sm, &tgt) {
            (MirType::Int, MirType::Enum { def_id })
            | (MirType::Enum { def_id }, MirType::Int | MirType::Float) => {
                !self.is_string_backed_enum(*def_id)
            }
            (
                MirType::Int | MirType::Bool,
                MirType::Int | MirType::Float | MirType::Bool | MirType::String,
            )
            | (MirType::Float, MirType::Int | MirType::Float | MirType::String)
            | (MirType::String | MirType::Enum { .. }, MirType::String) => true,
            _ => false,
        };
        if !ok {
            self.record_error(format!(
                "{context}: unsupported Cast from {sm:?} to {tgt:?}"
            ));
        }
        Some(ResolvedType::Concrete(tgt))
    }

    pub(super) fn verify_aggregate_types(
        &mut self,
        aggregate_kind: &AggregateKind,
        field_types: &[Option<ResolvedType>],
        dest_t: Option<&MirType>,
        context: &str,
    ) -> Option<ResolvedType> {
        match aggregate_kind {
            AggregateKind::Struct { def_id } => {
                self.verify_struct_agg(*def_id, field_types, context)
            }
            AggregateKind::Array { elem_type } => {
                if let Some(et) = self.check_type_id(*elem_type, context) {
                    for (idx, ft) in field_types.iter().enumerate() {
                        if let Some(ft) = ft {
                            if !self.resolved_matches_mir(ft, et) {
                                self.record_error(format!(
                                    "{context}: ArrayAggregate elem {idx} mismatch ({ft:?} vs {et:?})"
                                ));
                            }
                        }
                    }
                }
                Some(ResolvedType::Concrete(MirType::Array { elem: *elem_type }))
            }
            AggregateKind::FixedArray { elem_type, length } => {
                let et = self.check_type_id(*elem_type, context);
                if i64::try_from(field_types.len()).ok() != Some(*length) {
                    self.record_error(format!(
                        "{context}: FixedArrayAggregate expects {length} elements, got {}",
                        field_types.len()
                    ));
                }
                if let Some(et) = et {
                    for (idx, ft) in field_types.iter().enumerate() {
                        if let Some(ft) = ft {
                            if !self.resolved_matches_mir(ft, et) {
                                self.record_error(format!(
                                    "{context}: FixedArrayAggregate elem {idx} mismatch ({ft:?} vs {et:?})"
                                ));
                            }
                        }
                    }
                }
                Some(ResolvedType::Concrete(MirType::FixedArray {
                    elem: *elem_type,
                    length: *length,
                }))
            }
            AggregateKind::Map {
                key_type,
                value_type,
            } => Some(self.verify_map_agg(*key_type, *value_type, field_types, context)),
            AggregateKind::Optional { inner_type } => {
                let it = self.check_type_id(*inner_type, context);
                if field_types.len() != 1 {
                    self.record_error(format!(
                        "{context}: OptionalAggregate requires exactly 1 operand"
                    ));
                } else if let (Some(it), Some(ft)) = (it, field_types[0].as_ref()) {
                    if !self.resolved_matches_mir(ft, it) {
                        self.record_error(format!(
                            "{context}: OptionalAggregate operand mismatch ({ft:?} vs {it:?})"
                        ));
                    }
                }
                Some(ResolvedType::Concrete(MirType::Optional {
                    inner: *inner_type,
                }))
            }
            AggregateKind::MultiReturn => {
                self.verify_multireturn_agg(field_types, dest_t, context);
                None
            }
        }
    }

    fn verify_struct_agg(
        &mut self,
        def_id: TypeDefId,
        field_types: &[Option<ResolvedType>],
        context: &str,
    ) -> Option<ResolvedType> {
        let td = self.check_typedef_id(def_id, context)?;
        let (is_proto, fields) = match &td.kind {
            TypeDefKind::Struct { fields, .. } => (false, fields.as_slice()),
            TypeDefKind::Proto { fields, .. } => (true, fields.as_slice()),
            _ => {
                self.record_error(format!(
                    "{context}: StructAggregate references non-struct def {def_id}"
                ));
                return None;
            }
        };
        let name = td.name.as_str();
        if field_types.len() == fields.len() {
            for (idx, (ft, fdef)) in field_types.iter().zip(fields.iter()).enumerate() {
                if let (Some(ft), Some(et)) = (ft.as_ref(), self.type_at(fdef.type_id)) {
                    if !self.resolved_matches_mir(ft, et) {
                        self.record_error(format!(
                            "{context}: StructAggregate {name}.{} (field {idx}) type mismatch ({ft:?} vs {et:?})",
                            fdef.name
                        ));
                    }
                }
            }
        } else {
            self.record_error(format!(
                "{context}: StructAggregate {name} expects {} fields, got {}",
                fields.len(),
                field_types.len()
            ));
        }
        Some(ResolvedType::Concrete(if is_proto {
            MirType::Proto { def_id }
        } else {
            MirType::Struct { def_id }
        }))
    }

    fn verify_map_agg(
        &mut self,
        key_type: TypeId,
        value_type: TypeId,
        field_types: &[Option<ResolvedType>],
        context: &str,
    ) -> ResolvedType {
        let kt = self.check_type_id(key_type, context);
        let vt = self.check_type_id(value_type, context);
        if let Some(kt) = kt {
            if !is_valid_map_key_type(kt) {
                self.record_error(format!(
                    "{context}: MapAggregate key must be String, Int, or Enum"
                ));
            }
        }
        if field_types.len().is_multiple_of(2) {
            for idx in (0..field_types.len()).step_by(2) {
                if let (Some(kt), Some(kf)) = (kt, field_types[idx].as_ref()) {
                    if !self.resolved_matches_mir(kf, kt) {
                        self.record_error(format!(
                            "{context}: MapAggregate key {} mismatch",
                            idx / 2
                        ));
                    }
                }
                if let (Some(vt), Some(vf)) = (vt, field_types[idx + 1].as_ref()) {
                    if !self.resolved_matches_mir(vf, vt) {
                        self.record_error(format!(
                            "{context}: MapAggregate value {} mismatch",
                            idx / 2
                        ));
                    }
                }
            }
        } else {
            self.record_error(format!(
                "{context}: MapAggregate requires even key/value operands"
            ));
        }
        ResolvedType::Concrete(MirType::Map {
            key: key_type,
            value: value_type,
        })
    }

    fn verify_multireturn_agg(
        &mut self,
        field_types: &[Option<ResolvedType>],
        dest_t: Option<&MirType>,
        context: &str,
    ) {
        if field_types.len() < 2 {
            self.record_error(format!(
                "{context}: MultiReturnAggregate requires >= 2 operands"
            ));
            return;
        }
        let Some(MirType::MultiReturn { types }) = dest_t else {
            return;
        };
        if field_types.len() != types.len() {
            self.record_error(format!(
                "{context}: MultiReturnAggregate has {} slots, dest expects {}",
                field_types.len(),
                types.len()
            ));
            return;
        }
        for (idx, (ft, &stid)) in field_types.iter().zip(types.iter()).enumerate() {
            if let (Some(ft), Some(st)) = (ft.as_ref(), self.type_at(stid)) {
                if !self.resolved_matches_mir(ft, st) {
                    self.record_error(format!(
                        "{context}: MultiReturnAggregate slot {idx} mismatch"
                    ));
                }
            }
        }
    }

    pub(super) fn verify_make_closure_types(
        &mut self,
        func_id: FuncId,
        env_t: Option<&ResolvedType>,
        dest_t: Option<&MirType>,
        context: &str,
    ) {
        self.check_func_id(func_id, context);
        if let Some(cfn) = self.funcs.get(&func_id).copied() {
            match cfn.kind {
                FuncKind::Closure { env_def } => {
                    if let Some(et) = env_t {
                        if !self.resolved_matches_mir(et, &MirType::Struct { def_id: env_def }) {
                            self.record_error(format!(
                                "{context}: MakeClosure env type {et:?} does not match env_def {env_def}"
                            ));
                        }
                    }
                }
                _ => self.record_error(format!(
                    "{context}: MakeClosure func {func_id} is not a ClosureFunc"
                )),
            }
        }
        if let Some(dt) = dest_t {
            if !matches!(dt, MirType::Function { .. }) {
                self.record_error(format!(
                    "{context}: MakeClosure dest must be Function, got {dt:?}"
                ));
            }
        }
    }

    pub(super) fn verify_make_trait_types(
        &mut self,
        val_t: Option<&ResolvedType>,
        trait_def: TypeDefId,
        concrete_def: TypeDefId,
        is_dynamic: bool,
        context: &str,
    ) -> ResolvedType {
        let td = self.check_typedef_id(trait_def, context);
        let cd = self.check_typedef_id(concrete_def, context);
        if let Some(td) = td {
            match &td.kind {
                TypeDefKind::Trait { implementors, .. } => {
                    if !is_dynamic && !implementors.contains(&concrete_def) {
                        self.record_error(format!(
                            "{context}: concrete_def {concrete_def} is not an implementor of {}",
                            td.name
                        ));
                    }
                }
                _ => self.record_error(format!("{context}: trait_def {trait_def} is not a Trait")),
            }
        }
        if let Some(cd) = cd {
            let expected = match cd.kind {
                TypeDefKind::Proto { .. } => Some(MirType::Proto {
                    def_id: concrete_def,
                }),
                TypeDefKind::Struct { .. } => Some(MirType::Struct {
                    def_id: concrete_def,
                }),
                _ => None,
            };
            match expected {
                None => self.record_error(format!(
                    "{context}: concrete_def {concrete_def} is not Struct/Proto"
                )),
                Some(exp) => {
                    if let Some(vt) = val_t {
                        if !self.resolved_matches_mir(vt, &exp) {
                            self.record_error(format!(
                                "{context}: MakeTrait value {vt:?} does not match {exp:?}"
                            ));
                        }
                    }
                }
            }
        }
        ResolvedType::Concrete(if is_dynamic {
            MirType::DynamicTrait { def_id: trait_def }
        } else {
            MirType::TraitUnion { def_id: trait_def }
        })
    }

    pub(super) fn verify_clone_proto_types(
        &mut self,
        proto_t: Option<&ResolvedType>,
        overrides: &[(u32, Option<ResolvedType>)],
        context: &str,
    ) -> Option<ResolvedType> {
        let inner = match proto_t? {
            ResolvedType::Borrowed { inner, .. } => inner.clone(),
            ResolvedType::Concrete(MirType::Borrow { inner, .. }) => self.type_at(*inner)?.clone(),
            ResolvedType::Concrete(m) => m.clone(),
        };
        let MirType::Proto { def_id } = inner else {
            self.record_error(format!(
                "{context}: CloneProto operand must be Proto, got {proto_t:?}"
            ));
            return None;
        };
        if let Some(td) = self.type_defs.get(&def_id).copied() {
            if let TypeDefKind::Proto { fields, .. } = &td.kind {
                for (fidx, ov_t) in overrides {
                    let Some(fdef) = fields.get(*fidx as usize) else {
                        self.record_error(format!(
                            "{context}: CloneProto override field {fidx} out of range for {}",
                            td.name
                        ));
                        continue;
                    };
                    if let (Some(override_type), Some(field_type)) =
                        (ov_t.as_ref(), self.type_at(fdef.type_id))
                    {
                        if !self.resolved_matches_mir(override_type, field_type) {
                            self.record_error(format!(
                                "{context}: CloneProto override field {fidx} mismatch ({override_type:?} vs {field_type:?})"
                            ));
                        }
                    }
                }
            }
        }
        Some(ResolvedType::Concrete(inner))
    }

    pub(super) fn verify_call_types(
        &mut self,
        callee: &Callee,
        callee_t: Option<&ResolvedType>,
        arg_types: &[Option<ResolvedType>],
        dest_t: Option<&MirType>,
        context: &str,
    ) {
        match callee {
            Callee::Direct { func_id } => {
                self.verify_direct_call_types(*func_id, arg_types, dest_t, context);
            }
            Callee::Indirect { .. } => {
                self.verify_indirect_call_types(callee_t, arg_types, dest_t, context);
            }
            Callee::TraitMethod {
                trait_def,
                method_index,
            } => {
                self.verify_trait_call_types(*trait_def, *method_index, arg_types, dest_t, context);
            }
            Callee::Intrinsic { name } => {
                self.verify_intrinsic_call_arity(name, arg_types.len(), context);
            }
            Callee::ExternC { .. } => {}
        }
    }

    fn verify_intrinsic_call_arity(&mut self, name: &str, arg_count: usize, context: &str) {
        let Some((min_args, max_args)) = crate::types::intrinsic_arity_range(name) else {
            return;
        };
        if arg_count < min_args || arg_count > max_args {
            if min_args == max_args {
                self.record_error(format!(
                    "{context}: Intrinsic '{name}' expects {min_args} arg(s), got {arg_count}"
                ));
            } else if max_args == usize::MAX {
                self.record_error(format!(
                    "{context}: Intrinsic '{name}' expects at least {min_args} arg(s), got {arg_count}"
                ));
            } else {
                self.record_error(format!(
                    "{context}: Intrinsic '{name}' expects {min_args}..={max_args} args, got {arg_count}"
                ));
            }
        } else if name == "Map.init" && !arg_count.is_multiple_of(2) {
            self.record_error(format!(
                "{context}: Intrinsic 'Map.init' expects an even number of key/value args, got {arg_count}"
            ));
        }
    }

    fn verify_direct_call_types(
        &mut self,
        func_id: FuncId,
        arg_types: &[Option<ResolvedType>],
        dest_t: Option<&MirType>,
        context: &str,
    ) {
        let Some(callee_func) = self.funcs.get(&func_id).copied() else {
            return;
        };
        if arg_types.len() == callee_func.params.len() {
            for (idx, (arg_type, &param_id)) in
                arg_types.iter().zip(callee_func.params.iter()).enumerate()
            {
                if let (Some(actual_arg), Some(local)) =
                    (arg_type.as_ref(), callee_func.locals.get(param_id as usize))
                {
                    if let Some(param_type) = self.type_at(local.type_id) {
                        if !self.resolved_matches_mir(actual_arg, param_type) {
                            self.record_error(format!(
                                "{context}: Direct call to {:?} arg {idx} type mismatch ({actual_arg:?} vs {param_type:?})",
                                callee_func.name
                            ));
                        }
                    }
                }
            }
        } else {
            self.record_error(format!(
                "{context}: Direct call to {:?} expects {} args, got {}",
                callee_func.name,
                callee_func.params.len(),
                arg_types.len()
            ));
        }
        if let (Some(dest_type), Some(return_type)) =
            (dest_t, self.type_at(callee_func.return_type))
        {
            if !self.mir_types_match(return_type, dest_type, 0) {
                self.record_error(format!(
                    "{context}: Direct call to {:?} dest type mismatch ({dest_type:?} vs {return_type:?})",
                    callee_func.name
                ));
            }
        }
    }

    fn verify_indirect_call_types(
        &mut self,
        callee_t: Option<&ResolvedType>,
        arg_types: &[Option<ResolvedType>],
        dest_t: Option<&MirType>,
        context: &str,
    ) {
        let Some(callee_type) = callee_t else {
            return;
        };
        let fn_sig = match callee_type {
            ResolvedType::Concrete(MirType::Function {
                params,
                return_type,
            })
            | ResolvedType::Borrowed {
                inner:
                    MirType::Function {
                        params,
                        return_type,
                    },
                ..
            } => Some((params.clone(), *return_type)),
            ResolvedType::Concrete(MirType::Borrow { inner, .. }) => match self.type_at(*inner) {
                Some(MirType::Function {
                    params,
                    return_type,
                }) => Some((params.clone(), *return_type)),
                _ => None,
            },
            _ => None,
        };
        let Some((params, ret_type_id)) = fn_sig else {
            self.record_error(format!(
                "{context}: Indirect callee must be Function, got {callee_type:?}"
            ));
            return;
        };
        if arg_types.len() == params.len() {
            for (idx, (arg_type, &param_type_id)) in arg_types.iter().zip(params.iter()).enumerate()
            {
                if let (Some(actual_arg), Some(param_type)) =
                    (arg_type.as_ref(), self.type_at(param_type_id))
                {
                    if !self.resolved_matches_mir(actual_arg, param_type) {
                        self.record_error(format!(
                            "{context}: Indirect call arg {idx} type mismatch ({actual_arg:?} vs {param_type:?})"
                        ));
                    }
                }
            }
        } else {
            self.record_error(format!(
                "{context}: Indirect call expects {} args, got {}",
                params.len(),
                arg_types.len()
            ));
        }
        if let (Some(dest_type), Some(return_type)) = (dest_t, self.type_at(ret_type_id)) {
            if !self.mir_types_match(return_type, dest_type, 0) {
                self.record_error(format!(
                    "{context}: Indirect call dest type mismatch ({dest_type:?} vs {return_type:?})"
                ));
            }
        }
    }

    fn verify_trait_call_types(
        &mut self,
        trait_def: TypeDefId,
        method_index: u32,
        arg_types: &[Option<ResolvedType>],
        dest_t: Option<&MirType>,
        context: &str,
    ) {
        let Some(type_def) = self.type_defs.get(&trait_def).copied() else {
            return;
        };
        let TypeDefKind::Trait { methods, .. } = &type_def.kind else {
            return;
        };
        let Some(sig) = methods.get(method_index as usize) else {
            return;
        };
        // Every `TraitMethod` call passes the `TraitUnion` receiver as `args[0]`
        // so `trait_lowering` can switch on `__tag`, even for `static func`
        // methods where the concrete target omits `self`.
        let expected_args = sig.params.len() + 1;
        if arg_types.len() != expected_args {
            self.record_error(format!(
                "{context}: TraitMethod {}.{} expects {expected_args} args, got {}",
                type_def.name,
                sig.name,
                arg_types.len()
            ));
        }
        if let (Some(dest_type), Some(return_type)) = (dest_t, self.type_at(sig.return_type)) {
            if !self.mir_types_match(return_type, dest_type, 0) {
                self.record_error(format!(
                    "{context}: TraitMethod {}.{} dest type mismatch ({dest_type:?} vs {return_type:?})",
                    type_def.name, sig.name
                ));
            }
        }
    }
}
