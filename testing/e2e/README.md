# Cross-backend integration tests

## Overview
This directory contains end-to-end (e2e) integration tests used to verify runtime behavior and consistency across Sapphire's target transpiler backends (**Python** and **Lua 5.1**).

## Scope & purpose
Unlike compiler and parser unit tests (located in [`sapphire/`](../../sapphire)), which test internal AST construction, type-checker diagnostics, and syntax-parsing rules, the integration tests in this directory serve a specific end-to-end purpose:

1. **Cross-backend consistency**: Ensuring that a Sapphire program (`.sp`) transpiles and executes with identical runtime behavior and return values when targeted to Python and Lua 5.1.
2. **Ground-truth verification**: Matching function outputs against ground-truth expectations defined in [`_expectations.py`](_expectations.py).
3. **Language feature coverage**: Providing concise, readable benchmark cases for every Sapphire language construct that requires backend code generation.

## Directory structure
- **`*_test.sp`**: Sapphire source files containing `@test` annotated functions that return comparable values (scalars, strings, structures), alongside shared helper modules such as `cross_module_base.sp`.
- **`_expectations.py`**: Central ground-truth registry mapping `{"<fixture>.sp": {"test_func": expected_value}}`. Both Python and Lua test harnesses validate their execution against this dictionary.

## Running integration tests
Run the `unittest` harnesses to validate every return value against
`_expectations.py`:
```bash
pipenv run python -m unittest sapphire/code_gen/python_transpiler_test.py
pipenv run python -m unittest sapphire/code_gen/lua_transpiler_test.py
```
You can also run the fixtures through the Sapphire CLI as a compile-and-execute
smoke check (note: `sapphire test` verifies compilation and non-crashing
execution only and does not compare return values against `_expectations.py`):
```bash
pipenv run sapphire test testing/e2e/
pipenv run sapphire test testing/e2e/ -t lua
```
