/*
 * Line-oriented .story parser with Markdown-style soft wrapping and recursive
 * boolean condition parsing into Ref<CondExpr> trees.
 */

import std.fs;

import samples.narrative_engine.ast;

export {
  parse_condition,
  parse_file,
  parse_file_shared,
  parse_literal,
  parse_source,
  parse_source_shared,
}

// Mutable cursor state carried across lines while scanning a .story script.
struct ParseState {
  var current_scene: String = "";
  var open_dialogue: bool = false;
  var pending_hard_break: bool = false;
}

impl ParseState {
  // Closes any open multi-line dialogue beat when a directive or break occurs.
  var func close_dialogue() {
    self.open_dialogue = false;
    self.pending_hard_break = false;
  }
}

// Parses a literal value (`"str"`, `true`/`false`, or integer) into StoryValue.
func parse_literal(raw: String): ast.StoryValue? {
  let trimmed = raw.strip();
  if trimmed.empty() {
    return none;
  }
  if trimmed.size() >= 2 && _starts_with(trimmed, "\"") &&
     _ends_with(trimmed, "\"") {
    return ast.StoryValue.from_str(trimmed.slice(1, trimmed.size() - 1));
  }
  if let bool_val ?= trimmed.to_bool() {
    return ast.StoryValue.from_bool(bool_val);
  }
  if let int_val ?= trimmed.to_int() {
    return ast.StoryValue.from_int(int_val);
  }
  return none;
}

// Recursive-descent condition parser producing unique Ref<CondExpr> trees.
// Checks `||`, then `&&`, then unary `!`, then leaf comparisons so standard
// boolean precedence (`!` > `&&` > `||`) holds without a separate tokenizer.
func parse_condition(raw: String): Ref<ast.CondExpr>?, String? {
  var expr_text = raw.strip();
  if expr_text.empty() {
    return none, "Empty condition expression";
  }

  while _is_wrapped_in_parens(expr_text) {
    expr_text = expr_text.slice(1, expr_text.size() - 1).strip();
  }

  if let pos ?= _find_top_level_op(expr_text, "||") {
    return _parse_binary_condition(expr_text, pos, "||", ast.CondKind.Or);
  }

  if let pos ?= _find_top_level_op(expr_text, "&&") {
    return _parse_binary_condition(expr_text, pos, "&&", ast.CondKind.And);
  }

  if _starts_with(expr_text, "!") {
    let inner_text = expr_text.slice(1).strip();
    let inner_opt, inner_err = parse_condition(inner_text);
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

  return _parse_leaf_condition(expr_text);
}

// Parses raw .story text into a StoryGraph alongside any diagnostics.
func parse_source(source: String): ast.StoryGraph?, [ast.Diagnostic] {
  var graph = ast.StoryGraph();
  let diags = _parse_into_graph(source, graph);
  if _has_parse_errors(diags) {
    return none, diags;
  }
  return graph, diags;
}

// Reads and parses a .story file from disk into an owned StoryGraph.
func parse_file(path: String): ast.StoryGraph?, [ast.Diagnostic] {
  guard let content ?= fs.read_file(path) else {
    var diags: [ast.Diagnostic] = [];
    diags.push(_make_error(0, f"Could not read story file '{path}'"));
    return none, diags;
  }
  return parse_source(content);
}

// Parses raw .story text directly into an immutable SharedRef<StoryGraph>.
func parse_source_shared(
    source: String): SharedRef<ast.StoryGraph>?, [ast.Diagnostic] {
  var graph = ast.StoryGraph();
  let diags = _parse_into_graph(source, graph);
  if _has_parse_errors(diags) {
    return none, diags;
  }
  return SharedRef(move graph), diags;
}

// Reads and parses a .story file directly into an immutable SharedRef.
func parse_file_shared(
    path: String): SharedRef<ast.StoryGraph>?, [ast.Diagnostic] {
  guard let content ?= fs.read_file(path) else {
    var diags: [ast.Diagnostic] = [];
    diags.push(_make_error(0, f"Could not read story file '{path}'"));
    return none, diags;
  }
  return parse_source_shared(content);
}

// Reports whether `text` begins with `prefix`.
func _starts_with(text: String, prefix: String): bool {
  let prefix_len = prefix.size();
  if text.size() < prefix_len {
    return false;
  }
  return text.slice(0, prefix_len) == prefix;
}

// Reports whether `text` ends with `suffix`.
func _ends_with(text: String, suffix: String): bool {
  let suffix_len = suffix.size();
  if text.size() < suffix_len {
    return false;
  }
  return text.slice(text.size() - suffix_len) == suffix;
}

// Reports whether a 1-byte string is an ASCII identifier character.
func _is_ident_char(ch: String): bool {
  let allowed =
      "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_";
  return ch.size() == 1 && allowed.contains(ch);
}

// Reports whether `name` is a non-empty ASCII identifier (`[A-Za-z0-9_]+`).
func _is_valid_ident(name: String): bool {
  if name.empty() {
    return false;
  }
  for idx in range(name.size()) {
    if !_is_ident_char(name.slice(idx, idx + 1)) {
      return false;
    }
  }
  return true;
}

// Finds a top-level (paren-depth 0, outside quotes) operator occurrence so
// operators inside string literals or grouped subexpressions are not split.
func _find_top_level_op(text: String, op: String): int? {
  var depth = 0;
  var in_quote = false;
  let op_len = op.size();
  let limit = text.size() - op_len;
  var idx = 0;
  while idx <= limit {
    let ch = text.slice(idx, idx + 1);
    if ch == "\"" {
      in_quote = !in_quote;
      idx += 1;
      continue;
    }
    if !in_quote {
      if ch == "(" {
        depth += 1;
      } else if ch == ")" {
        if depth > 0 {
          depth -= 1;
        }
      } else if depth == 0 && text.slice(idx, idx + op_len) == op {
        return idx;
      }
    }
    idx += 1;
  }
  return none;
}

// Reports whether the whole expression is wrapped in one matching `(...)` pair
// (returning false for `(a) && (b)` where depth hits 0 before the final char).
func _is_wrapped_in_parens(text: String): bool {
  if text.size() < 2 || !_starts_with(text, "(") || !_ends_with(text, ")") {
    return false;
  }
  var depth = 0;
  var in_quote = false;
  for idx in range(text.size()) {
    let ch = text.slice(idx, idx + 1);
    if ch == "\"" {
      in_quote = !in_quote;
      continue;
    }
    if !in_quote {
      if ch == "(" {
        depth += 1;
      } else if ch == ")" {
        depth -= 1;
        if depth == 0 && idx < text.size() - 1 {
          return false;
        }
      }
    }
  }
  return depth == 0;
}

// Splits a top-level binary boolean expression (`||` or `&&`) and parses both
// sides recursively into a combined Ref<CondExpr>.
func _parse_binary_condition(expr_text: String, op_pos: int, op_str: String,
                             kind: ast.CondKind): Ref<ast.CondExpr>?, String? {
  let left_str = expr_text.slice(0, op_pos).strip();
  let right_str = expr_text.slice(op_pos + op_str.size()).strip();

  let left_opt, left_err = parse_condition(left_str);
  if let err ?= left_err {
    return none, err;
  }
  let right_opt, right_err = parse_condition(right_str);
  if let err ?= right_err {
    return none, err;
  }
  guard let left_node ?= left_opt else {
    return none, f"Missing left operand for '{op_str}'";
  }
  guard let right_node ?= right_opt else {
    return none, f"Missing right operand for '{op_str}'";
  }

  let left_ref = left_node.clone_ref();
  let right_ref = right_node.clone_ref();
  return Ref(ast.CondExpr {
    kind = kind,
    left = move left_ref,
    right = move right_ref,
  }), none;
}

// Parses a leaf comparison (`var op literal`) or bare boolean flag (`flag`).
func _parse_leaf_condition(expr_text: String): Ref<ast.CondExpr>?, String? {
  // Check two-character operators before single-character `<` / `>`.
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
    if let pos ?= _find_top_level_op(expr_text, op_str) {
      let lhs = expr_text.slice(0, pos).strip();
      let rhs_str = expr_text.slice(pos + op_str.size()).strip();
      if !_is_valid_ident(lhs) {
        return none, f"Invalid variable name '{lhs}' in condition";
      }
      guard let val ?= parse_literal(rhs_str) else {
        return none, f"Invalid literal '{rhs_str}' in condition";
      }
      return ast.CondExpr.leaf(lhs, op_kinds[idx], val), none;
    }
  }

  // Bare boolean identifier shorthand, e.g. `has_key` or `!has_lantern`.
  if _is_valid_ident(expr_text) {
    let true_val = ast.StoryValue.from_bool(true);
    return ast.CondExpr.leaf(expr_text, ast.CompareOp.Eq, true_val), none;
  }
  return none, f"Malformed condition expression '{expr_text}'";
}

// Builds a parse-error Diagnostic at the given 1-based source line.
func _make_error(line: int, msg: String): ast.Diagnostic {
  return ast.Diagnostic {
    severity = ast.DiagnosticSeverity.Error,
    line = line,
    message = msg,
  };
}

// Splits a `Speaker: text` line into `(speaker, text)`, or `(none, "")` when
// the prefix before `:` is not a valid identifier.
func _split_speaker_line(trimmed: String): String?, String {
  guard let colon_pos ?= trimmed.find(":"); colon_pos > 0 else {
    return none, "";
  }
  let speaker = trimmed.slice(0, colon_pos).strip();
  if !_is_valid_ident(speaker) {
    return none, "";
  }
  let text = trimmed.slice(colon_pos + 1).strip();
  return speaker, text;
}

// Strips a trailing hard-break backslash and reports whether one was present.
func _extract_hard_break(text: String): String, bool {
  if _ends_with(text, "\\") {
    return text.slice(0, text.size() - 1).strip(), true;
  }
  return text, false;
}

// Splits a `name = expr` assignment directive into `(name, rhs)`.
func _parse_assignment(rest: String): String?, String {
  guard let eq_pos ?= rest.find("=") else {
    return none, "";
  }
  let name = rest.slice(0, eq_pos).strip();
  let rhs = rest.slice(eq_pos + 1).strip();
  if !_is_valid_ident(name) || rhs.empty() {
    return none, "";
  }
  return name, rhs;
}

// Parses a `=== scene_id ===` header line and updates `state.current_scene`.
func _parse_scene_header(trimmed: String, line_num: int,
                         var state: ParseState, var graph: ast.StoryGraph,
                         var diags: [ast.Diagnostic]) {
  state.close_dialogue();
  if !_ends_with(trimmed, "===") || trimmed.size() < 6 {
    diags.push(_make_error(line_num, "Malformed scene header"));
    return;
  }
  let scene_id = trimmed.slice(3, trimmed.size() - 3).strip();
  if !_is_valid_ident(scene_id) {
    diags.push(_make_error(line_num, f"Invalid scene identifier '{scene_id}'"));
    return;
  }
  if graph.has_scene(scene_id) {
    diags.push(_make_error(line_num, f"Duplicate scene '{scene_id}'"));
    return;
  }
  if graph.entry_scene.empty() {
    graph.set_entry_scene(scene_id);
  }
  graph.add_scene(scene_id, line_num);
  state.current_scene = scene_id;
}

// Parses a top-level `@init name = literal` declaration.
func _parse_init_directive(trimmed: String, line_num: int,
                           var state: ParseState, var graph: ast.StoryGraph,
                           var diags: [ast.Diagnostic]) {
  state.close_dialogue();
  let rest = trimmed.slice(6).strip();
  let name_opt, rhs = _parse_assignment(rest);
  guard let name ?= name_opt else {
    diags.push(_make_error(line_num, "Malformed @init directive"));
    return;
  }
  guard let val ?= parse_literal(rhs) else {
    diags.push(_make_error(line_num,
                           f"Invalid @init literal '{rhs}' for '{name}'"));
    return;
  }
  graph.add_init_var(name, val);
}

// Parses an in-scene `@local` or `@set` assignment directive.
func _parse_var_directive(trimmed: String, directive_name: String,
                          prefix_len: int, kind: ast.StepKind, line_num: int,
                          var state: ParseState, var graph: ast.StoryGraph,
                          var diags: [ast.Diagnostic]) {
  state.close_dialogue();
  if state.current_scene.empty() {
    diags.push(_make_error(line_num,
                           f"{directive_name} directive outside any scene"));
    return;
  }
  let rest = trimmed.slice(prefix_len).strip();
  let name_opt, rhs = _parse_assignment(rest);
  guard let name ?= name_opt else {
    diags.push(_make_error(line_num, f"Malformed {directive_name} directive"));
    return;
  }
  graph.add_step(
    scene_id = state.current_scene,
    kind = kind,
    var_name = name,
    expr_text = rhs,
    line = line_num
  );
}

// Parses an unconditional `-> target` scene jump directive.
func _parse_jump_directive(trimmed: String, line_num: int,
                           var state: ParseState, var graph: ast.StoryGraph,
                           var diags: [ast.Diagnostic]) {
  state.close_dialogue();
  if state.current_scene.empty() {
    diags.push(_make_error(line_num, "Jump '->' outside any scene"));
    return;
  }
  let target = trimmed.slice(2).strip();
  if !_is_valid_ident(target) {
    diags.push(_make_error(line_num, f"Invalid jump target '{target}'"));
    return;
  }
  graph.add_step(
    scene_id = state.current_scene,
    kind = ast.StepKind.Jump,
    target = target,
    line = line_num
  );
}

// Parses a `? [cond] -> Speaker: text` conditional dialogue beat.
func _parse_conditional_line(trimmed: String, line_num: int,
                             var state: ParseState, var graph: ast.StoryGraph,
                             var diags: [ast.Diagnostic]) {
  state.close_dialogue();
  if state.current_scene.empty() {
    diags.push(_make_error(line_num, "Conditional line outside any scene"));
    return;
  }
  let rest = trimmed.slice(1).strip();
  guard let open_bracket ?= rest.find("[") else {
    diags.push(_make_error(line_num, "Expected '[' in conditional line"));
    return;
  }
  guard let close_bracket ?= rest.find("]", open_bracket + 1) else {
    diags.push(_make_error(line_num, "Expected ']' in conditional line"));
    return;
  }
  let cond_str = rest.slice(open_bracket + 1, close_bracket);
  let after_bracket = rest.slice(close_bracket + 1).strip();
  if !_starts_with(after_bracket, "->") {
    diags.push(_make_error(line_num, "Expected '->' after condition"));
    return;
  }
  let body = after_bracket.slice(2).strip();
  let speaker_opt, raw_text = _split_speaker_line(body);
  guard let speaker ?= speaker_opt else {
    diags.push(_make_error(line_num,
                           "Expected 'Speaker: text' in conditional line"));
    return;
  }
  let cond_opt, cond_err = parse_condition(cond_str);
  if let err ?= cond_err {
    diags.push(_make_error(line_num, err));
    return;
  }
  guard let cond_node ?= cond_opt else {
    diags.push(_make_error(line_num, "Failed to parse condition"));
    return;
  }
  let clean_text, has_break = _extract_hard_break(raw_text);
  graph.add_step(
    scene_id = state.current_scene,
    kind = ast.StepKind.CondSay,
    speaker = speaker,
    text = clean_text,
    cond = cond_node,
    line = line_num
  );
  state.open_dialogue = true;
  state.pending_hard_break = has_break;
}

// Parses a `* "Label" [optional cond] -> target` choice directive.
func _parse_choice_directive(trimmed: String, line_num: int,
                             var state: ParseState, var graph: ast.StoryGraph,
                             var diags: [ast.Diagnostic]) {
  state.close_dialogue();
  if state.current_scene.empty() {
    diags.push(_make_error(line_num, "Choice '*' outside any scene"));
    return;
  }
  let rest = trimmed.slice(1).strip();
  if !_starts_with(rest, "\"") {
    diags.push(_make_error(line_num, "Expected quoted label after '*'"));
    return;
  }
  guard let end_quote ?= rest.find("\"", 1) else {
    diags.push(_make_error(line_num, "Unterminated choice label quote"));
    return;
  }
  let label = rest.slice(1, end_quote);
  var after_label = rest.slice(end_quote + 1).strip();
  var cond_ref: Ref<ast.CondExpr>?;

  if _starts_with(after_label, "[") {
    guard let close_bracket ?= after_label.find("]", 1) else {
      diags.push(_make_error(line_num, "Unterminated choice condition"));
      return;
    }
    let cond_str = after_label.slice(1, close_bracket);
    let parsed_cond, cond_err = parse_condition(cond_str);
    if let err ?= cond_err {
      diags.push(_make_error(line_num, err));
      return;
    }
    if let cond_node ?= parsed_cond {
      cond_ref = cond_node.clone_ref();
    }
    after_label = after_label.slice(close_bracket + 1).strip();
  }

  if !_starts_with(after_label, "->") {
    diags.push(_make_error(line_num, "Expected '->' in choice directive"));
    return;
  }
  let target = after_label.slice(2).strip();
  if !_is_valid_ident(target) {
    diags.push(_make_error(line_num, f"Invalid choice target '{target}'"));
    return;
  }

  if let cond_node ?= cond_ref {
    graph.add_choice(
      scene_id = state.current_scene,
      label = label,
      target = target,
      cond = cond_node,
      line = line_num
    );
  } else {
    graph.add_choice(
      scene_id = state.current_scene,
      label = label,
      target = target,
      line = line_num
    );
  }
}

// Appends a soft-wrapped or hard-broken continuation line onto the active beat.
func _append_continuation(trimmed: String, var state: ParseState,
                          var graph: ast.StoryGraph) {
  let sep = state.pending_hard_break ? "\n" : " ";
  let clean_cont, has_break = _extract_hard_break(trimmed);
  graph.append_to_last_step(state.current_scene, sep, clean_cont);
  state.pending_hard_break = has_break;
}

// Handles non-directive lines: indented continuations (protecting literal
// colons), new `Speaker: text` lines, and unindented soft-wrap continuations.
func _parse_dialogue_or_continuation(raw: String, trimmed: String,
                                     line_num: int, var state: ParseState,
                                     var graph: ast.StoryGraph,
                                     var diags: [ast.Diagnostic]) {
  // Check 2-space indentation before Speaker detection so wrapped narration
  // containing a literal colon (e.g. "time: 12:00") stays part of the beat.
  if state.open_dialogue && _starts_with(raw, "  ") {
    _append_continuation(trimmed, state, graph);
    return;
  }

  let speaker_opt, raw_text = _split_speaker_line(trimmed);
  if let speaker ?= speaker_opt {
    if state.current_scene.empty() {
      diags.push(_make_error(line_num, "Dialogue line outside any scene"));
      return;
    }
    let clean_text, has_break = _extract_hard_break(raw_text);
    graph.add_step(
      scene_id = state.current_scene,
      kind = ast.StepKind.Say,
      speaker = speaker,
      text = clean_text,
      line = line_num
    );
    state.open_dialogue = true;
    state.pending_hard_break = has_break;
    return;
  }

  if state.open_dialogue {
    _append_continuation(trimmed, state, graph);
    return;
  }

  diags.push(_make_error(line_num, f"Unrecognized story line: '{trimmed}'"));
}

// Scans every line of a .story script and populates `graph`, collecting all
// syntax diagnostics instead of failing on the first error.
func _parse_into_graph(source: String,
                       var graph: ast.StoryGraph): [ast.Diagnostic] {
  var diags: [ast.Diagnostic] = [];
  var state = ParseState {};
  let lines = source.split("\n");

  for idx in range(lines.size()) {
    let line_num = idx + 1;
    var raw = lines[idx];
    if _ends_with(raw, "\r") {
      raw = raw.slice(0, raw.size() - 1);
    }
    let trimmed = raw.strip();

    // Blank lines and comments both terminate any open dialogue beat.
    if trimmed.empty() || _starts_with(trimmed, "#") {
      state.close_dialogue();
      continue;
    }

    if _starts_with(trimmed, "===") {
      _parse_scene_header(trimmed, line_num, state, graph, diags);
    } else if _starts_with(trimmed, "@init ") {
      _parse_init_directive(trimmed, line_num, state, graph, diags);
    } else if _starts_with(trimmed, "@local ") {
      _parse_var_directive(
        trimmed, "@local", 7, ast.StepKind.LocalSet, line_num,
        state, graph, diags
      );
    } else if _starts_with(trimmed, "@set ") {
      _parse_var_directive(
        trimmed, "@set", 5, ast.StepKind.WorldSet, line_num,
        state, graph, diags
      );
    } else if _starts_with(trimmed, "->") {
      _parse_jump_directive(trimmed, line_num, state, graph, diags);
    } else if _starts_with(trimmed, "?") {
      _parse_conditional_line(trimmed, line_num, state, graph, diags);
    } else if _starts_with(trimmed, "*") {
      _parse_choice_directive(trimmed, line_num, state, graph, diags);
    } else {
      _parse_dialogue_or_continuation(
        raw, trimmed, line_num, state, graph, diags
      );
    }
  }

  return diags;
}

// Returns true when any diagnostic in `diags` has Error severity.
func _has_parse_errors(diags: [ast.Diagnostic]): bool {
  for diag in diags {
    if diag.severity == ast.DiagnosticSeverity.Error {
      return true;
    }
  }
  return false;
}
