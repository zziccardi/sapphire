//! MIR type system, constant values, type definitions, and intrinsic registry.

use serde::{Deserialize, Serialize};

/// Dense zero-based index into `MirProgram::types`.
pub type TypeId = u32;
/// Dense zero-based index into `MirProgram::type_defs`.
pub type TypeDefId = u32;
/// Dense zero-based index into `MirProgram::functions`.
pub type FuncId = u32;
/// Dense zero-based index into `MirProgram::globals`.
pub type GlobalId = u32;
/// Dense zero-based index into `MirFunction::locals`.
pub type LocalId = u32;
/// Dense zero-based index into `MirFunction::blocks`.
pub type BlockId = u32;

/// Built-in compiler, runtime, and standard-library intrinsic allowlist.
pub const KNOWN_INTRINSICS: &[&str] = &[
    // Global
    "Assert",
    "FormatValue",
    "StringConcat",
    "Print",
    // String
    "String.eq",
    "String.cmp",
    "String.size",
    "String.empty",
    "String.contains",
    "String.starts_with",
    "String.ends_with",
    "String.find",
    "String.slice",
    "String.split",
    "String.strip",
    "String.upper",
    "String.lower",
    "String.to_int",
    "String.to_float",
    "String.to_bool",
    "String.from",
    // Array
    "Array.init",
    "Array.from_fixed",
    "Array.size",
    "Array.empty",
    "Array.push",
    "Array.pop",
    "Array.get",
    "Array.get_checked",
    "Array.elem_ptr",
    "Array.elem_ptr_mut",
    "Array.get_ptr_mut",
    "Array.set",
    "Array.insert",
    "Array.remove",
    "Array.clear",
    "Array.contains",
    "Array.first",
    "Array.last",
    "Array.swap",
    "Array.slice",
    "Array.reverse",
    "Array.sort",
    "Array.sort_by",
    "Array.join",
    "Array.eq",
    "Array.map",
    "Array.filter",
    "Array.reduce",
    // Map
    "Map.init",
    "Map.size",
    "Map.empty",
    "Map.get",
    "Map.get_checked",
    "Map.elem_ptr_mut",
    "Map.get_ptr_mut",
    "Map.get_or_insert",
    "Map.insert",
    "Map.remove",
    "Map.clear",
    "Map.contains",
    "Map.keys",
    "Map.values",
    "Map.ensure_unique",
    "Map.iter_next_index",
    "Map.entry_key",
    "Map.entry_val",
    "Map.entry_val_ptr",
    "Map.entry_val_ptr_mut",
    "Map.eq",
    // Memory / smart refs / arena / proto
    "ArenaInit",
    "ArenaReset",
    "RefInit",
    "SharedRefInit",
    "SharedRefShare",
    "SharedRefDowngrade",
    "WeakRefUpgrade",
    "ProtoAlloc",
    "ProtoFieldPtr",
    "ProtoFieldPtrMut",
    "ProtoGetField",
    "ProtoSetField",
    "ProtoGetParent",
    // Coroutines
    "Coroutine.step",
    "Coroutine.is_done",
    "Coroutine.reset",
    // Optionals
    "Optional.extract",
    // First-class Range values
    "Range.init",
    "Range.start",
    "Range.stop",
    "Range.step",
    // Standard library
    "StdMath.abs",
    "StdMath.min",
    "StdMath.max",
    "StdMath.safe_div",
    "StdMath.floor",
    "StdMath.ceil",
    "StdMath.sqrt",
    "StdMath.pow",
    "StdMath.log",
    "StdFs.read_file",
    "StdFs.write_file",
    "StdFs.exists",
    "StdFs.remove",
    "StdOs.args",
    "StdOs.get_env",
    "StdOs.set_env",
    "StdOs.exit",
    "StdTime.now",
    "StdTime.sleep",
    "StdUtf8.size",
    "StdUtf8.offset",
    "StdUtf8.sub",
    "StdTesting.fail",
    "StdTesting.expect_fail",
];

/// Inclusive `(name, min_args, max_args)` arity table for every registered
/// Sapphire MIR intrinsic. Kept in 1:1 parity with `KNOWN_INTRINSICS` and
/// Python's `sapphire.mir.schema.INTRINSIC_ARITY_RANGES`.
pub const INTRINSIC_ARITIES: &[(&str, usize, usize)] = &[
    // Global
    ("Assert", 1, 2),
    ("FormatValue", 1, 1),
    ("StringConcat", 2, 2),
    ("Print", 1, 1),
    // String
    ("String.eq", 2, 2),
    ("String.cmp", 2, 2),
    ("String.size", 1, 1),
    ("String.empty", 1, 1),
    ("String.contains", 2, 2),
    ("String.starts_with", 2, 2),
    ("String.ends_with", 2, 2),
    ("String.find", 4, 4),
    ("String.slice", 3, 3),
    ("String.split", 2, 2),
    ("String.strip", 2, 2),
    ("String.upper", 1, 1),
    ("String.lower", 1, 1),
    ("String.to_int", 2, 2),
    ("String.to_float", 1, 1),
    ("String.to_bool", 1, 1),
    ("String.from", 1, 1),
    // Array
    ("Array.init", 0, usize::MAX),
    ("Array.from_fixed", 1, 1),
    ("Array.size", 1, 1),
    ("Array.empty", 1, 1),
    ("Array.push", 2, 2),
    ("Array.pop", 1, 1),
    ("Array.get", 2, 2),
    ("Array.get_checked", 2, 2),
    ("Array.elem_ptr", 2, 2),
    ("Array.elem_ptr_mut", 2, 2),
    ("Array.get_ptr_mut", 2, 2),
    ("Array.set", 3, 3),
    ("Array.insert", 3, 3),
    ("Array.remove", 2, 2),
    ("Array.clear", 1, 1),
    ("Array.contains", 2, 2),
    ("Array.first", 1, 1),
    ("Array.last", 1, 1),
    ("Array.swap", 3, 3),
    ("Array.slice", 3, 3),
    ("Array.reverse", 2, 2),
    ("Array.sort", 3, 3),
    ("Array.sort_by", 4, 4),
    ("Array.join", 2, 2),
    ("Array.eq", 2, 2),
    ("Array.map", 2, 2),
    ("Array.filter", 2, 2),
    ("Array.reduce", 3, 3),
    // Map
    ("Map.init", 0, usize::MAX),
    ("Map.size", 1, 1),
    ("Map.empty", 1, 1),
    ("Map.get", 2, 2),
    ("Map.get_checked", 2, 2),
    ("Map.elem_ptr_mut", 2, 2),
    ("Map.get_ptr_mut", 2, 2),
    ("Map.get_or_insert", 3, 3),
    ("Map.insert", 3, 3),
    ("Map.remove", 2, 2),
    ("Map.clear", 1, 1),
    ("Map.contains", 2, 2),
    ("Map.keys", 1, 1),
    ("Map.values", 1, 1),
    ("Map.ensure_unique", 1, 1),
    ("Map.iter_next_index", 2, 2),
    ("Map.entry_key", 2, 2),
    ("Map.entry_val", 2, 2),
    ("Map.entry_val_ptr", 2, 2),
    ("Map.entry_val_ptr_mut", 2, 2),
    ("Map.eq", 2, 2),
    // Memory / smart refs / arena / proto
    ("ArenaInit", 0, 0),
    ("ArenaReset", 1, 1),
    ("RefInit", 1, 1),
    ("SharedRefInit", 1, 1),
    ("SharedRefShare", 1, 1),
    ("SharedRefDowngrade", 1, 1),
    ("WeakRefUpgrade", 1, 1),
    ("ProtoAlloc", 1, usize::MAX),
    ("ProtoFieldPtr", 2, 2),
    ("ProtoFieldPtrMut", 2, 2),
    ("ProtoGetField", 2, 2),
    ("ProtoSetField", 3, 3),
    ("ProtoGetParent", 1, 1),
    // Coroutines
    ("Coroutine.step", 1, 1),
    ("Coroutine.is_done", 1, 1),
    ("Coroutine.reset", 1, 1),
    // Optionals
    ("Optional.extract", 1, 1),
    // First-class Range values
    ("Range.init", 3, 3),
    ("Range.start", 1, 1),
    ("Range.stop", 1, 1),
    ("Range.step", 1, 1),
    // Standard library
    ("StdMath.abs", 1, 1),
    ("StdMath.min", 2, 2),
    ("StdMath.max", 2, 2),
    ("StdMath.safe_div", 2, 2),
    ("StdMath.floor", 1, 1),
    ("StdMath.ceil", 1, 1),
    ("StdMath.sqrt", 1, 1),
    ("StdMath.pow", 2, 2),
    ("StdMath.log", 2, 2),
    ("StdFs.read_file", 1, 1),
    ("StdFs.write_file", 2, 2),
    ("StdFs.exists", 1, 1),
    ("StdFs.remove", 1, 1),
    ("StdOs.args", 0, 0),
    ("StdOs.get_env", 1, 1),
    ("StdOs.set_env", 2, 2),
    ("StdOs.exit", 1, 1),
    ("StdTime.now", 0, 0),
    ("StdTime.sleep", 1, 1),
    ("StdUtf8.size", 1, 1),
    ("StdUtf8.offset", 3, 3),
    ("StdUtf8.sub", 3, 3),
    ("StdTesting.fail", 1, 1),
    ("StdTesting.expect_fail", 1, 1),
];

/// Returns the inclusive `(min_args, max_args)` arity range for a registered
/// Sapphire MIR intrinsic, or `None` if `name` is unknown.
#[must_use]
pub fn intrinsic_arity_range(name: &str) -> Option<(usize, usize)> {
    INTRINSIC_ARITIES
        .iter()
        .find_map(|&(entry, min, max)| (entry == name).then_some((min, max)))
}

/// Returns `true` if `name` is a registered Sapphire MIR intrinsic.
#[must_use]
pub fn is_known_intrinsic(name: &str) -> bool {
    intrinsic_arity_range(name).is_some()
}

/// Concrete monomorphized type in Sapphire MIR.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "kind")]
pub enum MirType {
    /// 64-bit signed integer (`int`).
    Int,
    /// 64-bit IEEE-754 floating-point number (`float`).
    Float,
    /// Boolean scalar (`bool`).
    Bool,
    /// Zero-sized void type (`void`).
    Void,
    /// Immutable UTF-8 string handle (`String`).
    String,
    /// Optional wrapper (`T?`).
    Optional { inner: TypeId },
    /// Multi-return pack (`T1, T2`), restricted to `_0` and call destinations.
    MultiReturn { types: Vec<TypeId> },
    /// First-class function or closure (`(Args...) -> Ret`).
    Function {
        params: Vec<TypeId>,
        return_type: TypeId,
    },
    /// Inline value struct referencing a `Struct` type definition.
    Struct { def_id: TypeDefId },
    /// Arena-backed prototype handle referencing a `Proto` type definition.
    Proto { def_id: TypeDefId },
    /// Nominal integer-backed or string-backed enum.
    Enum { def_id: TypeDefId },
    /// Dynamic `CoW` array (`[T]`).
    Array { elem: TypeId },
    /// Fixed-size inline array (`[T; N]`).
    FixedArray { elem: TypeId, length: i64 },
    /// Dynamic `CoW` map (`[K: V]`).
    Map { key: TypeId, value: TypeId },
    /// Lexical bump-allocating memory arena (`Arena`).
    Arena,
    /// Integer range (`Range`).
    Range,
    /// Stackless coroutine frame (`Coroutine<T>`).
    Coroutine {
        coroutine_id: u32,
        yield_type: TypeId,
    },
    /// Unique heap box (`Ref<T>`).
    Ref { inner: TypeId },
    /// Non-atomic shared heap reference (`SharedRef<T>`).
    SharedRef { inner: TypeId },
    /// Non-owning weak reference (`WeakRef<T>`).
    WeakRef { inner: TypeId },
    /// Closed-world tagged union for heterogeneous trait storage (`Trait`).
    TraitUnion { def_id: TypeDefId },
    /// Reserved open-boundary dynamic trait fat pointer (`Dynamic<Trait>`).
    DynamicTrait { def_id: TypeDefId },
    /// Internal borrowed reference (`borrow T` or `borrow var T`).
    Borrow { inner: TypeId, mutable: bool },
}

/// Compile-time constant value in MIR.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "kind")]
pub enum ConstValue {
    /// Signed 64-bit integer literal.
    Int { value: i64 },
    /// 64-bit floating-point literal.
    Float { value: f64 },
    /// Boolean literal.
    Bool { value: bool },
    /// UTF-8 string literal.
    String { value: String },
    /// Void unit constant.
    Void,
    /// Empty optional literal (`none`).
    None,
    /// Nominal enum variant constant.
    EnumVariant { def_id: TypeDefId, variant: String },
    /// Direct function item reference.
    FuncItem { func_id: FuncId },
}

/// Receiver mutability mode for trait methods.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum ReceiverKind {
    /// Immutable `func`.
    Immutable,
    /// Mutable `var func`.
    Mutable,
    /// Type-scoped `static func`.
    Static,
}

/// Single field in a struct or proto layout.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct FieldDef {
    pub name: String,
    pub type_id: TypeId,
    pub mutable: bool,
}

/// Mapping from a trait definition to a concrete type's method implementations.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct TraitImplEntry {
    pub trait_def: TypeDefId,
    pub methods: Vec<FuncId>,
}

/// Method signature declared inside a trait definition.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct TraitMethodSig {
    pub name: String,
    pub receiver_kind: ReceiverKind,
    pub params: Vec<TypeId>,
    pub return_type: TypeId,
}

/// Single variant in an enum definition.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct EnumVariantDef {
    pub name: String,
    pub value: ConstValue,
}

/// Kind-specific payload of a `MirTypeDef`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "kind")]
pub enum TypeDefKind {
    /// Value struct definition.
    Struct {
        fields: Vec<FieldDef>,
        destructor: Option<FuncId>,
        copy_hook: Option<FuncId>,
        has_diamond_destructor: bool,
        parent_destructors: Vec<FuncId>,
        traits: Vec<TraitImplEntry>,
    },
    /// Arena-scoped prototype definition.
    Proto {
        fields: Vec<FieldDef>,
        parent: Option<TypeDefId>,
        destructor: Option<FuncId>,
        traits: Vec<TraitImplEntry>,
    },
    /// Integer-backed or String-backed enum definition.
    Enum {
        is_string_backed: bool,
        variants: Vec<EnumVariantDef>,
    },
    /// Behavioral trait contract with closed-world implementor table.
    Trait {
        is_arena_safe: bool,
        methods: Vec<TraitMethodSig>,
        implementors: Vec<TypeDefId>,
    },
}

/// Named type definition entry in `MirProgram::type_defs`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct MirTypeDef {
    pub id: TypeDefId,
    pub name: String,
    pub kind: TypeDefKind,
}

#[cfg(test)]
#[path = "types_test.rs"]
mod tests;
