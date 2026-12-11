// Condition evaluator, mutation evaluator, and {var} text interpolator.

import std.math;
import samples.narrative_engine.ast;
import samples.narrative_engine.parser;
import samples.narrative_engine.state;

func compare_ints(lhs: int, rhs: int, op: ast.CompareOp): bool {
  return match op {
    ast.CompareOp.Eq -> lhs == rhs,
    ast.CompareOp.Ne -> lhs != rhs,
    ast.CompareOp.Lt -> lhs < rhs,
    ast.CompareOp.Le -> lhs <= rhs,
    ast.CompareOp.Gt -> lhs > rhs,
    ast.CompareOp.Ge -> lhs >= rhs,
  };
}

func eval_leaf(expr: ast.CondExpr,
               reader: state.StateReader): bool?, String? {
  guard let actual ?= reader.get_value(expr.var_name) else {
    return none, f"Undefined variable '{expr.var_name}' in condition";
  }
  if actual.kind != expr.rhs.kind {
    return none, f"Type mismatch comparing variable '{expr.var_name}'";
  }
  if actual.kind == ast.ValueKind.Int {
    return compare_ints(actual.int_val, expr.rhs.int_val, expr.op), none;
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

// Evaluates a recursive CondExpr tree against any @arena_safe StateReader.
func eval_condition(expr: ast.CondExpr,
                    reader: state.StateReader): bool?, String? {
  if expr.kind == ast.CondKind.Leaf {
    return eval_leaf(expr, reader);
  }
  if expr.kind == ast.CondKind.Not {
    guard let inner ?= expr.left else {
      return none, "Missing operand for '!'";
    }
    let res, err = eval_condition(inner, reader);
    if let e ?= err {
      return none, e;
    }
    guard let b ?= res else {
      return none, "Empty result from '!'";
    }
    return !b, none;
  }
  if expr.kind == ast.CondKind.And {
    guard let l ?= expr.left else {
      return none, "Missing left operand for '&&'";
    }
    guard let r ?= expr.right else {
      return none, "Missing right operand for '&&'";
    }
    let l_res, l_err = eval_condition(l, reader);
    if let e ?= l_err {
      return none, e;
    }
    guard let lb ?= l_res else {
      return none, "Empty left result for '&&'";
    }
    if !lb {
      return false, none;
    }
    return eval_condition(r, reader);
  }
  if expr.kind == ast.CondKind.Or {
    guard let l ?= expr.left else {
      return none, "Missing left operand for '||'";
    }
    guard let r ?= expr.right else {
      return none, "Missing right operand for '||'";
    }
    let l_res, l_err = eval_condition(l, reader);
    if let e ?= l_err {
      return none, e;
    }
    guard let lb ?= l_res else {
      return none, "Empty left result for '||'";
    }
    if lb {
      return true, none;
    }
    return eval_condition(r, reader);
  }
  return none, "Unsupported condition kind";
}

func resolve_atom(token: String,
                  reader: state.StateReader): ast.StoryValue?, String? {
  let s = token.strip();
  if let lit ?= parser.parse_literal(s) {
    return lit, none;
  }
  if let val ?= reader.get_value(s) {
    return val, none;
  }
  return none, f"Undefined variable or literal '{s}'";
}

// Evaluates a mutation RHS: literal, variable, or `a (+|-|*|/) b`.
func eval_value_expr(rhs: String,
                     reader: state.StateReader): ast.StoryValue?, String? {
  let s = rhs.strip();
  if let lit ?= parser.parse_literal(s) {
    return lit, none;
  }
  let ops: [String] = [" + ", " - ", " * ", " / "];
  for op in ops {
    if let pos ?= s.find(op) {
      let left_str = s.slice(0, pos).strip();
      let right_str = s.slice(pos + op.size()).strip();
      let lv_opt, l_err = resolve_atom(left_str, reader);
      if let e ?= l_err {
        return none, e;
      }
      let rv_opt, r_err = resolve_atom(right_str, reader);
      if let e ?= r_err {
        return none, e;
      }
      guard let lv ?= lv_opt else {
        return none, "Missing left arithmetic operand";
      }
      guard let rv ?= rv_opt else {
        return none, "Missing right arithmetic operand";
      }
      if lv.kind != ast.ValueKind.Int || rv.kind != ast.ValueKind.Int {
        return none, f"Arithmetic '{op.strip()}' requires integer operands";
      }
      if op == " + " {
        return ast.StoryValue.from_int(lv.int_val + rv.int_val), none;
      }
      if op == " - " {
        return ast.StoryValue.from_int(lv.int_val - rv.int_val), none;
      }
      if op == " * " {
        return ast.StoryValue.from_int(lv.int_val * rv.int_val), none;
      }
      guard let quot ?= math.safe_div(lv.int_val, rv.int_val) else {
        return none, "Division by zero in @set expression";
      }
      return ast.StoryValue.from_int(quot), none;
    }
  }
  return resolve_atom(s, reader);
}

func eval_mutation(target: String, rhs: String,
                   var world: state.WorldState): String? {
  let val_opt, err = eval_value_expr(rhs, world);
  if let e ?= err {
    return e;
  }
  guard let val ?= val_opt else {
    return f"Failed to evaluate expression '{rhs}'";
  }
  return world.apply_set(target, val);
}

func eval_local_mutation(target: String, rhs: String,
                         var layer: state.StateLayer): String? {
  let val_opt, err = eval_value_expr(rhs, layer);
  if let e ?= err {
    return e;
  }
  guard let val ?= val_opt else {
    return f"Failed to evaluate @local expression '{rhs}'";
  }
  layer.set_local(target, val);
  return none;
}

// Replaces `{var}` tokens using any @arena_safe StateReader.
func interpolate(text: String, reader: state.StateReader): String {
  var out = "";
  var pos = 0;
  while pos < text.size() {
    guard let open_b ?= text.find("{", pos) else {
      out = out + text.slice(pos);
      break;
    }
    guard let close_b ?= text.find("}", open_b + 1) else {
      out = out + text.slice(pos);
      break;
    }
    out = out + text.slice(pos, open_b);
    let name = text.slice(open_b + 1, close_b).strip();
    if let val ?= reader.get_value(name) {
      out = out + val.format();
    } else {
      out = out + text.slice(open_b, close_b + 1);
    }
    pos = close_b + 1;
  }
  return out;
}

export {
  eval_condition,
  eval_value_expr,
  eval_mutation,
  eval_local_mutation,
  interpolate,
}
