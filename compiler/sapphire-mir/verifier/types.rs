//! Type-table, type-definition, and module-global verification rules.

use super::MirVerifier;
use crate::types::{
    ConstValue, FieldDef, FuncId, MirType, TraitImplEntry, TraitMethodSig, TypeDefId, TypeDefKind,
    TypeId,
};

impl MirVerifier<'_> {
    pub(super) fn verify_types(&mut self) {
        for (index, mir_type) in self.program.types.iter().enumerate() {
            let context = format!("types[{index}]");
            self.verify_single_type(mir_type, &context);
        }
    }

    fn verify_single_type(&mut self, mir_type: &MirType, context: &str) {
        match mir_type {
            MirType::Optional { inner }
            | MirType::WeakRef { inner }
            | MirType::Borrow { inner, .. } => {
                self.check_type_id(*inner, context);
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
                self.check_type_id(*yield_type, context);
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
        let key_type = self.check_type_id(key, context);
        let value_type = self.check_type_id(value, context);
        if matches!(key_type, Some(MirType::MultiReturn { .. }))
            || matches!(value_type, Some(MirType::MultiReturn { .. }))
        {
            self.record_error(format!("{context}: MultiReturn cannot appear in Map type"));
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
        // arena-allocated `Proto` handles and `arena_safe` traits (which can
        // hold a `Proto` variant) are forbidden inside heap smart references.
        match self.check_type_id(inner, context) {
            Some(MirType::MultiReturn { .. }) => {
                self.record_error(format!(
                    "{context}: MultiReturn cannot be boxed in Ref/SharedRef"
                ));
            }
            Some(MirType::Proto { .. }) => {
                self.record_error(format!("{context}: Proto cannot be boxed in Ref/SharedRef"));
            }
            Some(MirType::TraitUnion { def_id }) => {
                let Some(type_def) = self.type_defs.get(def_id) else {
                    return;
                };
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
                TypeDefKind::Enum { .. } => {}
                TypeDefKind::Trait {
                    is_arena_safe,
                    methods,
                    implementors,
                } => self.verify_trait_def(*is_arena_safe, methods, implementors, &context),
            }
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
            if matches!(
                self.check_type_id(global.type_id, &context),
                Some(MirType::MultiReturn { .. })
            ) {
                self.record_error(format!("{context}: MultiReturn cannot be a global type"));
            }
            match &global.initializer {
                Some(ConstValue::EnumVariant { def_id, .. }) => {
                    self.check_typedef_id(*def_id, &context);
                }
                Some(ConstValue::FuncItem { func_id }) => {
                    self.check_func_id(*func_id, &context);
                }
                _ => {}
            }
        }
    }
}
