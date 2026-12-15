## Summary

Describe the motivation and key changes in this pull request.

## Checklist

* [ ] `pipenv run lint` and `pipenv run typecheck` pass with zero errors
* [ ] `pipenv run coverage-ci` (or `pipenv run test-fast`) and
  `pipenv run coverage-lua` pass with zero failures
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
