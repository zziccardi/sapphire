"""Sapphire MIR data model definitions.

Mirrors the Rust IR definitions in `compiler/sapphire-mir` and the
specification in `docs/mir_design.md`. All nodes are immutable or slotted
dataclasses using dense zero-based integer IDs (`TypeId`, `TypeDefId`,
`FuncId`, `GlobalId`, `LocalId`, `BlockId`).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum

MIR_SCHEMA_VERSION = "0.1.0"

TypeId = int
TypeDefId = int
FuncId = int
GlobalId = int
LocalId = int
BlockId = int


class ReceiverKind(StrEnum):
  """Receiver mutability mode for trait methods."""

  IMMUTABLE = "Immutable"
  MUTABLE = "Mutable"
  STATIC = "Static"


class BinOp(StrEnum):
  """Numeric and comparison binary operators in MIR."""

  ADD = "Add"
  SUB = "Sub"
  MUL = "Mul"
  DIV = "Div"
  REM = "Rem"
  EQ = "Eq"
  NE = "Ne"
  LT = "Lt"
  LE = "Le"
  GT = "Gt"
  GE = "Ge"


class UnOp(StrEnum):
  """Unary operators in MIR."""

  NEG = "Neg"
  NOT = "Not"


# Inclusive `(min_args, max_args)` arity ranges (`max_args=None` means variadic)
# for every registered MIR intrinsic. Kept in 1:1 parity with Rust's
# `compiler/sapphire-mir/types.rs::INTRINSIC_ARITIES`.
INTRINSIC_ARITY_RANGES: dict[str, tuple[int, int | None]] = {
  # Global
  "Assert": (1, 2),
  "FormatValue": (1, 1),
  "StringConcat": (2, 2),
  "Print": (1, 1),
  # String
  "String.eq": (2, 2),
  "String.cmp": (2, 2),
  "String.size": (1, 1),
  "String.empty": (1, 1),
  "String.contains": (2, 2),
  "String.starts_with": (2, 2),
  "String.ends_with": (2, 2),
  "String.find": (4, 4),
  "String.slice": (3, 3),
  "String.split": (2, 2),
  "String.strip": (2, 2),
  "String.upper": (1, 1),
  "String.lower": (1, 1),
  "String.to_int": (2, 2),
  "String.to_float": (1, 1),
  "String.to_bool": (1, 1),
  "String.from": (1, 1),
  # Array
  "Array.init": (0, None),
  "Array.from_fixed": (1, 1),
  "Array.size": (1, 1),
  "Array.empty": (1, 1),
  "Array.push": (2, 2),
  "Array.pop": (1, 1),
  "Array.get": (2, 2),
  "Array.get_checked": (2, 2),
  "Array.elem_ptr": (2, 2),
  "Array.elem_ptr_mut": (2, 2),
  "Array.get_ptr_mut": (2, 2),
  "Array.set": (3, 3),
  "Array.insert": (3, 3),
  "Array.remove": (2, 2),
  "Array.clear": (1, 1),
  "Array.contains": (2, 2),
  "Array.first": (1, 1),
  "Array.last": (1, 1),
  "Array.swap": (3, 3),
  "Array.slice": (3, 3),
  "Array.reverse": (2, 2),
  "Array.sort": (3, 3),
  "Array.sort_by": (4, 4),
  "Array.join": (2, 2),
  "Array.eq": (2, 2),
  "Array.map": (2, 2),
  "Array.filter": (2, 2),
  "Array.reduce": (3, 3),
  # Map
  "Map.init": (0, None),
  "Map.size": (1, 1),
  "Map.empty": (1, 1),
  "Map.get": (2, 2),
  "Map.get_checked": (2, 2),
  "Map.elem_ptr_mut": (2, 2),
  "Map.get_ptr_mut": (2, 2),
  "Map.get_or_insert": (3, 3),
  "Map.insert": (3, 3),
  "Map.remove": (2, 2),
  "Map.clear": (1, 1),
  "Map.contains": (2, 2),
  "Map.keys": (1, 1),
  "Map.values": (1, 1),
  "Map.ensure_unique": (1, 1),
  "Map.iter_next_index": (2, 2),
  "Map.entry_key": (2, 2),
  "Map.entry_val": (2, 2),
  "Map.entry_val_ptr": (2, 2),
  "Map.entry_val_ptr_mut": (2, 2),
  "Map.eq": (2, 2),
  # Memory / smart refs / arena / proto
  "ArenaInit": (0, 0),
  "ArenaReset": (1, 1),
  "RefInit": (1, 1),
  "SharedRefInit": (1, 1),
  "SharedRefShare": (1, 1),
  "SharedRefDowngrade": (1, 1),
  "WeakRefUpgrade": (1, 1),
  "ProtoAlloc": (1, None),
  "ProtoFieldPtr": (2, 2),
  "ProtoFieldPtrMut": (2, 2),
  "ProtoGetField": (2, 2),
  "ProtoSetField": (3, 3),
  "ProtoGetParent": (1, 1),
  # Coroutines
  "Coroutine.step": (1, 1),
  "Coroutine.is_done": (1, 1),
  "Coroutine.reset": (1, 1),
  # Optionals
  "Optional.extract": (1, 1),
  # Standard library
  "StdMath.abs": (1, 1),
  "StdMath.min": (2, 2),
  "StdMath.max": (2, 2),
  "StdMath.safe_div": (2, 2),
  "StdMath.floor": (1, 1),
  "StdMath.ceil": (1, 1),
  "StdMath.sqrt": (1, 1),
  "StdMath.pow": (2, 2),
  "StdMath.log": (2, 2),
  "StdFs.read_file": (1, 1),
  "StdFs.write_file": (2, 2),
  "StdFs.exists": (1, 1),
  "StdFs.remove": (1, 1),
  "StdOs.args": (0, 0),
  "StdOs.get_env": (1, 1),
  "StdOs.set_env": (2, 2),
  "StdOs.exit": (1, 1),
  "StdTime.now": (0, 0),
  "StdTime.sleep": (1, 1),
  "StdUtf8.size": (1, 1),
  "StdUtf8.offset": (3, 3),
  "StdUtf8.sub": (3, 3),
  "Range.init": (3, 3),
  "Range.start": (1, 1),
  "Range.stop": (1, 1),
  "Range.step": (1, 1),
  "StdTesting.fail": (1, 1),
  "StdTesting.expect_fail": (1, 1),
}

KNOWN_INTRINSICS: frozenset[str] = frozenset(INTRINSIC_ARITY_RANGES)


@dataclass(frozen=True, slots=True)
class MirSpan:
  """Source location span for diagnostics, panics, and debug metadata."""

  file: str = ""
  start_line: int = 0
  start_column: int = 0
  end_line: int = 0
  end_column: int = 0


# ---- Types ------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class IntType:
  """64-bit signed integer (`int`)."""


@dataclass(frozen=True, slots=True)
class FloatType:
  """64-bit IEEE-754 floating-point number (`float`)."""


@dataclass(frozen=True, slots=True)
class BoolType:
  """Boolean scalar (`bool`)."""


@dataclass(frozen=True, slots=True)
class VoidType:
  """Zero-sized void return type (`void`)."""


@dataclass(frozen=True, slots=True)
class StringType:
  """Immutable UTF-8 string handle (`String`)."""


@dataclass(frozen=True, slots=True)
class OptionalType:
  """Optional wrapper type (`T?`)."""

  inner: TypeId


@dataclass(frozen=True, slots=True)
class MultiReturnType:
  """Multi-return aggregate type (`T1, T2`), restricted to `_0` and calls."""

  types: tuple[TypeId, ...]


@dataclass(frozen=True, slots=True)
class FunctionType:
  """First-class function/closure type (`(Args...) -> Ret`)."""

  params: tuple[TypeId, ...]
  return_type: TypeId


@dataclass(frozen=True, slots=True)
class StructType:
  """Value struct type referencing a `StructDef`."""

  def_id: TypeDefId


@dataclass(frozen=True, slots=True)
class ProtoType:
  """Arena-backed prototype handle referencing a `ProtoDef`."""

  def_id: TypeDefId


@dataclass(frozen=True, slots=True)
class EnumType:
  """Nominal enum type referencing an `EnumDef`."""

  def_id: TypeDefId


@dataclass(frozen=True, slots=True)
class ArrayType:
  """Dynamic CoW array (`[T]`)."""

  elem: TypeId


@dataclass(frozen=True, slots=True)
class FixedArrayType:
  """Fixed-size inline array (`[T; N]`)."""

  elem: TypeId
  length: int


@dataclass(frozen=True, slots=True)
class MapType:
  """Dynamic CoW map (`[K: V]`)."""

  key: TypeId
  value: TypeId


@dataclass(frozen=True, slots=True)
class ArenaType:
  """Lexical bump-allocating memory arena (`Arena`)."""


@dataclass(frozen=True, slots=True)
class RangeType:
  """Integer range (`Range`)."""


@dataclass(frozen=True, slots=True)
class CoroutineType:
  """Stackless coroutine frame type (`Coroutine<T>`)."""

  coroutine_id: int
  yield_type: TypeId


@dataclass(frozen=True, slots=True)
class RefType:
  """Unique heap box (`Ref<T>`)."""

  inner: TypeId


@dataclass(frozen=True, slots=True)
class SharedRefType:
  """Non-atomic shared heap reference (`SharedRef<T>`)."""

  inner: TypeId


@dataclass(frozen=True, slots=True)
class WeakRefType:
  """Non-owning weak reference (`WeakRef<T>`)."""

  inner: TypeId


@dataclass(frozen=True, slots=True)
class TraitUnionType:
  """Closed-world tagged union for heterogeneous trait storage (`Trait`)."""

  def_id: TypeDefId


@dataclass(frozen=True, slots=True)
class DynamicTraitType:
  """Reserved open-boundary dynamic trait fat pointer (`Dynamic<Trait>`)."""

  def_id: TypeDefId


@dataclass(frozen=True, slots=True)
class BorrowType:
  """Internal borrowed reference (`borrow T` or `borrow var T`)."""

  inner: TypeId
  mutable: bool


MirType = (
  IntType
  | FloatType
  | BoolType
  | VoidType
  | StringType
  | OptionalType
  | MultiReturnType
  | FunctionType
  | StructType
  | ProtoType
  | EnumType
  | ArrayType
  | FixedArrayType
  | MapType
  | ArenaType
  | RangeType
  | CoroutineType
  | RefType
  | SharedRefType
  | WeakRefType
  | TraitUnionType
  | DynamicTraitType
  | BorrowType
)


# ---- Constants --------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class IntConst:
  """Integer literal constant."""

  value: int


@dataclass(frozen=True, slots=True)
class FloatConst:
  """Floating-point literal constant."""

  value: float


@dataclass(frozen=True, slots=True)
class BoolConst:
  """Boolean literal constant."""

  value: bool


@dataclass(frozen=True, slots=True)
class StringConst:
  """String literal constant."""

  value: str


@dataclass(frozen=True, slots=True)
class VoidConst:
  """Void unit value constant."""


@dataclass(frozen=True, slots=True)
class NoneConst:
  """Optional empty value constant (`none`)."""


@dataclass(frozen=True, slots=True)
class EnumVariantConst:
  """Nominal enum variant constant."""

  def_id: TypeDefId
  variant: str


@dataclass(frozen=True, slots=True)
class FuncItemConst:
  """Direct function item constant."""

  func_id: FuncId


ConstValue = (
  IntConst
  | FloatConst
  | BoolConst
  | StringConst
  | VoidConst
  | NoneConst
  | EnumVariantConst
  | FuncItemConst
)


# ---- Type definitions -------------------------------------------------------


@dataclass(frozen=True, slots=True)
class FieldDef:
  """Single field in a struct or proto layout."""

  name: str
  type_id: TypeId
  mutable: bool = True


@dataclass(frozen=True, slots=True)
class TraitImplEntry:
  """Mapping from a trait definition to its concrete method implementations."""

  trait_def: TypeDefId
  methods: tuple[FuncId, ...]


@dataclass(frozen=True, slots=True)
class TraitMethodSig:
  """Method signature declared inside a trait definition."""

  name: str
  receiver_kind: ReceiverKind
  params: tuple[TypeId, ...]
  return_type: TypeId


@dataclass(frozen=True, slots=True)
class EnumVariantDef:
  """Single variant in an enum definition."""

  name: str
  value: ConstValue


@dataclass(frozen=True, slots=True)
class StructDef:
  """Value struct type definition."""

  fields: tuple[FieldDef, ...] = ()
  destructor: FuncId | None = None
  copy_hook: FuncId | None = None
  has_diamond_destructor: bool = False
  parent_destructors: tuple[FuncId, ...] = ()
  traits: tuple[TraitImplEntry, ...] = ()


@dataclass(frozen=True, slots=True)
class ProtoDef:
  """Arena-scoped prototype type definition."""

  fields: tuple[FieldDef, ...] = ()
  parent: TypeDefId | None = None
  destructor: FuncId | None = None
  traits: tuple[TraitImplEntry, ...] = ()


@dataclass(frozen=True, slots=True)
class EnumDef:
  """Integer-backed or String-backed enum type definition."""

  is_string_backed: bool
  variants: tuple[EnumVariantDef, ...] = ()


@dataclass(frozen=True, slots=True)
class TraitDef:
  """Behavioral trait contract with closed-world implementor table."""

  is_arena_safe: bool = False
  methods: tuple[TraitMethodSig, ...] = ()
  implementors: tuple[TypeDefId, ...] = ()


TypeDefKind = StructDef | ProtoDef | EnumDef | TraitDef


@dataclass(frozen=True, slots=True)
class MirTypeDef:
  """Named type definition entry in `MirProgram.type_defs`."""

  id: TypeDefId
  name: str
  kind: TypeDefKind


# ---- Globals, functions, locals, lvalues ------------------------------------


@dataclass(frozen=True, slots=True)
class MirGlobal:
  """Module-level `let` or `var` constant global."""

  id: GlobalId
  name: str
  type_id: TypeId
  mutable: bool
  initializer: ConstValue | None = None
  span: MirSpan = field(default_factory=MirSpan)


@dataclass(frozen=True, slots=True)
class NormalFunc:
  """Standard function or method."""


@dataclass(frozen=True, slots=True)
class TestFunc:
  """`@test` entry point (`test func`)."""


@dataclass(frozen=True, slots=True)
class CoroutineFunc:
  """Stackless coroutine function (`coro func`)."""

  yield_type: TypeId
  state_def: TypeDefId | None = None


@dataclass(frozen=True, slots=True)
class DestructorFunc:
  """User `__del__` destructor (`dtor func`)."""

  owner: TypeDefId


@dataclass(frozen=True, slots=True)
class ClosureFunc:
  """Lifted closure body (`closure func`)."""

  env_def: TypeDefId


@dataclass(frozen=True, slots=True)
class ExternCFunc:
  """External C-ABI function declaration (`extern "C" func`)."""

  symbol: str


FuncKind = (
  NormalFunc
  | TestFunc
  | CoroutineFunc
  | DestructorFunc
  | ClosureFunc
  | ExternCFunc
)


@dataclass(frozen=True, slots=True)
class LocalDecl:
  """Declaration of a local variable, parameter, or temporary slot."""

  id: LocalId
  name: str | None
  type_id: TypeId
  mutable: bool = False
  is_borrowed_local: bool = False
  needs_drop: bool = False
  span: MirSpan = field(default_factory=MirSpan)


@dataclass(frozen=True, slots=True)
class DerefProj:
  """Dereference a borrow, `Ref`, or `SharedRef`."""


@dataclass(frozen=True, slots=True)
class FieldProj:
  """Access a struct/proto field or `MultiReturn` slot by index."""

  index: int


@dataclass(frozen=True, slots=True)
class IndexProj:
  """Index into an array using a local integer index."""

  local: LocalId


@dataclass(frozen=True, slots=True)
class UnwrapOptionalProj:
  """Access the inner payload of an `Optional` after verifying `Tag == 1`."""


@dataclass(frozen=True, slots=True)
class TraitVariantProj:
  """Access a concrete variant of a closed-world `TraitUnion`."""

  index: int


Projection = (
  DerefProj | FieldProj | IndexProj | UnwrapOptionalProj | TraitVariantProj
)


@dataclass(frozen=True, slots=True)
class Lvalue:
  """Concrete memory location: base local or global plus zero or more
  projections.
  """

  local: LocalId = 0
  projections: tuple[Projection, ...] = ()
  global_id: GlobalId | None = None


# ---- Operands & rvalues -----------------------------------------------------


@dataclass(frozen=True, slots=True)
class CopyOperand:
  """Bitwise copy of an implicitly copyable lvalue."""

  lvalue: Lvalue


@dataclass(frozen=True, slots=True)
class MoveOperand:
  """Ownership transfer out of an lvalue."""

  lvalue: Lvalue


@dataclass(frozen=True, slots=True)
class ConstOperand:
  """Compile-time constant value."""

  value: ConstValue
  type_id: TypeId


@dataclass(frozen=True, slots=True)
class BorrowOperand:
  """Immutable reference (`borrow _p`)."""

  lvalue: Lvalue


@dataclass(frozen=True, slots=True)
class BorrowVarOperand:
  """Exclusive mutable reference (`borrow var _p`)."""

  lvalue: Lvalue


Operand = (
  CopyOperand | MoveOperand | ConstOperand | BorrowOperand | BorrowVarOperand
)


@dataclass(frozen=True, slots=True)
class StructAggregate:
  """Value struct literal aggregate."""

  def_id: TypeDefId


@dataclass(frozen=True, slots=True)
class MultiReturnAggregate:
  """Multi-return pack aggregate (`return_pack(...)`)."""


@dataclass(frozen=True, slots=True)
class ArrayAggregate:
  """Dynamic array literal aggregate."""

  elem_type: TypeId


@dataclass(frozen=True, slots=True)
class FixedArrayAggregate:
  """Fixed-size array literal aggregate."""

  elem_type: TypeId
  length: int


@dataclass(frozen=True, slots=True)
class MapAggregate:
  """Map literal aggregate (alternating key/value operands)."""

  key_type: TypeId
  value_type: TypeId


@dataclass(frozen=True, slots=True)
class OptionalAggregate:
  """Present optional value wrapper (`optional(...)`)."""

  inner_type: TypeId


AggregateKind = (
  StructAggregate
  | MultiReturnAggregate
  | ArrayAggregate
  | FixedArrayAggregate
  | MapAggregate
  | OptionalAggregate
)


@dataclass(frozen=True, slots=True)
class CloneOverride:
  """Field override inside a `clone` expression."""

  field_index: int
  value: Operand


@dataclass(frozen=True, slots=True)
class UseRvalue:
  """Direct operand use."""

  operand: Operand


@dataclass(frozen=True, slots=True)
class BinaryOpRvalue:
  """Numeric or comparison binary operation."""

  op: BinOp
  lhs: Operand
  rhs: Operand


@dataclass(frozen=True, slots=True)
class UnaryOpRvalue:
  """Numeric negation or boolean NOT."""

  op: UnOp
  operand: Operand


@dataclass(frozen=True, slots=True)
class CastRvalue:
  """Primitive or enum static cast (`as`)."""

  operand: Operand
  target_type: TypeId


@dataclass(frozen=True, slots=True)
class AggregateRvalue:
  """Construct a compound aggregate value."""

  aggregate_kind: AggregateKind
  fields: tuple[Operand, ...] = ()


@dataclass(frozen=True, slots=True)
class TagRvalue:
  """Read the runtime discriminant tag of an `Optional` or `TraitUnion`."""

  lvalue: Lvalue


@dataclass(frozen=True, slots=True)
class CloneProtoRvalue:
  """Clone a `proto` instance into its owning arena or an explicit arena."""

  proto: Operand
  arena: Lvalue | None = None
  overrides: tuple[CloneOverride, ...] = ()


@dataclass(frozen=True, slots=True)
class ExplicitCopyRvalue:
  """Explicit deep value duplication (`copy expr`)."""

  lvalue: Lvalue


@dataclass(frozen=True, slots=True)
class MakeClosureRvalue:
  """Bundle a lifted closure function pointer with its capture environment."""

  func_id: FuncId
  env: Operand


@dataclass(frozen=True, slots=True)
class MakeTraitUnionRvalue:
  """Wrap a concrete value into a closed-world `TraitUnion`."""

  value: Operand
  trait_def: TypeDefId
  concrete_def: TypeDefId


@dataclass(frozen=True, slots=True)
class MakeDynamicTraitRvalue:
  """Wrap a concrete value into a reserved `Dynamic<Trait>` fat pointer."""

  value: Operand
  trait_def: TypeDefId
  concrete_def: TypeDefId


Rvalue = (
  UseRvalue
  | BinaryOpRvalue
  | UnaryOpRvalue
  | CastRvalue
  | AggregateRvalue
  | TagRvalue
  | CloneProtoRvalue
  | ExplicitCopyRvalue
  | MakeClosureRvalue
  | MakeTraitUnionRvalue
  | MakeDynamicTraitRvalue
)


# ---- Statements & terminators -----------------------------------------------


@dataclass(frozen=True, slots=True)
class AssignStmt:
  """Assign an rvalue into an lvalue."""

  lvalue: Lvalue
  rvalue: Rvalue
  span: MirSpan = field(default_factory=MirSpan)


@dataclass(frozen=True, slots=True)
class StartLocalStmt:
  """Stack-slot scope start marker (`start _n;`, `llvm.lifetime.start`)."""

  local: LocalId


@dataclass(frozen=True, slots=True)
class EndLocalStmt:
  """Stack-slot scope end marker (`end _n;`, `llvm.lifetime.end`)."""

  local: LocalId


@dataclass(frozen=True, slots=True)
class DropStmt:
  """Deterministic RAII/RC drop (`drop _p;` or `drop _p if _flag;`)."""

  lvalue: Lvalue
  flag: LocalId | None = None
  span: MirSpan = field(default_factory=MirSpan)


@dataclass(frozen=True, slots=True)
class SetDropFlagStmt:
  """Set a synthesized boolean drop flag (`drop_flag _flag = true/false;`)."""

  flag: LocalId
  active: bool


@dataclass(frozen=True, slots=True)
class ArenaRegisterStmt:
  """Register a `proto` allocation with an `Arena` for LIFO teardown."""

  arena: Lvalue
  value: Lvalue
  destructor: FuncId | None = None


@dataclass(frozen=True, slots=True)
class NoOpStmt:
  """In-place pass deletion placeholder (`noop;`), stripped before codegen."""


Statement = (
  AssignStmt
  | StartLocalStmt
  | EndLocalStmt
  | DropStmt
  | SetDropFlagStmt
  | ArenaRegisterStmt
  | NoOpStmt
)


@dataclass(frozen=True, slots=True)
class DirectCallee:
  """Static call to a known `MirFunction`."""

  func_id: FuncId


@dataclass(frozen=True, slots=True)
class IndirectCallee:
  """Indirect call through a function value or closure operand."""

  operand: Operand


@dataclass(frozen=True, slots=True)
class TraitMethodCallee:
  """Dispatch to a trait method (resolved by `trait_lowering`)."""

  trait_def: TypeDefId
  method_index: int


@dataclass(frozen=True, slots=True)
class IntrinsicCallee:
  """Call to a built-in compiler/runtime/stdlib intrinsic."""

  name: str


@dataclass(frozen=True, slots=True)
class ExternCCallee:
  """Direct C-ABI external call."""

  symbol: str


Callee = (
  DirectCallee
  | IndirectCallee
  | TraitMethodCallee
  | IntrinsicCallee
  | ExternCCallee
)


@dataclass(frozen=True, slots=True)
class SwitchTarget:
  """Single integer/boolean branch target in a `SwitchTerm`."""

  value: int
  target: BlockId


@dataclass(frozen=True, slots=True)
class GotoTerm:
  """Unconditional jump to a target basic block."""

  target: BlockId


@dataclass(frozen=True, slots=True)
class SwitchTerm:
  """Multi-way branch on a boolean or integer discriminant value."""

  value: Operand
  targets: tuple[SwitchTarget, ...]
  otherwise: BlockId


@dataclass(frozen=True, slots=True)
class CallTerm:
  """Function/intrinsic call writing into `dest` and continuing at `next`."""

  callee: Callee
  args: tuple[Operand, ...]
  dest: Lvalue
  next_block: BlockId
  span: MirSpan = field(default_factory=MirSpan)


@dataclass(frozen=True, slots=True)
class YieldTerm:
  """Coroutine suspension point resuming at `resume`."""

  value: Operand
  resume: BlockId
  span: MirSpan = field(default_factory=MirSpan)


@dataclass(frozen=True, slots=True)
class ReturnTerm:
  """Return from the current function (value is stored in `_0`)."""


@dataclass(frozen=True, slots=True)
class PanicTerm:
  """Fail-fast runtime panic with message and source span."""

  message: str
  span: MirSpan = field(default_factory=MirSpan)


@dataclass(frozen=True, slots=True)
class UnreachableTerm:
  """Statically unreachable control-flow point."""


Terminator = (
  GotoTerm
  | SwitchTerm
  | CallTerm
  | YieldTerm
  | ReturnTerm
  | PanicTerm
  | UnreachableTerm
)


@dataclass(frozen=True, slots=True)
class BasicBlock:
  """Single basic block inside a `MirFunction` CFG."""

  id: BlockId
  statements: tuple[Statement, ...] = ()
  terminator: Terminator = field(default_factory=UnreachableTerm)


@dataclass(frozen=True, slots=True)
class MirFunction:
  """Function, method, test, coroutine, destructor, closure, or extern decl."""

  id: FuncId
  name: str
  kind: FuncKind
  params: tuple[LocalId, ...]
  return_type: TypeId
  locals: tuple[LocalDecl, ...] = ()
  blocks: tuple[BasicBlock, ...] = ()
  span: MirSpan = field(default_factory=MirSpan)


@dataclass(frozen=True, slots=True)
class MirProgram:
  """Complete self-contained MIR compilation unit."""

  schema_version: str = MIR_SCHEMA_VERSION
  types: tuple[MirType, ...] = ()
  type_defs: tuple[MirTypeDef, ...] = ()
  globals: tuple[MirGlobal, ...] = ()
  init_globals: FuncId | None = None
  functions: tuple[MirFunction, ...] = ()
  entry_point: FuncId | None = None
