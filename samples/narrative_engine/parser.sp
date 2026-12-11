// Line-oriented .story parser with Markdown-style soft wrapping and
// recursive boolean condition parsing into Ref<CondExpr> trees.

import std.fs;
import samples.narrative_engine.ast;

func starts_with(s: String, prefix: String): bool {
  let plen = prefix.size();
  if s.size() < plen {
    return false;
  }
  return s.slice(0, plen) == prefix;
}

func ends_with(s: String, suffix: String): bool {
  let slen = suffix.size();
  if s.size() < slen {
    return false;
  }
  return s.slice(s.size() - slen) == suffix;
}

func is_ident_char(ch: String): bool {
  let allowed =
      "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_";
  return ch.size() == 1 && allowed.contains(ch);
}

func is_valid_ident(name: String): bool {
  if name.empty() {
    return false;
  }
  for i in range(name.size()) {
    if !is_ident_char(name.slice(i, i + 1)) {
      return false;
    }
  }
  return true;
}

func parse_literal(raw: String): ast.StoryValue? {
  let s = raw.strip();
  if s.empty() {
    return none;
  }
  if s.size() >= 2 && starts_with(s, "\"") && ends_with(s, "\"") {
    return ast.StoryValue.from_str(s.slice(1, s.size() - 1));
  }
  if let b ?= s.to_bool() {
    return ast.StoryValue.from_bool(b);
  }
  if let n ?= s.to_int() {
    return ast.StoryValue.from_int(n);
  }
  return none;
}

// Finds a top-level (paren-depth 0, outside quotes) operator occurrence.
func find_top_level_op(text: String, op: String): int? {
  var depth = 0;
  var in_quote = false;
  let oplen = op.size();
  let limit = text.size() - oplen;
  var i = 0;
  while i <= limit {
    let ch = text.slice(i, i + 1);
    if ch == "\"" {
      in_quote = !in_quote;
      i = i + 1;
      continue;
    }
    if !in_quote {
      if ch == "(" {
        depth = depth + 1;
      } else if ch == ")" {
        if depth > 0 {
          depth = depth - 1;
        }
      } else if depth == 0 && text.slice(i, i + oplen) == op {
        return i;
      }
    }
    i = i + 1;
  }
  return none;
}

func is_wrapped_in_parens(s: String): bool {
  if s.size() < 2 || !starts_with(s, "(") || !ends_with(s, ")") {
    return false;
  }
  var depth = 0;
  var in_quote = false;
  for i in range(s.size()) {
    let ch = s.slice(i, i + 1);
    if ch == "\"" {
      in_quote = !in_quote;
      continue;
    }
    if !in_quote {
      if ch == "(" {
        depth = depth + 1;
      } else if ch == ")" {
        depth = depth - 1;
        if depth == 0 && i < s.size() - 1 {
          return false;
        }
      }
    }
  }
  return depth == 0;
}

func parse_leaf_condition(s: String): Ref<ast.CondExpr>?, String? {
  let ops: [String] = ["==", "!=", "<=", ">=", "<", ">"];
  let op_kinds: [ast.CompareOp] = [
    ast.CompareOp.Eq,
    ast.CompareOp.Ne,
    ast.CompareOp.Le,
    ast.CompareOp.Ge,
    ast.CompareOp.Lt,
    ast.CompareOp.Gt,
  ];

  for idx in range(ops.size()) {
    let op_str = ops[idx];
    if let pos ?= find_top_level_op(s, op_str) {
      let lhs = s.slice(0, pos).strip();
      let rhs_str = s.slice(pos + op_str.size()).strip();
      if !is_valid_ident(lhs) {
        return none, f"Invalid variable name '{lhs}' in condition";
      }
      guard let val ?= parse_literal(rhs_str) else {
        return none, f"Invalid literal '{rhs_str}' in condition";
      }
      return ast.CondExpr.leaf(lhs, op_kinds[idx], val), none;
    }
  }

  // Bare boolean identifier shorthand, e.g. `has_key` or `!has_lantern`.
  if is_valid_ident(s) {
    let true_val = ast.StoryValue.from_bool(true);
    return ast.CondExpr.leaf(s, ast.CompareOp.Eq, true_val), none;
  }
  return none, f"Malformed condition expression '{s}'";
}

// Recursive-descent condition parser producing unique Ref<CondExpr> trees.
func parse_condition(raw: String): Ref<ast.CondExpr>?, String? {
  var s = raw.strip();
  if s.empty() {
    return none, "Empty condition expression";
  }

  while is_wrapped_in_parens(s) {
    s = s.slice(1, s.size() - 1).strip();
  }

  if let pos ?= find_top_level_op(s, "||") {
    let left_str = s.slice(0, pos).strip();
    let right_str = s.slice(pos + 2).strip();
    let l_opt, l_err = parse_condition(left_str);
    if let err ?= l_err {
      return none, err;
    }
    let r_opt, r_err = parse_condition(right_str);
    if let err ?= r_err {
      return none, err;
    }
    guard let l_node ?= l_opt else {
      return none, "Missing left operand for '||'";
    }
    guard let r_node ?= r_opt else {
      return none, "Missing right operand for '||'";
    }
    let l_ref = l_node.clone_ref();
    let r_ref = r_node.clone_ref();
    return Ref(ast.CondExpr {
      kind = ast.CondKind.Or,
      left = move l_ref,
      right = move r_ref,
    }), none;
  }

  if let pos ?= find_top_level_op(s, "&&") {
    let left_str = s.slice(0, pos).strip();
    let right_str = s.slice(pos + 2).strip();
    let l_opt, l_err = parse_condition(left_str);
    if let err ?= l_err {
      return none, err;
    }
    let r_opt, r_err = parse_condition(right_str);
    if let err ?= r_err {
      return none, err;
    }
    guard let l_node ?= l_opt else {
      return none, "Missing left operand for '&&'";
    }
    guard let r_node ?= r_opt else {
      return none, "Missing right operand for '&&'";
    }
    let l_ref = l_node.clone_ref();
    let r_ref = r_node.clone_ref();
    return Ref(ast.CondExpr {
      kind = ast.CondKind.And,
      left = move l_ref,
      right = move r_ref,
    }), none;
  }

  if starts_with(s, "!") {
    let inner_str = s.slice(1).strip();
    let inner_opt, inner_err = parse_condition(inner_str);
    if let err ?= inner_err {
      return none, err;
    }
    guard let inner_node ?= inner_opt else {
      return none, "Missing operand for '!'";
    }
    let inner_ref = inner_node.clone_ref();
    return Ref(ast.CondExpr {
      kind = ast.CondKind.Not,
      left = move inner_ref,
    }), none;
  }

  return parse_leaf_condition(s);
}

func make_error(line: int, msg: String): ast.Diagnostic {
  return ast.Diagnostic {
    severity = ast.DiagnosticSeverity.Error,
    line = line,
    message = msg,
  };
}

// Checks whether a line has a Speaker: prefix (returns speaker, text).
func split_speaker_line(trimmed: String): String?, String {
  guard let colon_pos ?= trimmed.find(":") else {
    return none, "";
  }
  if colon_pos == 0 {
    return none, "";
  }
  let speaker = trimmed.slice(0, colon_pos).strip();
  if !is_valid_ident(speaker) {
    return none, "";
  }
  let text = trimmed.slice(colon_pos + 1).strip();
  return speaker, text;
}

// Strips a trailing hard-break backslash and reports whether one was present.
func extract_hard_break(text: String): String, bool {
  if ends_with(text, "\\") {
    return text.slice(0, text.size() - 1).strip(), true;
  }
  return text, false;
}

func parse_assignment(rest: String): String?, String {
  guard let eq_pos ?= rest.find("=") else {
    return none, "";
  }
  let name = rest.slice(0, eq_pos).strip();
  let rhs = rest.slice(eq_pos + 1).strip();
  if !is_valid_ident(name) || rhs.empty() {
    return none, "";
  }
  return name, rhs;
}

func parse_into_graph(source: String,
                      var graph: ast.StoryGraph): [ast.Diagnostic] {
  var diags: [ast.Diagnostic] = [];
  var current_scene = "";
  var open_dialogue = false;
  var pending_hard_break = false;

  let lines = source.split("\n");
  for idx in range(lines.size()) {
    let line_num = idx + 1;
    var raw = lines[idx];
    if ends_with(raw, "\r") {
      raw = raw.slice(0, raw.size() - 1);
    }
    let trimmed = raw.strip();

    // Blank line terminates any open dialogue beat.
    if trimmed.empty() {
      open_dialogue = false;
      pending_hard_break = false;
      continue;
    }

    // Comment line.
    if starts_with(trimmed, "#") {
      open_dialogue = false;
      pending_hard_break = false;
      continue;
    }

    // Scene header: === scene_id ===
    if starts_with(trimmed, "===") {
      open_dialogue = false;
      pending_hard_break = false;
      if !ends_with(trimmed, "===") || trimmed.size() < 6 {
        diags.push(make_error(line_num, "Malformed scene header"));
        continue;
      }
      let scene_id = trimmed.slice(3, trimmed.size() - 3).strip();
      if !is_valid_ident(scene_id) {
        diags.push(make_error(line_num,
                              f"Invalid scene identifier '{scene_id}'"));
        continue;
      }
      if graph.has_scene(scene_id) {
        diags.push(make_error(line_num, f"Duplicate scene '{scene_id}'"));
        continue;
      }
      if graph.entry_scene.empty() {
        graph.set_entry_scene(scene_id);
      }
      graph.add_scene(scene_id, line_num);
      current_scene = scene_id;
      continue;
    }

    // Top-level world initialization: @init name = literal
    if starts_with(trimmed, "@init ") {
      open_dialogue = false;
      pending_hard_break = false;
      let rest = trimmed.slice(6).strip();
      let name_opt, rhs = parse_assignment(rest);
      guard let name ?= name_opt else {
        diags.push(make_error(line_num, "Malformed @init directive"));
        continue;
      }
      guard let val ?= parse_literal(rhs) else {
        diags.push(make_error(line_num,
                              f"Invalid @init literal '{rhs}' for '{name}'"));
        continue;
      }
      graph.add_init_var(name, val);
      continue;
    }

    // Scene-local variable: @local name = expr
    if starts_with(trimmed, "@local ") {
      open_dialogue = false;
      pending_hard_break = false;
      if current_scene.empty() {
        diags.push(make_error(line_num, "@local directive outside any scene"));
        continue;
      }
      let rest = trimmed.slice(7).strip();
      let name_opt, rhs = parse_assignment(rest);
      guard let name ?= name_opt else {
        diags.push(make_error(line_num, "Malformed @local directive"));
        continue;
      }
      graph.add_step(
        scene_id = current_scene,
        kind = ast.StepKind.LocalSet,
        var_name = name,
        expr_text = rhs,
        line = line_num
      );
      continue;
    }

    // World variable mutation: @set name = expr
    if starts_with(trimmed, "@set ") {
      open_dialogue = false;
      pending_hard_break = false;
      if current_scene.empty() {
        diags.push(make_error(line_num, "@set directive outside any scene"));
        continue;
      }
      let rest = trimmed.slice(5).strip();
      let name_opt, rhs = parse_assignment(rest);
      guard let name ?= name_opt else {
        diags.push(make_error(line_num, "Malformed @set directive"));
        continue;
      }
      graph.add_step(
        scene_id = current_scene,
        kind = ast.StepKind.WorldSet,
        var_name = name,
        expr_text = rhs,
        line = line_num
      );
      continue;
    }

    // Jump directive: -> target
    if starts_with(trimmed, "->") {
      open_dialogue = false;
      pending_hard_break = false;
      if current_scene.empty() {
        diags.push(make_error(line_num, "Jump '->' outside any scene"));
        continue;
      }
      let target = trimmed.slice(2).strip();
      if !is_valid_ident(target) {
        diags.push(make_error(line_num, f"Invalid jump target '{target}'"));
        continue;
      }
      graph.add_step(
        scene_id = current_scene,
        kind = ast.StepKind.Jump,
        target = target,
        line = line_num
      );
      continue;
    }

    // Conditional dialogue: ? [cond] -> Speaker: text
    if starts_with(trimmed, "?") {
      open_dialogue = false;
      pending_hard_break = false;
      if current_scene.empty() {
        diags.push(make_error(line_num, "Conditional line outside any scene"));
        continue;
      }
      let rest = trimmed.slice(1).strip();
      guard let open_b ?= rest.find("[") else {
        diags.push(make_error(line_num, "Expected '[' in conditional line"));
        continue;
      }
      guard let close_b ?= rest.find("]", open_b + 1) else {
        diags.push(make_error(line_num, "Expected ']' in conditional line"));
        continue;
      }
      let cond_str = rest.slice(open_b + 1, close_b);
      let after_b = rest.slice(close_b + 1).strip();
      if !starts_with(after_b, "->") {
        diags.push(make_error(line_num, "Expected '->' after condition"));
        continue;
      }
      let body = after_b.slice(2).strip();
      let speaker_opt, raw_text = split_speaker_line(body);
      guard let speaker ?= speaker_opt else {
        diags.push(make_error(line_num,
                              "Expected 'Speaker: text' in conditional line"));
        continue;
      }
      let cond_opt, cond_err = parse_condition(cond_str);
      if let err ?= cond_err {
        diags.push(make_error(line_num, err));
        continue;
      }
      guard let cond_node ?= cond_opt else {
        diags.push(make_error(line_num, "Failed to parse condition"));
        continue;
      }
      let clean_text, has_break = extract_hard_break(raw_text);
      graph.add_step(
        scene_id = current_scene,
        kind = ast.StepKind.CondSay,
        speaker = speaker,
        text = clean_text,
        cond = cond_node,
        line = line_num
      );
      open_dialogue = true;
      pending_hard_break = has_break;
      continue;
    }

    // Choice directive: * "Label" [optional cond] -> target
    if starts_with(trimmed, "*") {
      open_dialogue = false;
      pending_hard_break = false;
      if current_scene.empty() {
        diags.push(make_error(line_num, "Choice '*' outside any scene"));
        continue;
      }
      let rest = trimmed.slice(1).strip();
      if !starts_with(rest, "\"") {
        diags.push(make_error(line_num, "Expected quoted label after '*'"));
        continue;
      }
      guard let end_q ?= rest.find("\"", 1) else {
        diags.push(make_error(line_num, "Unterminated choice label quote"));
        continue;
      }
      let label = rest.slice(1, end_q);
      var after_label = rest.slice(end_q + 1).strip();
      var cond_ref: Ref<ast.CondExpr>? = none;
      if starts_with(after_label, "[") {
        guard let close_b ?= after_label.find("]", 1) else {
          diags.push(make_error(line_num, "Unterminated choice condition"));
          continue;
        }
        let cond_str = after_label.slice(1, close_b);
        let parsed_cond, cond_err = parse_condition(cond_str);
        if let err ?= cond_err {
          diags.push(make_error(line_num, err));
          continue;
        }
        if let c_node ?= parsed_cond {
          cond_ref = c_node.clone_ref();
        }
        after_label = after_label.slice(close_b + 1).strip();
      }
      if !starts_with(after_label, "->") {
        diags.push(make_error(line_num, "Expected '->' in choice directive"));
        continue;
      }
      let target = after_label.slice(2).strip();
      if !is_valid_ident(target) {
        diags.push(make_error(line_num, f"Invalid choice target '{target}'"));
        continue;
      }
      if let c_node ?= cond_ref {
        graph.add_choice(
          scene_id = current_scene,
          label = label,
          target = target,
          cond = c_node,
          line = line_num
        );
      } else {
        graph.add_choice(
          scene_id = current_scene,
          label = label,
          target = target,
          line = line_num
        );
      }
      continue;
    }

    // Continuation line when indented by 2+ spaces while a dialogue beat is
    // open (protects literal colons inside wrapped narration).
    let is_indented_cont = open_dialogue && starts_with(raw, "  ");
    if is_indented_cont {
      var sep = " ";
      if pending_hard_break {
        sep = "\n";
      }
      let clean_cont, has_break = extract_hard_break(trimmed);
      graph.append_to_last_step(current_scene, sep, clean_cont);
      pending_hard_break = has_break;
      continue;
    }

    // New Speaker: dialogue line.
    let spk_opt, raw_text = split_speaker_line(trimmed);
    if let speaker ?= spk_opt {
      if current_scene.empty() {
        diags.push(make_error(line_num, "Dialogue line outside any scene"));
        continue;
      }
      let clean_text, has_break = extract_hard_break(raw_text);
      graph.add_step(
        scene_id = current_scene,
        kind = ast.StepKind.Say,
        speaker = speaker,
        text = clean_text,
        line = line_num
      );
      open_dialogue = true;
      pending_hard_break = has_break;
      continue;
    }

    // Unindented soft-wrap continuation of the preceding dialogue line.
    if open_dialogue {
      var sep = " ";
      if pending_hard_break {
        sep = "\n";
      }
      let clean_cont, has_break = extract_hard_break(trimmed);
      graph.append_to_last_step(current_scene, sep, clean_cont);
      pending_hard_break = has_break;
      continue;
    }

    diags.push(make_error(line_num, f"Unrecognized story line: '{trimmed}'"));
  }

  return diags;
}

func has_parse_errors(diags: [ast.Diagnostic]): bool {
  for d in diags {
    if d.severity == ast.DiagnosticSeverity.Error {
      return true;
    }
  }
  return false;
}

func parse_source(source: String): ast.StoryGraph?, [ast.Diagnostic] {
  var graph = ast.StoryGraph();
  let diags = parse_into_graph(source, graph);
  if has_parse_errors(diags) {
    return none, diags;
  }
  return graph, diags;
}

func parse_file(path: String): ast.StoryGraph?, [ast.Diagnostic] {
  guard let content ?= fs.read_file(path) else {
    var diags: [ast.Diagnostic] = [];
    diags.push(make_error(0, f"Could not read story file '{path}'"));
    return none, diags;
  }
  return parse_source(content);
}

func parse_source_shared(
    source: String): SharedRef<ast.StoryGraph>?, [ast.Diagnostic] {
  var graph = ast.StoryGraph();
  let diags = parse_into_graph(source, graph);
  if has_parse_errors(diags) {
    return none, diags;
  }
  return SharedRef(move graph), diags;
}

func parse_file_shared(
    path: String): SharedRef<ast.StoryGraph>?, [ast.Diagnostic] {
  guard let content ?= fs.read_file(path) else {
    var diags: [ast.Diagnostic] = [];
    diags.push(make_error(0, f"Could not read story file '{path}'"));
    return none, diags;
  }
  return parse_source_shared(content);
}

export {
  parse_file,
  parse_source,
  parse_file_shared,
  parse_source_shared,
  parse_condition,
  parse_literal,
}
