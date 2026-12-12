/*
 * Condition evaluator, mutation evaluator, and `{var}` text interpolator.
 */

import std.math;

import samples.narrative_engine.ast;
import samples.narrative_engine.parser;
import samples.narrative_engine.state;

export {
  eval_condition,
  eval_local_mutation,
  eval_mutation,
  eval_value_expr,
  interpolate,
}

// Evaluates a recursive CondExpr tree against any @arena_safe StateReader,
// short-circuiting `&&` and `||` so skipped branches do not evaluate.
func eval_condition(expr: ast.CondExpr,
                    reader: state.StateReader): bool?, String? {
  if expr.kind == ast.CondKind.Leaf {
    return _eval_leaf(expr, reader);
  }
  if expr.kind == ast.CondKind.Not {
    guard let inner ?= expr.left else {
      return none, "Missing operand for '!'";
    }
    let result, err = eval_condition(inner, reader);
    if let err_msg ?= err {
      return none, err_msg;
    }
    guard let flag ?= result else {
      return none, "Empty result from '!'";
    }
    return !flag, none;
  }
  if expr.kind == ast.CondKind.And {
    return _eval_short_circuit_binary(expr, reader, false, "&&");
  }
  if expr.kind == ast.CondKind.Or {
    return _eval_short_circuit_binary(expr, reader, true, "||");
  }
  return none, "Unsupported condition kind";
}

// Evaluates a mutation RHS: literal, variable reference, or binary integer
// arithmetic (`lhs (+|-|*|/) rhs`) with divide-by-zero protection.
func eval_value_expr(rhs: String,
                     reader: state.StateReader): ast.StoryValue?, String? {
  let trimmed = rhs.strip();
  if let literal ?= parser.parse_literal(trimmed) {
    return literal, none;
  }

  let ops: [String] = [" + ", " - ", " * ", " / "];
  for op in ops {
    if let pos ?= trimmed.find(op) {
      return _eval_arithmetic_expr(trimmed, pos, op, reader);
    }
  }
  return _resolve_atom(trimmed, reader);
}

// Evaluates a `@set` expression against `world` and updates `target` in place.
func eval_mutation(target: String, rhs: String,
                   var world: state.WorldState): String? {
  let val_opt, err = eval_value_expr(rhs, world);
  if let err_msg ?= err {
    return err_msg;
  }
  guard let val ?= val_opt else {
    return f"Failed to evaluate expression '{rhs}'";
  }
  return world.apply_set(target, val);
}

// Evaluates a `@local` expression and writes it into the CoW `layer`.
func eval_local_mutation(target: String, rhs: String,
                         var layer: state.StateLayer): String? {
  let val_opt, err = eval_value_expr(rhs, layer);
  if let err_msg ?= err {
    return err_msg;
  }
  guard let val ?= val_opt else {
    return f"Failed to evaluate @local expression '{rhs}'";
  }
  layer.set_local(target, val);
  return none;
}

// Replaces `{var}` placeholders using any @arena_safe StateReader, leaving
// unknown placeholders or unclosed braces intact.
func interpolate(text: String, reader: state.StateReader): String {
  var out = "";
  var pos = 0;
  while pos < text.size() {
    guard let open_brace ?= text.find("{", pos) else {
      out += text.slice(pos);
      break;
    }
    guard let close_brace ?= text.find("}", open_brace + 1) else {
      out += text.slice(pos);
      break;
    }
    out += text.slice(pos, open_brace);
    let name = text.slice(open_brace + 1, close_brace).strip();
    if let val ?= reader.get_value(name) {
      out += val.format();
    } else {
      out += text.slice(open_brace, close_brace + 1);
    }
    pos = close_brace + 1;
  }
  return out;
}

// Applies a CompareOp to two integers using an exhaustive match expression.
func _compare_ints(lhs: int, rhs: int, op: ast.CompareOp): bool {
  return match op {
    ast.CompareOp.Eq -> lhs == rhs,
    ast.CompareOp.Ne -> lhs != rhs,
    ast.CompareOp.Lt -> lhs < rhs,
    ast.CompareOp.Le -> lhs <= rhs,
    ast.CompareOp.Gt -> lhs > rhs,
    ast.CompareOp.Ge -> lhs >= rhs,
  };
}

// Evaluates a single variable-to-literal comparison with runtime type checks.
func _eval_leaf(expr: ast.CondExpr,
                reader: state.StateReader): bool?, String? {
  guard let actual ?= reader.get_value(expr.var_name) else {
    return none, f"Undefined variable '{expr.var_name}' in condition";
  }
  if actual.kind != expr.rhs.kind {
    return none, f"Type mismatch comparing variable '{expr.var_name}'";
  }
  if actual.kind == ast.ValueKind.Int {
    return _compare_ints(actual.int_val, expr.rhs.int_val, expr.op), none;
  }
  if actual.kind == ast.ValueKind.Bool {
    if expr.op == ast.CompareOp.Eq {
      return actual.bool_val == expr.rhs.bool_val, none;
    }
    if expr.op == ast.CompareOp.Ne {
      return actual.bool_val != expr.rhs.bool_val, none;
    }
    return none, f"Ordering comparison not valid for bool '{expr.var_name}'";
  }
  if expr.op == ast.CompareOp.Eq {
    return actual.str_val == expr.rhs.str_val, none;
  }
  if expr.op == ast.CompareOp.Ne {
    return actual.str_val != expr.rhs.str_val, none;
  }
  return none, f"Ordering comparison not valid for String '{expr.var_name}'";
}

// Evaluates `&&` (short_circuit_on = false) or `||` (short_circuit_on = true).
func _eval_short_circuit_binary(expr: ast.CondExpr, reader: state.StateReader,
                                short_circuit_on: bool,
                                op_label: String): bool?, String? {
  guard let left_expr ?= expr.left else {
    return none, f"Missing left operand for '{op_label}'";
  }
  guard let right_expr ?= expr.right else {
    return none, f"Missing right operand for '{op_label}'";
  }
  let left_res, left_err = eval_condition(left_expr, reader);
  if let err_msg ?= left_err {
    return none, err_msg;
  }
  guard let left_bool ?= left_res else {
    return none, f"Empty left result for '{op_label}'";
  }
  if left_bool == short_circuit_on {
    return short_circuit_on, none;
  }
  return eval_condition(right_expr, reader);
}

// Resolves a single expression operand as either a literal or a state variable.
func _resolve_atom(token: String,
                   reader: state.StateReader): ast.StoryValue?, String? {
  let trimmed = token.strip();
  if let literal ?= parser.parse_literal(trimmed) {
    return literal, none;
  }
  if let val ?= reader.get_value(trimmed) {
    return val, none;
  }
  return none, f"Undefined variable or literal '{trimmed}'";
}

// Evaluates a binary integer arithmetic operation, guarding against division
// by zero via `std.math.safe_div`.
func _eval_arithmetic_expr(trimmed: String, op_pos: int, op: String,
                           reader: state.StateReader):
    ast.StoryValue?, String? {
  let left_str = trimmed.slice(0, op_pos).strip();
  let right_str = trimmed.slice(op_pos + op.size()).strip();

  let left_opt, left_err = _resolve_atom(left_str, reader);
  if let err_msg ?= left_err {
    return none, err_msg;
  }
  let right_opt, right_err = _resolve_atom(right_str, reader);
  if let err_msg ?= right_err {
    return none, err_msg;
  }
  guard let left_val ?= left_opt else {
    return none, "Missing left arithmetic operand";
  }
  guard let right_val ?= right_opt else {
    return none, "Missing right arithmetic operand";
  }
  if left_val.kind != ast.ValueKind.Int ||
     right_val.kind != ast.ValueKind.Int {
    return none, f"Arithmetic '{op.strip()}' requires integer operands";
  }

  if op == " + " {
    return ast.StoryValue.from_int(left_val.int_val + right_val.int_val), none;
  }
  if op == " - " {
    return ast.StoryValue.from_int(left_val.int_val - right_val.int_val), none;
  }
  if op == " * " {
    return ast.StoryValue.from_int(left_val.int_val * right_val.int_val), none;
  }
  guard let quotient ?= math.safe_div(left_val.int_val, right_val.int_val)
  else {
    return none, "Division by zero in @set expression";
  }
  return ast.StoryValue.from_int(quotient), none;
}
