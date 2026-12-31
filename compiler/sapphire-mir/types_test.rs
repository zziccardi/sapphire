use super::*;

#[test]
fn known_intrinsics_use_init_naming() {
    for name in [
        "Array.init",
        "Array.from_fixed",
        "Map.init",
        "ArenaInit",
        "RefInit",
        "SharedRefInit",
        "ProtoGetParent",
        "String.eq",
        "StdMath.sqrt",
    ] {
        assert!(is_known_intrinsic(name), "expected {name} to be known");
    }
    assert!(!is_known_intrinsic("RefNew"));
    assert!(!is_known_intrinsic("SharedRefNew"));
    assert!(!is_known_intrinsic("ArenaNew"));
}

#[test]
fn intrinsic_arities_match_known_intrinsics() {
    let arity_names: Vec<&str> = INTRINSIC_ARITIES.iter().map(|&(name, _, _)| name).collect();
    assert_eq!(arity_names.as_slice(), KNOWN_INTRINSICS);
    for &(name, min_args, max_args) in INTRINSIC_ARITIES {
        assert!(min_args <= max_args, "invalid arity range for {name}");
        assert_eq!(intrinsic_arity_range(name), Some((min_args, max_args)));
    }
    assert_eq!(intrinsic_arity_range("Unknown.intrinsic"), None);
}

#[test]
fn mir_type_json_uses_kind_tag() {
    let ty = MirType::Borrow {
        inner: 3,
        mutable: true,
    };
    let json = serde_json::to_string(&ty).expect("serialize MirType");
    assert!(json.contains("\"kind\":\"Borrow\""));
    let restored: MirType = serde_json::from_str(&json).expect("deserialize MirType");
    assert_eq!(restored, ty);
}

#[test]
fn lvalue_as_local_distinguishes_locals_from_globals() {
    let bare = crate::Lvalue::local(7);
    assert_eq!(bare.as_local(), Some(7));

    let projected = crate::Lvalue {
        local: 7,
        global_id: None,
        projections: vec![crate::Projection::Deref],
    };
    assert_eq!(projected.as_local(), Some(7));

    let global = crate::Lvalue::global(1);
    assert_eq!(global.as_local(), None);
}
