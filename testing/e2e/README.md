# Cross-backend integration tests

## Overview

This directory contains end-to-end (E2E) integration tests verifying runtime
behavior and parity across all three Sapphire backends: **Python**,
**Lua 5.1 / LuaJIT**, and **Native LLVM AOT** (`-O0` and `-O2`, plus
ASan/UBSan/MSan).

## Scope & purpose

Unlike compiler and parser unit tests under [`sapphire/`](../../sapphire),
which verify AST construction, diagnostics, and internal compiler passes, the
integration suites here provide:

1. **Cross-backend parity**: Confirming that `.sp` programs compile and execute
   with identical return values across Python, Lua 5.1, and Native LLVM AOT.
2. **Ground-truth expectations**: Matching every `@test` return value against
   [`_expectations.py`](_expectations.py).
3. **Sanitizer & fail-fast verification**: Checking memory safety, uninitialized
   reads, panic parity, and grammar-guided fuzzing across backends.

## Directory structure

- **`*_test.sp`**: Sapphire E2E suites with `@test` functions returning
  comparable values, plus shared helpers such as `cross_module_base.sp`.
- **`_expectations.py`**: Ground-truth registry mapping
  `{"<fixture>.sp": {"test_func": expected_value}}`. Python, Lua, and Native
  E2E harnesses all derive their fixtures from this single dictionary.
- **`native_e2e_test.py`**: Compiles every fixture in `EXPECTATIONS` via MIR
  and `sapphire-native` at `-O0` and `-O2` (with optional
  `SAPPHIRE_NATIVE_SANITIZERS=address,undefined`).
- **`native_msan_test.py`**: Scoped Clang MemorySanitizer (`-fsanitize=memory`)
  checks for optionals, padded structs, trait unions, and coroutines.
- **`native_opt_ir_test.py`**: Verifies `-O2` LLVM optimization invariants.
- **`panic_parity_test.py`**: Verifies fail-fast runtime panics match across
  Python, Lua, and Native backends.
- **`fuzz_diff.py` / `fuzz_diff_test.py`**: Deterministic grammar-guided
  differential fuzzer comparing Python and Native AOT (with optional `--asan`).

## Running integration tests

Validate every return value against `_expectations.py` across all backends:

```bash
pipenv run python -m unittest sapphire/code_gen/python_transpiler_test.py
pipenv run python -m unittest sapphire/code_gen/lua_transpiler_test.py
pipenv run python -m unittest testing/e2e/native_e2e_test.py
SAPPHIRE_NATIVE_SANITIZERS=address,undefined \
  pipenv run python -m unittest testing/e2e/native_e2e_test.py
```

Run MSan, panic parity, and differential fuzzing:

```bash
pipenv run python -m unittest testing/e2e/native_msan_test.py
pipenv run python -m unittest testing/e2e/panic_parity_test.py
pipenv run python testing/e2e/fuzz_diff.py --cases 30 --opt both --asan
```

Run fixtures through the Sapphire CLI test runner:

```bash
pipenv run sapphire test testing/e2e/ -j 0
pipenv run sapphire test testing/e2e/ -t lua -j 0
pipenv run sapphire test testing/e2e/ -t native -j 0
```
