## Summary

Describe the motivation and key changes in this pull request.

## Checklist

* [ ] `pipenv run lint` (`sapphire/`, `tools/`, `testing/`) and
  `pipenv run typecheck` pass with zero errors
* [ ] `pipenv run coverage-ci` (or `pipenv run test-fast`, including
  `tools/code_quality_test.py`) and `pipenv run coverage-lua` pass with zero
  failures
* [ ] New or modified functions stay small, single-purpose, Python 3.12
  idiomatic, and include inline "why" comments on nontrivial logic
* [ ] `pipenv run sapphire test -j 0` and `pipenv run sapphire test -t lua -j 0`
  pass (or `pipenv run check-all --full`)
* [ ] If `grammar/Sapphire.g4` changed, regenerated `sapphire/parser/gen/` with
  `pipenv run antlr` and `tools/vscode-extension/syntaxes/sapphire.tmLanguage.json`
  with `python3 tools/vscode-extension/scripts/generate_grammar.py`
* [ ] If language semantics or built-ins changed, updated `docs/SPEC.md`,
  `docs/ownership.md`, `docs/compiler.md`, `docs/builtins.md`, or
  `docs/stdlib.md`
* [ ] If any complete Sapphire sample in Markdown was edited, verified it
  compiles cleanly
