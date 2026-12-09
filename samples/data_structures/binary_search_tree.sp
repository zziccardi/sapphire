/*
 * Binary Search Tree (BST) in Sapphire
 *
 * Ownership & Design Notes:
 * - Standard `struct`s in Sapphire must have finite inline size, so child
 *   links use `Ref<TreeNode>?` (unique heap ownership).
 * - Using `Ref<TreeNode>?` keeps `BinarySearchTree` self-contained without
 *   requiring callers to pass `var arena: Arena`.
 * - Methods on `TreeNode` (`left_child.insert(value)`) leverage transparent
 *   dereferencing of `Ref<TreeNode>` to borrow the inner `TreeNode` as `self`,
 *   avoiding passing move-only `Ref<TreeNode>` handles by value.
 * - Tradeoffs vs. `proto` in an `Arena`:
 *   1. `Ref<T>` is move-only, so tree traversal and insertion borrow nodes in
 *      place via `if let` / `if var` instead of copying node pointers.
 *   2. Parent pointers (`var parent: TreeNode?`) or node-detaching rotations
 *      are not supported with unique `Ref<T>` alone (Sapphire's `move` only
 *      takes identifiers, not struct fields like `move self.root`); use
 *      `proto` in an `Arena` when re-linking nodes is required.
 *
 * TODO: Parameterize over `<T: Comparable>` once Sapphire supports trait
 * bounds on generic type parameters; uses concrete `int` for now.
 */

export {
  BinarySearchTree,
}

struct TreeNode {
  var value: int;
  var left: Ref<TreeNode>?;
  var right: Ref<TreeNode>?;
}

func make_node(value: int): Ref<TreeNode> {
  return Ref(TreeNode { value = value, left = none, right = none });
}

impl TreeNode {
  var func insert(value: int): bool {
    if value == self.value {
      return false;
    }
    if value < self.value {
      if var left_child ?= self.left {
        return left_child.insert(value);
      }
      self.left = make_node(value);
      return true;
    }
    if var right_child ?= self.right {
      return right_child.insert(value);
    }
    self.right = make_node(value);
    return true;
  }

  func contains(target: int): bool {
    if target == self.value {
      return true;
    }
    if target < self.value {
      if let left_child ?= self.left {
        return left_child.contains(target);
      }
      return false;
    }
    if let right_child ?= self.right {
      return right_child.contains(target);
    }
    return false;
  }

  func min_value(): int {
    if let left_child ?= self.left {
      return left_child.min_value();
    }
    return self.value;
  }

  func collect_inorder(var out: [int]) {
    if let left_child ?= self.left {
      left_child.collect_inorder(out);
    }
    let _ = out.push(self.value);
    if let right_child ?= self.right {
      right_child.collect_inorder(out);
    }
  }
}

struct BinarySearchTree {
  var root: Ref<TreeNode>?;
  var count: int;
}

impl BinarySearchTree {
  func __init__() {
    self.root = none;
    self.count = 0;
  }

  func size(): int {
    return self.count;
  }

  func empty(): bool {
    return self.count == 0;
  }

  var func insert(value: int): bool {
    if var root_node ?= self.root {
      let inserted = root_node.insert(value);
      if inserted {
        self.count += 1;
      }
      return inserted;
    }
    self.root = make_node(value);
    self.count = 1;
    return true;
  }

  func contains(target: int): bool {
    if let root_node ?= self.root {
      return root_node.contains(target);
    }
    return false;
  }

  func min_value(): int? {
    if let root_node ?= self.root {
      return root_node.min_value();
    }
    return none;
  }

  func inorder(): [int] {
    var result: [int] = [];
    if let root_node ?= self.root {
      root_node.collect_inorder(result);
    }
    return result;
  }
}

func main() {
  var bst = BinarySearchTree();
  for val in [50, 30, 70, 20, 40, 60, 80] {
    let _ = bst.insert(val);
  }

  let sorted = bst.inorder().map(x -> String.from(x)).join(", ");
  print(f"BST inorder ({bst.size()}): [{sorted}]");

  if let min_val ?= bst.min_value() {
    print(f"Minimum value: {min_val}");
  }
}
