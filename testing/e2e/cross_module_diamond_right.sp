/*
 * Right branch of diamond import graph for E2E module parity testing.
 */

import cross_module_reexport_lib;

export {
  RightItem,
  make_right_key,
}

struct RightItem {
  var weight: int;
}

impl cross_module_reexport_lib.Describable for RightItem {
  func describe(): int {
    return self.weight * 2;
  }
}

func make_right_key(): cross_module_reexport_lib.SharedKey {
  return cross_module_reexport_lib.SharedKey.Second;
}
