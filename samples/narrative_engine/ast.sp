/*
 * Core AST types, recursive Ref<CondExpr> boolean trees, and compiled
 * StoryGraph for the Sapphire Narrative & Dialogue Engine.
 */

export {
  Choice,
  CompareOp,
  CondExpr,
  CondKind,
  Diagnostic,
  DiagnosticSeverity,
  DialogueStep,
  SceneNode,
  StepKind,
  StoryGraph,
  StoryValue,
  ValueKind,
}

// Runtime type discriminator for typed story variables and literals.
enum ValueKind {
  Int,
  Bool,
  Str,
}

// Binary comparison operator supported in leaf condition expressions.
enum CompareOp {
  Eq,
  Ne,
  Lt,
  Le,
  Gt,
  Ge,
}

// Node kind discriminator for the recursive boolean condition AST.
enum CondKind {
  Leaf,
  And,
  Or,
  Not,
}

// Ordered execution step types contained inside a parsed scene body.
enum StepKind {
  Say,
  LocalSet,
  WorldSet,
  CondSay,
  Jump,
}

// String-backed severity tag printed directly in structured diagnostics.
enum DiagnosticSeverity {
  Error = "ERROR",
  Warning = "WARN",
}

// Tagged value representing an int, bool, or String in story state and ASTs.
struct StoryValue {
  var kind: ValueKind;
  var int_val: int = 0;
  var bool_val: bool = false;
  var str_val: String = "";
}

impl StoryValue {
  // Constructs an integer StoryValue.
  static func from_int(value: int): StoryValue {
    return StoryValue { kind = ValueKind.Int, int_val = value };
  }

  // Constructs a boolean StoryValue.
  static func from_bool(value: bool): StoryValue {
    return StoryValue { kind = ValueKind.Bool, bool_val = value };
  }

  // Constructs a string StoryValue.
  static func from_str(value: String): StoryValue {
    return StoryValue { kind = ValueKind.Str, str_val = value };
  }

  // Formats the stored value for `{var}` dialogue interpolation.
  func format(): String {
    return match self.kind {
      ValueKind.Int  -> f"{self.int_val}",
      ValueKind.Bool -> f"{self.bool_val}",
      ValueKind.Str  -> self.str_val,
    };
  }
}

// Recursive boolean expression node boxed via Ref<CondExpr> to break inline
// struct self-containment cycles.
struct CondExpr {
  var kind: CondKind;
  var var_name: String = "";
  var op: CompareOp = CompareOp.Eq;
  var rhs: StoryValue = StoryValue { kind = ValueKind.Int };
  var left: Ref<CondExpr>?;
  var right: Ref<CondExpr>?;
}

impl CondExpr {
  // Builds a single leaf comparison comparing `name` against `rhs`.
  static func leaf(name: String, op: CompareOp,
                   rhs: StoryValue): Ref<CondExpr> {
    return Ref(CondExpr {
      kind = CondKind.Leaf,
      var_name = name,
      op = op,
      rhs = copy rhs,
    });
  }

  // Deep-copies a borrowed CondExpr tree into a fresh unique Ref<CondExpr>
  // because move-only Ref handles cannot be implicitly moved out of borrows.
  func clone_ref(): Ref<CondExpr> {
    var left_copy: Ref<CondExpr>?;
    if let left_node ?= self.left {
      left_copy = left_node.clone_ref();
    }
    var right_copy: Ref<CondExpr>?;
    if let right_node ?= self.right {
      right_copy = right_node.clone_ref();
    }
    return Ref(CondExpr {
      kind = self.kind,
      var_name = self.var_name,
      op = self.op,
      rhs = copy self.rhs,
      left = move left_copy,
      right = move right_copy,
    });
  }

  // Appends every variable name referenced in this expression tree to `out`.
  func collect_vars(var out: [String]) {
    if self.kind == CondKind.Leaf {
      if !self.var_name.empty() {
        out.push(self.var_name);
      }
      return;
    }
    if let left_node ?= self.left {
      left_node.collect_vars(out);
    }
    if let right_node ?= self.right {
      right_node.collect_vars(out);
    }
  }
}

// Interactive player choice presented at the end of a scene.
struct Choice {
  var label: String;
  var target: String;
  var condition: Ref<CondExpr>?;
  var line: int = 0;
}

// Single parsed dialogue beat, variable assignment, or jump inside a scene.
struct DialogueStep {
  var kind: StepKind;
  var speaker: String = "";
  var text: String = "";
  var var_name: String = "";
  var expr_text: String = "";
  var target: String = "";
  var condition: Ref<CondExpr>?;
  var line: int = 0;
}

// Parsed scene containing its ordered steps and outgoing player choices.
struct SceneNode {
  var id: String;
  var line: int = 0;
  var steps: [DialogueStep] = [];
  var choices: [Choice] = [];
}

// Line-numbered parse or static validation message.
struct Diagnostic {
  var severity: DiagnosticSeverity;
  var line: int;
  var message: String;
}

impl Diagnostic {
  // Formats the diagnostic as `[SEVERITY] line N: message` (or omits line 0).
  func format(): String {
    let severity_tag = self.severity as String;
    if self.line > 0 {
      return f"[{severity_tag}] line {self.line}: {self.message}";
    }
    return f"[{severity_tag}] {self.message}";
  }
}

// Construction-contract story graph. External modules cannot mutate fields
// directly; the parser populates it via mutators before freezing in SharedRef.
struct StoryGraph {
  var entry_scene: String;
  var init_vars: [String: StoryValue];
  var init_var_order: [String];
  var scenes: [String: SceneNode];
  var scene_order: [String];
}

impl StoryGraph {
  // Initializes an empty story graph with an optional entry scene ID.
  func __init__(entry_scene: String = "") {
    self.entry_scene = entry_scene;
    self.init_vars = {};
    self.init_var_order = [];
    self.scenes = {};
    self.scene_order = [];
  }

  // Records the entry scene ID executed first when playback begins.
  var func set_entry_scene(id: String) {
    self.entry_scene = id;
  }

  // Declares or updates a persistent `@init` world variable while preserving
  // first-declaration order for deterministic iteration.
  var func add_init_var(name: String, value: StoryValue) {
    if !self.init_vars.contains(name) {
      self.init_var_order.push(name);
    }
    self.init_vars[name] = copy value;
  }

  // Registers a scene node by ID while recording its source declaration order.
  var func add_scene(id: String, line: int) {
    if !self.scenes.contains(id) {
      self.scene_order.push(id);
    }
    self.scenes[id] = SceneNode { id = id, line = line };
  }

  // Appends a DialogueStep to `scene_id`, cloning any optional condition tree.
  var func add_step(scene_id: String, kind: StepKind,
                    speaker: String = "", text: String = "",
                    var_name: String = "", expr_text: String = "",
                    target: String = "", cond: CondExpr? = none,
                    line: int = 0) {
    var cond_ref: Ref<CondExpr>?;
    if let cond_expr ?= cond {
      cond_ref = cond_expr.clone_ref();
    }
    if var scene ?= self.scenes.get(scene_id) {
      scene.steps.push(DialogueStep {
        kind = kind,
        speaker = speaker,
        text = text,
        var_name = var_name,
        expr_text = expr_text,
        target = target,
        condition = move cond_ref,
        line = line,
      });
    }
  }

  // Appends wrapped continuation text onto the most recently added dialogue
  // beat in `scene_id` with a space (soft wrap) or newline (hard break).
  var func append_to_last_step(scene_id: String, sep: String, extra: String) {
    if var scene ?= self.scenes.get(scene_id) {
      let count = scene.steps.size();
      if count > 0 {
        if var last ?= scene.steps.get(count - 1) {
          last.text += sep + extra;
        }
      }
    }
  }

  // Appends a player Choice to `scene_id`, cloning any gating condition tree.
  var func add_choice(scene_id: String, label: String, target: String,
                      cond: CondExpr? = none, line: int = 0) {
    var cond_ref: Ref<CondExpr>?;
    if let cond_expr ?= cond {
      cond_ref = cond_expr.clone_ref();
    }
    if var scene ?= self.scenes.get(scene_id) {
      scene.choices.push(Choice {
        label = label,
        target = target,
        condition = move cond_ref,
        line = line,
      });
    }
  }

  // Reports whether a scene with the given ID exists in the graph.
  func has_scene(id: String): bool {
    return self.scenes.contains(id);
  }

  // Returns a copy of all scene IDs in declaration order.
  func scene_ids(): [String] {
    return copy self.scene_order;
  }

  // Returns the number of scenes defined in the story graph.
  func scene_count(): int {
    return self.scene_order.size();
  }

  // Reports whether a persistent `@init` world variable has been declared.
  func has_init_var(name: String): bool {
    return self.init_vars.contains(name);
  }
}
