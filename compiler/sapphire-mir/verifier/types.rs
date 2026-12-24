//! Type-table, type-definition, and module-global verification rules.

use super::MirVerifier;
use crate::types::{
    ConstValue, FieldDef, FuncId, MirType, TraitImplEntry, TraitMethodSig, TypeDefId, TypeDefKind,
    TypeId,
};

const MAX_TYPE_DEPTH: usize = 128;
const MAX_TYPE_DAG_NODES: usize = 4096;

impl MirVerifier<'_> {
    pub(super) fn verify_types(&mut self) {
        for (index, mir_type) in self.program.types.iter().enumerate() {
            let context = format!("types[{index}]");
            self.verify_single_type(mir_type, &context);
        }
        self.verify_type_cycles_and_depth();
    }

    fn verify_type_cycles_and_depth(&mut self) {
        let mut color = vec![0_u8; self.program.types.len()];
        for idx in 0..self.program.types.len() {
            let Some(tid) = u32::try_from(idx).ok() else {
                break;
            };
            if color[idx] == 0 {
                let mut budget = MAX_TYPE_DAG_NODES;
                self.dfs_type_acyclic(tid, 0, &mut color, &mut budget);
            }
        }
    }

    fn dfs_type_acyclic(
        &mut self,
        tid: TypeId,
        depth: usize,
        color: &mut [u8],
        budget: &mut usize,
    ) {
        let Some(idx) = usize::try_from(tid).ok() else {
            return;
        };
        if idx >= self.program.types.len() {
            return;
        }
        if depth > MAX_TYPE_DEPTH {
            self.record_error(format!(
                "types[{tid}]: type nesting depth exceeds limit ({MAX_TYPE_DEPTH})"
            ));
            return;
        }
        if *budget == 0 {
            self.record_error(format!(
                "types[{tid}]: type expansion exceeds DAG node limit ({MAX_TYPE_DAG_NODES})"
            ));
            return;
        }
        *budget -= 1;
        if color[idx] == 1 {
            self.record_error(format!("types[{tid}]: cyclic MirType definition"));
            return;
        }
        if color[idx] == 2 && depth == 0 {
            return;
        }
        color[idx] = 1;
        let children = type_children(&self.program.types[idx]);
        for child in children {
            self.dfs_type_acyclic(child, depth + 1, color, budget);
        }
        color[idx] = 2;
    }

    fn verify_non_multireturn_inner(&mut self, inner: TypeId, label: &str, context: &str) {
        if matches!(
            self.check_type_id(inner, context),
            Some(MirType::MultiReturn { .. })
        ) {
            self.record_error(format!("{context}: MultiReturn cannot appear in {label}"));
        }
    }

    fn verify_single_type(&mut self, mir_type: &MirType, context: &str) {
        match mir_type {
            MirType::Optional { inner }
            | MirType::WeakRef { inner }
            | MirType::Borrow { inner, .. } => {
                self.verify_non_multireturn_inner(*inner, "Optional/WeakRef/Borrow", context);
            }
            MirType::MultiReturn { types } => self.verify_multireturn_type(types, context),
            MirType::Function {
                params,
                return_type,
            } => self.verify_function_type(params, *return_type, context),
            MirType::Struct { def_id } => self.verify_typed_def_ref(
                *def_id,
                "StructType",
                "Struct",
                |kind| matches!(kind, TypeDefKind::Struct { .. }),
                context,
            ),
            MirType::Proto { def_id } => self.verify_typed_def_ref(
                *def_id,
                "ProtoType",
                "Proto",
                |kind| matches!(kind, TypeDefKind::Proto { .. }),
                context,
            ),
            MirType::Enum { def_id } => self.verify_typed_def_ref(
                *def_id,
                "EnumType",
                "Enum",
                |kind| matches!(kind, TypeDefKind::Enum { .. }),
                context,
            ),
            MirType::Array { elem } => self.verify_array_elem(*elem, context),
            MirType::FixedArray { elem, length } => {
                self.verify_array_elem(*elem, context);
                if *length < 0 {
                    self.record_error(format!("{context}: FixedArray length must be non-negative"));
                }
            }
            MirType::Map { key, value } => self.verify_map_type(*key, *value, context),
            MirType::Coroutine { yield_type, .. } => {
                if self.options.post_coroutine_transform {
                    self.record_error(format!(
                        "{context}: Coroutine type remains after coroutine_transform"
                    ));
                }
                self.verify_non_multireturn_inner(*yield_type, "Coroutine yield type", context);
            }
            MirType::Ref { inner } | MirType::SharedRef { inner } => {
                self.verify_ref_target(*inner, context);
            }
            MirType::TraitUnion { def_id } => {
                if self.options.post_trait_lowering {
                    self.record_error(format!(
                        "{context}: TraitUnion remains after trait_lowering"
                    ));
                }
                self.verify_typed_def_ref(
                    *def_id,
                    "TraitUnion",
                    "Trait",
                    |kind| matches!(kind, TypeDefKind::Trait { .. }),
                    context,
                );
            }
            MirType::DynamicTrait { def_id } => self.verify_typed_def_ref(
                *def_id,
                "DynamicTrait",
                "Trait",
                |kind| matches!(kind, TypeDefKind::Trait { .. }),
                context,
            ),
            MirType::Int
            | MirType::Float
            | MirType::Bool
            | MirType::Void
            | MirType::String
            | MirType::Arena
            | MirType::Range => {}
        }
    }

    fn verify_function_type(&mut self, params: &[TypeId], return_type: TypeId, context: &str) {
        for &param_type in params {
            if matches!(
                self.check_type_id(param_type, context),
                Some(MirType::MultiReturn { .. })
            ) {
                self.record_error(format!("{context}: MultiReturn cannot be a parameter type"));
            }
        }
        self.check_type_id(return_type, context);
    }

    fn verify_map_type(&mut self, key: TypeId, value: TypeId, context: &str) {
        let key_type = self.check_type_id(key, context).cloned();
        let value_type = self.check_type_id(value, context).cloned();
        if matches!(key_type, Some(MirType::MultiReturn { .. }))
            || matches!(value_type, Some(MirType::MultiReturn { .. }))
        {
            self.record_error(format!("{context}: MultiReturn cannot appear in Map type"));
        } else if let Some(kt) = key_type {
            if !super::checks::is_valid_map_key_type(&kt) {
                self.record_error(format!(
                    "{context}: Map key must be String, Int, or Enum, got {kt:?}"
                ));
            }
        }
    }

    fn verify_multireturn_type(&mut self, member_types: &[TypeId], context: &str) {
        if member_types.len() < 2 {
            self.record_error(format!("{context}: MultiReturn must have at least 2 types"));
        }
        for &member_type_id in member_types {
            if matches!(
                self.check_type_id(member_type_id, context),
                Some(MirType::MultiReturn { .. })
            ) {
                self.record_error(format!("{context}: nested MultiReturn is prohibited"));
            }
        }
    }

    fn verify_array_elem(&mut self, elem: TypeId, context: &str) {
        if matches!(
            self.check_type_id(elem, context),
            Some(MirType::MultiReturn { .. })
        ) {
            self.record_error(format!("{context}: MultiReturn cannot be an array element"));
        }
    }

    fn verify_typed_def_ref(
        &mut self,
        def_id: TypeDefId,
        type_label: &str,
        expected_def_kind: &str,
        matches_kind: fn(&TypeDefKind) -> bool,
        context: &str,
    ) {
        let Some(type_def) = self.check_typedef_id(def_id, context) else {
            return;
        };
        if !matches_kind(&type_def.kind) {
            self.record_error(format!(
                "{context}: {type_label} references non-{expected_def_kind} def {def_id}"
            ));
        }
    }

    fn verify_ref_target(&mut self, inner: TypeId, context: &str) {
        // Heap boxes (`Ref`/`SharedRef`) may outlive any lexical `Arena`, so
        // arena-allocated `Proto` handles and `arena_safe` traits (including
        // transitively inside containers/structs/optionals) are forbidden.
        if matches!(
            self.check_type_id(inner, context),
            Some(MirType::MultiReturn { .. })
        ) {
            self.record_error(format!(
                "{context}: MultiReturn cannot be boxed in Ref/SharedRef"
            ));
            return;
        }
        let mut visiting = std::collections::HashSet::new();
        self.verify_ref_target_recursive(inner, context, &mut visiting);
    }

    fn verify_ref_target_recursive(
        &mut self,
        tid: TypeId,
        context: &str,
        visiting: &mut std::collections::HashSet<TypeId>,
    ) {
        if !visiting.insert(tid) {
            return;
        }
        let Some(mir_type) = self.program.types.get(tid as usize).cloned() else {
            return;
        };
        match mir_type {
            MirType::Proto { .. } => {
                self.record_error(format!("{context}: Proto cannot be boxed in Ref/SharedRef"));
            }
            MirType::TraitUnion { def_id } | MirType::DynamicTrait { def_id } => {
                if let Some(type_def) = self.type_defs.get(&def_id) {
                    if let TypeDefKind::Trait {
                        is_arena_safe: true,
                        ..
                    } = type_def.kind
                    {
                        self.record_error(format!(
                            "{context}: arena_safe trait '{}' cannot be boxed in Ref/SharedRef",
                            type_def.name
                        ));
                    }
                }
            }
            MirType::Optional { inner }
            | MirType::Array { elem: inner }
            | MirType::FixedArray { elem: inner, .. }
            | MirType::WeakRef { inner }
            | MirType::Ref { inner }
            | MirType::SharedRef { inner } => {
                self.verify_ref_target_recursive(inner, context, visiting);
            }
            MirType::Map { key, value } => {
                self.verify_ref_target_recursive(key, context, visiting);
                self.verify_ref_target_recursive(value, context, visiting);
            }
            MirType::Struct { def_id } => {
                if let Some(type_def) = self.type_defs.get(&def_id).copied() {
                    if let TypeDefKind::Struct { fields, .. } = &type_def.kind {
                        for field in fields {
                            self.verify_ref_target_recursive(field.type_id, context, visiting);
                        }
                    }
                }
            }
            _ => {}
        }
    }

    pub(super) fn verify_type_defs(&mut self) {
        for type_def in &self.program.type_defs {
            let context = format!("type_defs[{}]({})", type_def.id, type_def.name);
            match &type_def.kind {
                TypeDefKind::Struct {
                    fields,
                    destructor,
                    copy_hook,
                    parent_destructors,
                    traits,
                    ..
                } => self.verify_struct_def(
                    fields,
                    *destructor,
                    *copy_hook,
                    parent_destructors,
                    traits,
                    &context,
                ),
                TypeDefKind::Proto {
                    fields,
                    parent,
                    destructor,
                    traits,
                } => self.verify_proto_def(fields, *parent, *destructor, traits, &context),
                TypeDefKind::Enum {
                    is_string_backed,
                    variants,
                } => {
                    for variant in variants {
                        if *is_string_backed && !matches!(variant.value, ConstValue::String { .. })
                        {
                            self.record_error(format!(
                                "{context}.{}: string-backed enum variant must have StringConst",
                                variant.name
                            ));
                        } else if !*is_string_backed
                            && !matches!(variant.value, ConstValue::Int { .. })
                        {
                            self.record_error(format!(
                                "{context}.{}: int-backed enum variant must have IntConst",
                                variant.name
                            ));
                        }
                    }
                }
                TypeDefKind::Trait {
                    is_arena_safe,
                    methods,
                    implementors,
                } => self.verify_trait_def(*is_arena_safe, methods, implementors, &context),
            }
        }
        self.verify_struct_and_proto_cycles();
    }

    fn verify_struct_and_proto_cycles(&mut self) {
        let mut struct_color: std::collections::HashMap<TypeDefId, u8> =
            std::collections::HashMap::new();
        for type_def in &self.program.type_defs {
            if matches!(type_def.kind, TypeDefKind::Struct { .. })
                && !struct_color.contains_key(&type_def.id)
            {
                self.dfs_struct_by_value_cycle(type_def.id, &mut struct_color);
            }
            if matches!(type_def.kind, TypeDefKind::Proto { .. }) {
                self.check_proto_parent_cycle(type_def.id);
            }
        }
    }

    fn dfs_struct_by_value_cycle(
        &mut self,
        def_id: TypeDefId,
        color: &mut std::collections::HashMap<TypeDefId, u8>,
    ) {
        match color.get(&def_id).copied() {
            Some(1) => {
                self.record_error(format!(
                    "type_defs[{def_id}]: cyclic by-value Struct layout"
                ));
                return;
            }
            Some(2) => return,
            _ => {}
        }
        color.insert(def_id, 1);
        let field_tids: Vec<TypeId> = self
            .type_defs
            .get(&def_id)
            .and_then(|td| match &td.kind {
                TypeDefKind::Struct { fields, .. } => {
                    Some(fields.iter().map(|f| f.type_id).collect())
                }
                _ => None,
            })
            .unwrap_or_default();
        for tid in field_tids {
            let mut visited_types = std::collections::HashSet::new();
            let mut inline_structs = Vec::new();
            collect_inline_struct_defs(
                &self.program.types,
                tid,
                &mut visited_types,
                &mut inline_structs,
            );
            for child_def in inline_structs {
                self.dfs_struct_by_value_cycle(child_def, color);
            }
        }
        color.insert(def_id, 2);
    }

    fn check_proto_parent_cycle(&mut self, start_id: TypeDefId) {
        let mut seen = std::collections::HashSet::new();
        let mut cur = Some(start_id);
        while let Some(id) = cur {
            if !seen.insert(id) {
                self.record_error(format!(
                    "type_defs[{start_id}]: cyclic Proto parent chain involving {id}"
                ));
                return;
            }
            cur = self.type_defs.get(&id).and_then(|td| match td.kind {
                TypeDefKind::Proto { parent, .. } => parent,
                _ => None,
            });
        }
    }

    fn verify_struct_def(
        &mut self,
        fields: &[FieldDef],
        destructor: Option<FuncId>,
        copy_hook: Option<FuncId>,
        parent_destructors: &[FuncId],
        traits: &[TraitImplEntry],
        context: &str,
    ) {
        for field in fields {
            if matches!(
                self.check_type_id(field.type_id, &format!("{context}.{}", field.name)),
                Some(MirType::MultiReturn { .. })
            ) {
                self.record_error(format!(
                    "{context}.{}: MultiReturn cannot be a struct field",
                    field.name
                ));
            }
        }
        if let Some(dtor_id) = destructor {
            self.check_func_id(dtor_id, &format!("{context}.destructor"));
        }
        if let Some(copy_id) = copy_hook {
            self.check_func_id(copy_id, &format!("{context}.copy_hook"));
        }
        for &parent_dtor in parent_destructors {
            self.check_func_id(parent_dtor, &format!("{context}.parent_destructors"));
        }
        for trait_entry in traits {
            self.check_typedef_id(trait_entry.trait_def, &format!("{context}.traits"));
            for &method_id in &trait_entry.methods {
                self.check_func_id(method_id, &format!("{context}.traits"));
            }
        }
    }

    fn verify_proto_def(
        &mut self,
        fields: &[FieldDef],
        parent: Option<TypeDefId>,
        destructor: Option<FuncId>,
        traits: &[TraitImplEntry],
        context: &str,
    ) {
        for field in fields {
            if matches!(
                self.check_type_id(field.type_id, &format!("{context}.{}", field.name)),
                Some(MirType::MultiReturn { .. })
            ) {
                self.record_error(format!(
                    "{context}.{}: MultiReturn cannot be a proto field",
                    field.name
                ));
            }
        }
        if let Some(parent_id) = parent {
            if let Some(parent_def) = self.check_typedef_id(parent_id, &format!("{context}.parent"))
            {
                if !matches!(parent_def.kind, TypeDefKind::Proto { .. }) {
                    self.record_error(format!(
                        "{context}: proto parent {parent_id} is not a Proto"
                    ));
                }
            }
        }
        if let Some(dtor_id) = destructor {
            self.check_func_id(dtor_id, &format!("{context}.destructor"));
        }
        for trait_entry in traits {
            self.verify_proto_trait_impl(trait_entry, context);
        }
    }

    fn verify_proto_trait_impl(&mut self, trait_entry: &TraitImplEntry, context: &str) {
        if let Some(trait_def) =
            self.check_typedef_id(trait_entry.trait_def, &format!("{context}.traits"))
        {
            // Non-`arena_safe` traits can be stored inside heap boxes; allowing a
            // `proto` to implement one would let an arena handle escape its arena.
            if let TypeDefKind::Trait {
                is_arena_safe: false,
                ..
            } = trait_def.kind
            {
                self.record_error(format!(
                    "{context}: proto implements non-arena_safe trait '{}'",
                    trait_def.name
                ));
            }
        }
        for &method_id in &trait_entry.methods {
            self.check_func_id(method_id, &format!("{context}.traits"));
        }
    }

    fn verify_trait_def(
        &mut self,
        is_arena_safe: bool,
        methods: &[TraitMethodSig],
        implementors: &[TypeDefId],
        context: &str,
    ) {
        for method in methods {
            let method_context = format!("{context}.{}", method.name);
            for &param_type in &method.params {
                self.check_type_id(param_type, &method_context);
            }
            self.check_type_id(method.return_type, &method_context);
        }
        for &impl_id in implementors {
            let Some(impl_def) = self.check_typedef_id(impl_id, &format!("{context}.implementors"))
            else {
                continue;
            };
            if matches!(impl_def.kind, TypeDefKind::Proto { .. }) && !is_arena_safe {
                self.record_error(format!(
                    "{context}: non-arena_safe trait lists proto implementor '{}'",
                    impl_def.name
                ));
            }
        }
    }

    pub(super) fn verify_globals(&mut self) {
        for (index, global) in self.program.globals.iter().enumerate() {
            let context = format!("globals[{index}]({})", global.name);
            if global.id as usize != index {
                self.record_error(format!(
                    "{context}: id {} does not match index {index}",
                    global.id
                ));
            }
            let global_type = self.check_type_id(global.type_id, &context).cloned();
            if matches!(global_type, Some(MirType::MultiReturn { .. })) {
                self.record_error(format!("{context}: MultiReturn cannot be a global type"));
            }
            if let Some(init) = &global.initializer {
                self.verify_const_matches_type(init, global_type.as_ref(), &context);
            }
        }
    }
}

fn type_children(mir_type: &MirType) -> Vec<TypeId> {
    match mir_type {
        MirType::Optional { inner }
        | MirType::Array { elem: inner }
        | MirType::FixedArray { elem: inner, .. }
        | MirType::Ref { inner }
        | MirType::SharedRef { inner }
        | MirType::WeakRef { inner }
        | MirType::Borrow { inner, .. }
        | MirType::Coroutine {
            yield_type: inner, ..
        } => vec![*inner],
        MirType::Map { key, value } => vec![*key, *value],
        MirType::MultiReturn { types } => types.clone(),
        MirType::Function {
            params,
            return_type,
        } => {
            let mut out = Vec::with_capacity(params.len() + 1);
            out.extend_from_slice(params);
            out.push(*return_type);
            out
        }
        _ => Vec::new(),
    }
}

fn collect_inline_struct_defs(
    types: &[MirType],
    tid: TypeId,
    visited: &mut std::collections::HashSet<TypeId>,
    out: &mut Vec<TypeDefId>,
) {
    if !visited.insert(tid) {
        return;
    }
    match types.get(tid as usize) {
        Some(MirType::Struct { def_id }) => out.push(*def_id),
        Some(MirType::Optional { inner } | MirType::FixedArray { elem: inner, .. }) => {
            collect_inline_struct_defs(types, *inner, visited, out);
        }
        _ => {}
    }
}
