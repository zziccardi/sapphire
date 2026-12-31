use sapphire_mir::{EnumVariantDef, FieldDef, MirType, MirTypeDef, Projection, TypeDefKind};

use super::{resolve_trait_variant_mir, step_projection_type};

fn sample_type_defs() -> Vec<MirTypeDef> {
    vec![
        MirTypeDef {
            id: 0,
            name: "Point".to_string(),
            kind: TypeDefKind::Struct {
                fields: vec![FieldDef {
                    name: "x".to_string(),
                    type_id: 0,
                    mutable: true,
                }],
                destructor: None,
                copy_hook: None,
                has_diamond_destructor: false,
                parent_destructors: Vec::new(),
                traits: Vec::new(),
            },
        },
        MirTypeDef {
            id: 1,
            name: "Enemy".to_string(),
            kind: TypeDefKind::Proto {
                fields: vec![FieldDef {
                    name: "hp".to_string(),
                    type_id: 0,
                    mutable: true,
                }],
                parent: None,
                destructor: None,
                traits: Vec::new(),
            },
        },
        MirTypeDef {
            id: 2,
            name: "Actor".to_string(),
            kind: TypeDefKind::Trait {
                is_arena_safe: true,
                methods: Vec::new(),
                implementors: vec![0, 1],
            },
        },
        MirTypeDef {
            id: 3,
            name: "Color".to_string(),
            kind: TypeDefKind::Enum {
                is_string_backed: false,
                variants: Vec::<EnumVariantDef>::new(),
            },
        },
    ]
}

#[test]
fn resolve_trait_variant_distinguishes_struct_proto_and_invalid() {
    let defs = sample_type_defs();
    assert_eq!(
        resolve_trait_variant_mir(&defs, 2, 0),
        Some(MirType::Struct { def_id: 0 })
    );
    assert_eq!(
        resolve_trait_variant_mir(&defs, 2, 1),
        Some(MirType::Proto { def_id: 1 })
    );
    assert_eq!(resolve_trait_variant_mir(&defs, 2, 2), None);
    assert_eq!(resolve_trait_variant_mir(&defs, 0, 0), None);
}

#[test]
fn step_projection_type_covers_multi_return_trait_variant_and_fallbacks() {
    let defs = sample_type_defs();
    let types = vec![
        MirType::Int,                               // 0
        MirType::Struct { def_id: 0 },              // 1
        MirType::Proto { def_id: 1 },               // 2
        MirType::TraitUnion { def_id: 2 },          // 3
        MirType::MultiReturn { types: vec![0, 1] }, // 4
        MirType::Struct { def_id: 3 },              // 5 (mismatched enum def)
    ];

    assert_eq!(
        step_projection_type(&types, &defs, 4, &Projection::Field { index: 1 }),
        Some(1)
    );
    assert_eq!(
        step_projection_type(&types, &defs, 3, &Projection::TraitVariant { index: 0 }),
        Some(1)
    );
    assert_eq!(
        step_projection_type(&types, &defs, 3, &Projection::TraitVariant { index: 1 }),
        Some(2)
    );
    assert_eq!(
        step_projection_type(&types, &defs, 5, &Projection::Field { index: 0 }),
        None
    );
    assert_eq!(
        step_projection_type(&types, &defs, 0, &Projection::Deref),
        None
    );
}
