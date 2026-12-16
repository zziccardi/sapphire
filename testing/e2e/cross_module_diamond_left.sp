/*
 * Left branch of diamond import graph for E2E module parity testing.
 */

import cross_module_reexport_lib;

export {
  LeftItem,
  make_left_key,
}

struct LeftItem {
  var score: int;
}

impl cross_module_reexport_lib.Describable for LeftItem {
  func describe(): int {
    return self.score + 10;
  }
}

func make_left_key(): cross_module_reexport_lib.SharedKey {
  return cross_module_reexport_lib.SharedKey.First;
}
