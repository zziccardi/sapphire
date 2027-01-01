import fs from 'node:fs';
import path from 'node:path';

export interface DocPageMeta {
  slug: string;
  file: string;
  title: string;
  group: 'Getting started' | 'Language reference' | 'Compiler & contributing';
  summary: string;
}

export const DOC_PAGES: DocPageMeta[] = [
  {
    slug: 'quickstart',
    file: 'quickstart.md',
    title: 'Quick start',
    group: 'Getting started',
    summary:
      'Install the CLI and VS Code extension, run your first program, and launch a Love2D project.',
  },
  {
    slug: 'design',
    file: 'design.md',
    title: 'Core design ideas',
    group: 'Getting started',
    summary:
      'Core ideas behind Sapphire, what it synthesizes from prior art vs. what is unique, and deliberate trade-offs.',
  },
  {
    slug: 'ownership',
    file: 'ownership.md',
    title: 'Ownership, borrowing & arenas',
    group: 'Getting started',
    summary:
      'Progressive guide to mutability, the four ownership tiers, local borrow checking, deterministic cleanup, and lexical arenas.',
  },
  {
    slug: 'host-interop',
    file: 'host_interop.md',
    title: 'Host interop & Love2D',
    group: 'Getting started',
    summary:
      'Bind Lua and Python host APIs with `@extern`/`@export`, use `lib.love2d`, live hot-reload, and source maps.',
  },
  {
    slug: 'style-guide',
    file: 'style_guide.md',
    title: 'Style guide',
    group: 'Getting started',
    summary: 'Formatting, 80-char line limits, naming conventions, and idiomatic Sapphire.',
  },
  {
    slug: 'ai-agents',
    file: 'ai_agents.md',
    title: 'AI agents & readability',
    group: 'Getting started',
    summary:
      'Human readability, compiler-verified AI agent workflows, and common cross-language pitfalls.',
  },
  {
    slug: 'spec',
    file: 'SPEC.md',
    title: 'Language specification',
    group: 'Language reference',
    summary:
      'Complete reference for Sapphire syntax, memory safety, automatic cleanup, traits, arenas, and coroutines.',
  },
  {
    slug: 'builtins',
    file: 'builtins.md',
    title: 'Built-in types & functions',
    group: 'Language reference',
    summary:
      'Core primitives, `String`, `Array`, `Map`, `Range`, `Arena`, `Ref<T>`, `SharedRef<T>`, and `WeakRef<T>`.',
  },
  {
    slug: 'stdlib',
    file: 'stdlib.md',
    title: 'Standard library',
    group: 'Language reference',
    summary:
      'Standard modules (`fs`, `math`, `os`, `testing`, `time`, `utf8`) and built-in Love2D bindings (`lib.love2d`).',
  },
  {
    slug: 'testing',
    file: 'testing.md',
    title: 'Testing framework',
    group: 'Language reference',
    summary: 'Writing `@test` functions and running suites with `sapphire test`.',
  },
  {
    slug: 'compiler',
    file: 'compiler.md',
    title: 'Compiler architecture',
    group: 'Compiler & contributing',
    summary:
      'ANTLR4 parser, AST, semantic passes, Python and Lua transpilers, MIR lowering, and LSP.',
  },
  {
    slug: 'distinctive-internals',
    file: 'distinctive_internals.md',
    title: 'Distinctive language and compiler internals',
    group: 'Compiler & contributing',
    summary:
      'Deep dives into prototype lineage exclusivity, native `SpProto` bitmasks, `self`-field projection, `Coroutine` unions, and LuaJIT lowering.',
  },
  {
    slug: 'luajit',
    file: 'luajit.md',
    title: 'LuaJIT internals and lowering',
    group: 'Compiler & contributing',
    summary:
      'How LuaJIT 2.1 executes and compiles traces, Sapphire Lua lowering strategies, worked IR examples, and profiling commands.',
  },
  {
    slug: 'native-compiler',
    file: 'native_compiler.md',
    title: 'Native compiler and verification',
    group: 'Compiler & contributing',
    summary:
      'Why Sapphire started with a full Python and Lua compiler, its five-layer LLVM verification strategy, and honest trade-offs.',
  },
  {
    slug: 'mir-design',
    file: 'mir_design.md',
    title: 'MIR design specification',
    group: 'Compiler & contributing',
    summary:
      'Sapphire-specific MIR data model, canonical `dump-mir` syntax, pass pipeline, native runtime ABI, and Rust/LLVM ADRs.',
  },
  {
    slug: 'rust-frontend-design',
    file: 'rust_frontend_design.md',
    title: 'Rust frontend & emitter design',
    group: 'Compiler & contributing',
    summary:
      'Stage 2 Rust parser, semantics, and MIR lowering architecture, optional Stage 3 emitters, differential verification, and ADRs 6–10.',
  },
  {
    slug: 'roadmap',
    file: 'roadmap.md',
    title: 'Roadmap & native backend',
    group: 'Compiler & contributing',
    summary:
      'What works today across Python, Lua, and Stage 1 native LLVM, plus Stage 2 pure-Rust frontend and future language exploration.',
  },
  {
    slug: 'proposals',
    file: 'proposals.md',
    title: 'Proposals & design decisions',
    group: 'Compiler & contributing',
    summary:
      'Evaluated language and stdlib proposals with priorities, readiness statuses, and rejected verdicts.',
  },
  {
    slug: 'development',
    file: 'development.md',
    title: 'Contributor setup & CLI',
    group: 'Compiler & contributing',
    summary: 'Contributor environment setup, `pipenv` commands, ANTLR regeneration, and packaging.',
  },
];

export interface SummarySegment {
  text: string;
  code: boolean;
}

export function splitInlineCode(text: string): SummarySegment[] {
  return text
    .split(/(`[^`]+`)/)
    .filter((part) => part.length > 0)
    .map((part) =>
      part.startsWith('`') && part.endsWith('`')
        ? { text: part.slice(1, -1), code: true }
        : { text: part, code: false },
    );
}

export function stripInlineCode(text: string): string {
  return text.replace(/`([^`]+)`/g, '$1');
}

export function docFileExists(fileName: string): boolean {
  const docsDir = fs.existsSync(path.resolve(process.cwd(), '../docs'))
    ? path.resolve(process.cwd(), '../docs')
    : path.resolve(process.cwd(), 'docs');
  return fs.existsSync(path.resolve(docsDir, fileName));
}
