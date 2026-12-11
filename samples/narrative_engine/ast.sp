// Core AST types and compiled StoryGraph for the Sapphire Narrative Engine.

enum ValueKind {
  Int,
  Bool,
  Str,
}

enum CompareOp {
  Eq,
  Ne,
  Lt,
  Le,
  Gt,
  Ge,
}

enum CondKind {
  Leaf,
  And,
  Or,
  Not,
}

enum StepKind {
  Say,
  LocalSet,
  WorldSet,
  CondSay,
  Jump,
}

enum DiagnosticSeverity {
  Error = "ERROR",
  Warning = "WARN",
}

struct StoryValue {
  var kind: ValueKind;
  var int_val: int = 0;
  var bool_val: bool = false;
  var str_val: String = "";
}

impl StoryValue {
  static func from_int(v: int): StoryValue {
    return StoryValue { kind = ValueKind.Int, int_val = v };
  }

  static func from_bool(v: bool): StoryValue {
    return StoryValue { kind = ValueKind.Bool, bool_val = v };
  }

  static func from_str(v: String): StoryValue {
    return StoryValue { kind = ValueKind.Str, str_val = v };
  }

  func format(): String {
    return match self.kind {
      ValueKind.Int -> String.from(self.int_val),
      ValueKind.Bool -> String.from(self.bool_val),
      ValueKind.Str -> self.str_val,
    };
  }
}

struct CondExpr {
  var kind: CondKind;
  var var_name: String = "";
  var op: CompareOp = CompareOp.Eq;
  var rhs: StoryValue = StoryValue { kind = ValueKind.Int };
  var left: Ref<CondExpr>? = none;
  var right: Ref<CondExpr>? = none;
}

impl CondExpr {
  static func leaf(name: String, op: CompareOp,
                   rhs: StoryValue): Ref<CondExpr> {
    return Ref(CondExpr {
      kind = CondKind.Leaf,
      var_name = name,
      op = op,
      rhs = copy rhs,
    });
  }

  // Deep-copies a borrowed CondExpr tree into a fresh unique Ref<CondExpr>.
  // Needed when crossing borrowed-parameter boundaries into owning structs.
  func clone_ref(): Ref<CondExpr> {
    var left_copy: Ref<CondExpr>? = none;
    if let l ?= self.left {
      left_copy = l.clone_ref();
    }
    var right_copy: Ref<CondExpr>? = none;
    if let r ?= self.right {
      right_copy = r.clone_ref();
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

  func collect_vars(var out: [String]) {
    if self.kind == CondKind.Leaf {
      if !self.var_name.empty() {
        out.push(self.var_name);
      }
      return;
    }
    if let l ?= self.left {
      l.collect_vars(out);
    }
    if let r ?= self.right {
      r.collect_vars(out);
    }
  }
}

struct Choice {
  var label: String;
  var target: String;
  var condition: Ref<CondExpr>? = none;
  var line: int = 0;
}

struct DialogueStep {
  var kind: StepKind;
  var speaker: String = "";
  var text: String = "";
  var var_name: String = "";
  var expr_text: String = "";
  var target: String = "";
  var condition: Ref<CondExpr>? = none;
  var line: int = 0;
}

struct SceneNode {
  var id: String;
  var line: int = 0;
  var steps: [DialogueStep] = [];
  var choices: [Choice] = [];
}

struct Diagnostic {
  var severity: DiagnosticSeverity;
  var line: int;
  var message: String;
}

impl Diagnostic {
  func format(): String {
    let sev = self.severity as String;
    if self.line > 0 {
      return f"[{sev}] line {self.line}: {self.message}";
    }
    return f"[{sev}] {self.message}";
  }
}

// Construction-contract story graph. External modules cannot mutate fields
// directly; parser populates via mutators before freezing in SharedRef.
struct StoryGraph {
  var entry_scene: String;
  var init_vars: [String: StoryValue];
  var init_var_order: [String];
  var scenes: [String: SceneNode];
  var scene_order: [String];
}

impl StoryGraph {
  func __init__(entry_scene: String = "") {
    self.entry_scene = entry_scene;
    self.init_vars = {};
    self.init_var_order = [];
    self.scenes = {};
    self.scene_order = [];
  }

  var func set_entry_scene(id: String) {
    self.entry_scene = id;
  }

  var func add_init_var(name: String, val: StoryValue) {
    if !self.init_vars.contains(name) {
      self.init_var_order.push(name);
    }
    self.init_vars[name] = copy val;
  }

  var func add_scene(id: String, line: int) {
    if !self.scenes.contains(id) {
      self.scene_order.push(id);
    }
    self.scenes[id] = SceneNode { id = id, line = line };
  }

  var func add_step(scene_id: String, kind: StepKind,
                    speaker: String = "", text: String = "",
                    var_name: String = "", expr_text: String = "",
                    target: String = "", cond: CondExpr? = none,
                    line: int = 0) {
    var cond_ref: Ref<CondExpr>? = none;
    if let c ?= cond {
      cond_ref = c.clone_ref();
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

  var func append_to_last_step(scene_id: String, sep: String, extra: String) {
    if var scene ?= self.scenes.get(scene_id) {
      let count = scene.steps.size();
      if count > 0 {
        if var last ?= scene.steps.get(count - 1) {
          last.text = last.text + sep + extra;
        }
      }
    }
  }

  var func add_choice(scene_id: String, label: String, target: String,
                      cond: CondExpr? = none, line: int = 0) {
    var cond_ref: Ref<CondExpr>? = none;
    if let c ?= cond {
      cond_ref = c.clone_ref();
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

  func has_scene(id: String): bool {
    return self.scenes.contains(id);
  }

  func scene_ids(): [String] {
    return copy self.scene_order;
  }

  func scene_count(): int {
    return self.scene_order.size();
  }

  func has_init_var(name: String): bool {
    return self.init_vars.contains(name);
  }
}

export {
  ValueKind,
  CompareOp,
  CondKind,
  StepKind,
  DiagnosticSeverity,
  StoryValue,
  CondExpr,
  Choice,
  DialogueStep,
  SceneNode,
  Diagnostic,
  StoryGraph,
}
