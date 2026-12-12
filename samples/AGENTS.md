# Sample Program Guidelines (`samples/`)

These rules supplement the root `AGENTS.md` when adding, refactoring, or
documenting Sapphire sample programs in `samples/`.

* **Style & idioms**: Follow `docs/style_guide.md` and the `sapphire-lang`
  skill across all sample `.sp` files (including tests): top-of-file
  `export { ... }` manifests, grouped imports with no redundant module aliases,
  avoid single-character identifiers (except obvious index loop variables like
  `i`/`j` or `x`/`y` on position structs when `col`/`row` are not clearer),
  short focused functions, simple descriptive comments on
  structs/protos/enums/traits/functions, and "why" comments on nontrivial logic.
* **Test before refactoring**: Before refactoring any sample code, ensure
  sufficient `std.testing` coverage exists (and passes on both Python and Lua)
  to validate behavior and deterministic outputs safely.
* **Comprehensive multi-module apps**:
  * Highlight larger multi-module applications in the **Comprehensive
    multi-module applications** section of `samples/README.md`.
  * Each application's `README.md` must clearly explain the user-facing
    concept, core loop, and mechanics (not only its technical architecture).
* **Verification**: Validate edits with `pipenv run sapphire check` (Python
  and Lua, plus Love2D targets where applicable), `pipenv run sapphire test`
  on both backends, `pipenv run check-samples`, and cross-backend output/replay
  parity checks for deterministic apps.
