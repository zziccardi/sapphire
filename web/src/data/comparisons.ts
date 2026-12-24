export interface ComparisonPageMeta {
  slug: string;
  language: string;
  file: string;
  label: string;
  seoTitle: string;
  description: string;
  tagline: string;
  highlights: string[];
}

// Kept in alphabetical order by language per web/AGENTS.md.
export const COMPARISON_PAGES: ComparisonPageMeta[] = [
  {
    slug: 'cpp',
    language: 'C++',
    file: 'cpp_comparison.md',
    label: 'Sapphire vs. C++',
    seoTitle: 'Sapphire vs. C++: RAII and delegation without vtables',
    description:
      'Compare the Sapphire programming language with C++: deterministic RAII, structural delegation, zero-vtable traits, optionals, and explicit trade-offs.',
    tagline:
      'Deterministic RAII and structural delegation without headers, vtables, or undefined behavior.',
    highlights: [
      'No virtual-method tables by default; traits dispatch statically at compile time',
      'No struct up-casting or object slicing',
      'No throwable exceptions or invisible stack unwinding',
    ],
  },
  {
    slug: 'csharp',
    language: 'C#',
    file: 'csharp_comparison.md',
    label: 'Sapphire vs. C#',
    seoTitle: 'Sapphire vs. C#: null safety, immutability, and RAII',
    description:
      'Compare the Sapphire programming language with C#: uniform T? optionals, const-reference defaults, automatic __del__ cleanup, and explicit trade-offs.',
    tagline:
      'Uniform compile-time null safety, explicit immutability, and automatic RAII vs. GC and `IDisposable`.',
    highlights: [
      'Uniform optionals (`T?`) and `guard` clauses instead of split value/reference nullability and `!` bypasses',
      'Const-reference defaults and scope-bound exclusivity instead of shared mutable class references',
      'Automatic block-scoped `__del__` cleanup and zero-vtable traits instead of `using` blocks and class hierarchies',
    ],
  },
  {
    slug: 'go',
    language: 'Go',
    file: 'go_comparison.md',
    label: 'Sapphire vs. Go',
    seoTitle: 'Sapphire vs. Go: optionals, immutability, and RAII',
    description:
      'Compare the Sapphire programming language with Go: compile-time optionals and guard clauses, const-reference defaults, block-scoped RAII, and trade-offs.',
    tagline:
      'Compile-time null safety, explicit immutability, and block-scoped RAII vs. `nil` pointers and GC.',
    highlights: [
      'Explicit optionals (`T?`) and `guard` clauses instead of `nil` pointers and `if err != nil` boilerplate',
      'Const-reference defaults and scope-bound exclusivity instead of unchecked mutable pointers and slices',
      'Block-scoped LIFO cleanup (`__del__`) and exhaustive enum `match` instead of function-scoped `defer` and `iota`',
    ],
  },
  {
    slug: 'lua',
    language: 'Lua',
    file: 'lua_comparison.md',
    label: 'Sapphire vs. Lua',
    seoTitle: 'Sapphire vs. Lua: static types and scoped arenas',
    description:
      'Compare the Sapphire programming language with Lua: static types, compile-time null safety, explicit var mutability, and arena-scoped prototypes.',
    tagline:
      'Static types, explicit mutability, and scoped arenas vs. dynamic tables and metatables.',
    highlights: [
      'Catch missing values at compile time (`T?`, `guard ?=`) instead of runtime `nil` errors',
      'Typed structs, traits, and opt-in `proto`/`clone` templates instead of manual metatables',
      'Explicit `var` mutability, scope-bound exclusivity, and automatic scope-exit cleanup',
    ],
  },
  {
    slug: 'python',
    language: 'Python',
    file: 'python_comparison.md',
    label: 'Sapphire vs. Python',
    seoTitle: 'Sapphire vs. Python: static types and RAII cleanup',
    description:
      'Compare the Sapphire programming language with Python: enforced static types, T? optionals, explicit var mutability, deterministic RAII, and trade-offs.',
    tagline:
      'Python-like readability with compile-time type safety, explicit mutability, and deterministic cleanup.',
    highlights: [
      'Enforced static types and optionals (`T?`) instead of optional type hints and runtime `None` errors',
      'Explicit `var` parameters and scope-bound exclusivity instead of shared mutable references everywhere',
      'Automatic LIFO `__del__` teardown and explicit fallibility instead of `with` blocks and exceptions',
    ],
  },
  {
    slug: 'rust',
    language: 'Rust',
    file: 'rust_comparison.md',
    label: 'Sapphire vs. Rust',
    seoTitle: 'Sapphire vs. Rust: memory safety without lifetimes',
    description:
      'Compare the Sapphire programming language with Rust: scope-bound exclusivity without lifetime annotations, lexical arenas, optionals, and trade-offs.',
    tagline:
      'Scope-bound exclusivity vs. explicit lifetimes and borrow-checker annotations.',
    highlights: [
      'Call-site scope-bound exclusivity checks without lifetime parameters',
      'Scoped arenas and `proto`/`clone` for cyclic or dynamic object graphs',
      'Optionals (`T?`) and `guard` clauses for concise, readable error handling',
    ],
  },
  {
    slug: 'swift',
    language: 'Swift',
    file: 'swift_comparison.md',
    label: 'Sapphire vs. Swift',
    seoTitle: 'Sapphire vs. Swift: optionals and RAII without ARC',
    description:
      'Compare the Sapphire programming language with Swift: guard clauses and optionals paired with deterministic __del__ cleanup, scoped arenas, and trade-offs.',
    tagline:
      'Familiar `guard` and optional ergonomics with deterministic scope-exit cleanup instead of ARC.',
    highlights: [
      'Deterministic `__del__` cleanup without reference-counting cycles',
      'Explicit `var` mutability in parameters and methods',
      'Opt-in live prototypes for rapid game and simulation iteration',
    ],
  },
  {
    slug: 'typescript',
    language: 'TypeScript',
    file: 'typescript_comparison.md',
    label: 'Sapphire vs. TypeScript',
    seoTitle: 'Sapphire vs. TypeScript: sound types and RAII',
    description:
      'Compare the Sapphire programming language with TypeScript: enforced static types, uniform optionals, deep const-reference defaults, RAII, and trade-offs.',
    tagline:
      'Sound static types, explicit mutability, and deterministic RAII vs. erased types and JS GC.',
    highlights: [
      'Enforced optionals (`T?`, `none`, `guard ?=`) with no `any`, `!`, or `null`/`undefined` split',
      'Deep const-ref defaults and scope-bound exclusivity instead of rebinding-only `const` and shallow `readonly`',
      'Automatic LIFO `__del__` cleanup, distinct `int`/`float`, and exhaustive `match` without exceptions',
    ],
  },
];
