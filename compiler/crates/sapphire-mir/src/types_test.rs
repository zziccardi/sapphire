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
