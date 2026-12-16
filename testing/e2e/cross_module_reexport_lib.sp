/*
 * Helper library for testing cross-module generic functions, re-exports,
 * export aliases, and diamond module imports.
 */

import cross_module_base;

export {
  cross_module_base.BaseActor,
  identity_val,
  swap_pair,
  base_helper as aliased_helper,
  SharedKey,
  Describable,
}

enum SharedKey {
  First = 1,
  Second = 2,
}

trait Describable {
  func describe(): int;
}

func identity_val<T>(val: T): T {
  return copy val;
}

func swap_pair<T>(var first: T, var second: T) {
  let tmp = copy first;
  first = copy second;
  second = copy tmp;
}

func base_helper(num: int): int {
  return num * 3 + 1;
}
