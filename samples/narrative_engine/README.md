# Sapphire narrative and dialogue engine

A multi-module branching narrative and dialogue engine written in Sapphire that
parses `.story` scripts, statically validates graph integrity, drives stateful
conversations with Copy-on-Write scene state, and runs identically on Python
and Lua 5.1.

## Architecture overview

The engine is organized into eight focused modules plus `std.testing` suites:

| Module | Responsibility | Key Sapphire constructs |
| :--- | :--- | :--- |
| [ast.sp](ast.sp) | AST nodes, recursive `CondExpr`, and `StoryGraph` | `Ref<CondExpr>`, `func __init__`, string enums |
| [parser.sp](parser.sp) | `.story` parser with Markdown-style soft wrapping | Multi-return `T?, [Diagnostic]`, `guard let ?=` |
| [validator.sp](validator.sp) | Static graph checks and weak-observer cache | `SharedRef<StoryGraph>`, `WeakRef<StoryGraph>` |
| [state.sp](state.sp) | Persistent `WorldState` and scene `proto StateLayer` | `@arena_safe` trait, `Arena`, `proto`/`clone` CoW |
| [eval.sp](eval.sp) | Condition evaluator, `@set` math, `{var}` formatting | Exhaustive `match`, `std.math.safe_div` |
| [engine.sp](engine.sp) | Playback runner, `Typewriter`, and `DialogueSink` | `Coroutine<DialogueEvent>`, `std.utf8`, traits |
| [transcript.sp](transcript.sp) | Deterministic scope-exit transcript writer | Move-only RAII `func __del__()`, `std.fs` |
| [cli.sp](cli.sp) | Cross-backend CLI entrypoint and path verifier | `std.os.args`, `std.time.now`, `.sort(in_place = true)` |

## Story script DSL (`.story`)

All `.story` files are UTF-8 text files formatted to at most 80 characters per
line.

### Directives and syntax

* **Comments**: Lines starting with `#` are ignored and terminate any open
  dialogue beat.
* **World initialization (`@init`)**: Declares typed persistent world variables
  (`int`, `bool`, or double-quoted `String`):
  ```text
  @init gold = 10
  @init has_key = false
  @init traveler_name = "Rowan"
  ```
* **Scene headers (`=== id ===`)**: Starts a named scene. The first scene in a
  file is the entry scene. Duplicate scene IDs are parse errors.
* **Scene-local variables (`@local`)**: Shadows or introduces a variable inside
  the current scene's CoW `proto StateLayer` without modifying `WorldState`.
  Dropped automatically when the scene's `Arena` exits.
  ```text
  @local mood = "guarded"
  ```
* **World mutations (`@set`)**: Updates a declared `@init` variable in place
  with type checking. Supports literals, variable references, and binary
  integer arithmetic (`+`, `-`, `*`, `/`, with division by zero caught safely):
  ```text
  @set gold = gold - 5
  @set has_key = true
  ```
* **Dialogue lines (`Speaker: text`)**: Emits a dialogue beat. `{var}` tokens
  interpolate variables from the active scene layer (falling back to world
  state).
* **Conditional dialogue (`? [cond] -> Speaker: text`)**: Emits the beat only
  when `cond` evaluates to `true`. Supports `&&`, `||`, `!`, parentheses,
  comparisons (`==`, `!=`, `<`, `<=`, `>`, `>=`), and bare boolean identifiers
  (e.g., `!has_lantern`).
* **Choices (`* "Label" [optional cond] -> target`)**: Presents an interactive
  choice when its optional condition passes, jumping to `target` (or `END`).
* **Unconditional jumps (`-> target`)**: Transfers control immediately to
  `target` or terminates the story with `-> END`.

### Markdown-style line folding and escaping

* **Soft wrap**: A non-empty line that does not start a directive, comment, or
  `Speaker:` prefix appends to the preceding dialogue line with a single space
  (leading and trailing whitespace stripped).
* **Explicit paragraph break**: A blank line ends the current dialogue beat so
  consecutive narration or speaker lines remain distinct.
* **Hard line break**: A trailing backslash (`\`) at the end of a dialogue line
  inserts a literal newline (`\n`) before the continuation line instead of a
  space.
* **Literal colon in narration**: Indenting a continuation line by 2 or more
  spaces guarantees it is treated as a continuation rather than a new
  `Speaker:` prefix, even if the text contains `:`.

### Static validation and error behavior

The parser and validator report structured, line-numbered diagnostics
(`[ERROR]` / `[WARN]`) without throwing exceptions:

* **Parse errors**: Orphan directives outside scenes, duplicate scene headers,
  malformed conditions, invalid `@init` literals, or unterminated choice labels.
* **Validation errors**: Missing entry scene, dangling jump/choice targets, and
  undeclared variables in `@set`, conditions, or `{var}` interpolations.
* **Validation warnings**: Unreachable scenes detected via BFS from the entry
  scene.
* **Runtime errors**: Type mismatches on `@set`, division by zero, out-of-range
  choice indices, or jump cycles (> 64 consecutive hops) return typed `String?`
  errors rather than panicking.

## Running and testing

Run the default playthrough of [tavern.story](stories/tavern.story) on Python
or Lua 5.1:

```bash
pipenv run sapphire samples/narrative_engine/cli.sp
pipenv run sapphire samples/narrative_engine/cli.sp -t lua
```

Build once to pass CLI flags (`--story`, `--choices`, `--verify`,
`--transcript`, `--timing`):

```bash
pipenv run sapphire build samples/narrative_engine/cli.sp -o /tmp/narrative.py
PYTHONPATH=sapphire/lib:. python3 /tmp/narrative.py --verify
PYTHONPATH=sapphire/lib:. python3 /tmp/narrative.py --choices 2,0,0
PYTHONPATH=sapphire/lib:. python3 /tmp/narrative.py \
    --choices 3 --transcript /tmp/out.txt
```

Run the native `std.testing` suites on both backends:

```bash
pipenv run sapphire test samples/narrative_engine/
pipenv run sapphire test samples/narrative_engine/ -t lua
```
