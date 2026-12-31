use sapphire_mir::{FieldDef, MirProgram, MirType, MirTypeDef, TypeDefKind};

use crate::emitter::StringPool;
use crate::type_desc::TypeDescPool;

fn build_deep_copy_program() -> MirProgram {
    // Type IDs:
    // 0: Int, 1: String, 2: Ref<Int>, 3: Ref<Ref<Int>>
    // 4: Optional<Ref<Int>>, 5: Array<Ref<Int>>, 6: Map<String, Ref<Int>>
    // 7: FixedArray<Ref<Int>; 2>, 8: FixedArray<Ref<Int>; 0>, 9: Struct(0)
    MirProgram {
        types: vec![
            MirType::Int,
            MirType::String,
            MirType::Ref { inner: 0 },
            MirType::Ref { inner: 2 },
            MirType::Optional { inner: 2 },
            MirType::Array { elem: 2 },
            MirType::Map { key: 1, value: 2 },
            MirType::FixedArray { elem: 2, length: 2 },
            MirType::FixedArray { elem: 2, length: 0 },
            MirType::Struct { def_id: 0 },
        ],
        type_defs: vec![MirTypeDef {
            id: 0,
            name: "DeepBox".to_string(),
            kind: TypeDefKind::Struct {
                fields: vec![
                    FieldDef {
                        name: "n".to_string(),
                        type_id: 0,
                        mutable: false,
                    },
                    FieldDef {
                        name: "s".to_string(),
                        type_id: 1,
                        mutable: false,
                    },
                    FieldDef {
                        name: "nested_ref".to_string(),
                        type_id: 3,
                        mutable: false,
                    },
                    FieldDef {
                        name: "opt_ref".to_string(),
                        type_id: 4,
                        mutable: false,
                    },
                    FieldDef {
                        name: "arr_ref".to_string(),
                        type_id: 5,
                        mutable: false,
                    },
                    FieldDef {
                        name: "map_ref".to_string(),
                        type_id: 6,
                        mutable: false,
                    },
                    FieldDef {
                        name: "fixed_ref".to_string(),
                        type_id: 7,
                        mutable: false,
                    },
                    FieldDef {
                        name: "empty_fixed".to_string(),
                        type_id: 8,
                        mutable: false,
                    },
                ],
                destructor: None,
                copy_hook: None,
                has_diamond_destructor: false,
                parent_destructors: Vec::new(),
                traits: Vec::new(),
            },
        }],
        ..Default::default()
    }
}

#[test]
fn emits_deep_copy_thunks_for_struct_refs_optionals_and_collections() {
    let program = build_deep_copy_program();
    let mut pool = TypeDescPool::default();
    let mut strings = StringPool::new();

    let sym = pool
        .intern_deep_copy_elem_thunk(&program, 9, &mut strings)
        .expect("emit deep copy thunk");
    assert_eq!(sym, "@sp.copy_elem_9");
    // Re-interning hits the thunk cache without duplicating IR.
    let cached = pool
        .intern_deep_copy_elem_thunk(&program, 9, &mut strings)
        .expect("cached thunk");
    assert_eq!(cached, sym);

    let mut ir = String::new();
    pool.emit_definitions(&mut ir);
    assert!(ir.contains("@sp_ref_deep_copy"));
    assert!(ir.contains("@sp_ref_copy"));
    assert!(ir.contains("@sp_array_deep_copy"));
    assert!(ir.contains("@sp_map_deep_copy"));
    assert!(ir.contains("getelementptr inbounds"));
    assert!(ir.contains("DeepBox"));
    assert!(ir.contains("zeroinitializer"));
    assert!(ir.contains("icmp slt i64"));
}
