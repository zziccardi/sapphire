"""Python closure nonlocal analysis, loop boxing, and lifted lambda codegen.

Extracted from `sapphire/code_gen/python_stmt_lifting.py`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sapphire.parser.ast import (
  AssignmentNode,
  ASTNode,
  BlockNode,
  CallNode,
  ForNode,
  FuncDeclNode,
  GuardStmtNode,
  IdentifierNode,
  IfNode,
  LambdaNode,
  MoveNode,
  VarDeclNode,
  WhileNode,
)

if TYPE_CHECKING:
  from sapphire.code_gen.python_transpiler import (
    PythonTranspiler as _PythonTranspilerBase,
  )
else:
  _PythonTranspilerBase = object


class PythonClosureAnalysisMixin(_PythonTranspilerBase):
  """Analyzes Python closure captures and emits lifted lambda helpers."""

  def scoped_function_state(self):
    """Snapshots/restores shared emitter state plus Python per-function fields.
    """
    from contextlib import contextmanager

    from sapphire.code_gen.base_transpiler import BaseTranspiler

    @contextmanager
    def _ctx():
      saved = (
        self._current_func_globals,
        self._loop_vars_stack,
        self._plain_local_containers,
        self._current_return_types,
        self._current_coro_yield_type,
      )
      self._current_func_globals = set()
      self._loop_vars_stack = []
      self._plain_local_containers = set()
      self._current_return_types = []
      self._current_coro_yield_type = None
      try:
        with BaseTranspiler.scoped_function_state(self):
          yield
      finally:
        (
          self._current_func_globals,
          self._loop_vars_stack,
          self._plain_local_containers,
          self._current_return_types,
          self._current_coro_yield_type,
        ) = saved

    return _ctx()

  def _find_assigned_nonlocals(
    self, node: Any, local_params: set[str] | None = None
  ) -> set[str]:
    """Finds enclosing function-local Python var names assigned within *node*
    (including implicit writebacks from `var` arguments and mutable
    `if var`/`guard var` unwraps).
    """
    if not self._lexical_scopes:
      return set()
    outer_raws: set[str] = set()
    for scope in self._lexical_scopes:
      outer_raws.update(scope)
    outer_raws.difference_update(self._var_param_boxes.keys())
    if not outer_raws:
      return set()

    param_raws = set(local_params) if local_params else set()
    assigned_py: set[str] = set()

    def _mark_nonlocal(raw_name: str, inner_locals: set[str]) -> None:
      if (
        raw_name in outer_raws
        and raw_name not in inner_locals
        and raw_name not in param_raws
      ):
        py_n = self._resolve_var_name(raw_name)
        if py_n not in self._current_func_globals and "[" not in py_n:
          assigned_py.add(py_n)

    def _walk(n: Any, inner_locals: set[str]) -> None:
      if n is None:
        return
      if isinstance(n, list):
        for item in n:
          _walk(item, inner_locals)
        return
      if isinstance(n, FuncDeclNode):
        return
      if isinstance(n, LambdaNode):
        lam_locals = set(inner_locals)
        for p in n.parameters:
          lam_locals.add(p.name)
        _walk(n.body, lam_locals)
        return
      if isinstance(n, BlockNode):
        blk = set(inner_locals)
        for s in n.statements:
          _walk(s, blk)
        return
      if isinstance(n, VarDeclNode):
        for e in n.exprs or []:
          _walk(e, inner_locals)
        for name in n.names:
          inner_locals.add(name)
        return
      if isinstance(n, IfNode):
        br = set(inner_locals)
        for b in n.bindings:
          _walk(b.expr, br)
          if (
            b.is_unwrap and b.is_mutable and isinstance(b.expr, IdentifierNode)
          ):
            _mark_nonlocal(b.expr.name, br)
          for name in b.let_names or [b.let_name]:
            if name:
              br.add(name)
        if n.condition:
          _walk(n.condition, br)
        _walk(n.then_block, set(br))
        if n.else_block:
          _walk(n.else_block, set(inner_locals))
        return
      if isinstance(n, ForNode):
        _walk(n.iterable, inner_locals)
        lp = set(inner_locals)
        if n.val_var:
          lp.add(n.val_var)
        if n.key_var:
          lp.add(n.key_var)
        _walk(n.block, lp)
        return
      if isinstance(n, WhileNode):
        _walk(n.condition, inner_locals)
        _walk(n.block, set(inner_locals))
        return
      if isinstance(n, GuardStmtNode):
        for cl in n.clauses:
          if cl.binding:
            _walk(cl.binding.expr, inner_locals)
            if (
              cl.binding.is_unwrap
              and cl.binding.is_mutable
              and isinstance(cl.binding.expr, IdentifierNode)
            ):
              _mark_nonlocal(cl.binding.expr.name, inner_locals)
            for name in cl.binding.let_names or [cl.binding.let_name]:
              if name:
                inner_locals.add(name)
          elif cl.condition:
            _walk(cl.condition, inner_locals)
        _walk(n.else_block, set(inner_locals))
        return
      if isinstance(n, AssignmentNode):
        for t in n.targets:
          if isinstance(t, IdentifierNode):
            _mark_nonlocal(t.name, inner_locals)
      elif isinstance(n, CallNode):
        for var_arg in self._get_call_mutated_ident_args(n):
          if isinstance(var_arg, IdentifierNode):
            _mark_nonlocal(var_arg.name, inner_locals)
      if isinstance(n, ASTNode):
        for k, v in n.iter_fields():
          if k.startswith("_"):
            continue
          if isinstance(v, list):
            for item in v:
              _walk(item, inner_locals)
          elif isinstance(v, ASTNode):
            _walk(v, inner_locals)

    _walk(node, set(param_raws))
    return assigned_py

  def _mark_closure_boxed_loop_decls(self, block: Any) -> None:
    """Marks loop-local `var` declarations mutated by nested closures so they
    are allocated as per-iteration 1-element mutable cells.
    """
    if block is None:
      return

    # Python closures bind loop variables by cell reference across iterations;
    # boxing mutated loop-local `var` bindings into per-iteration 1-element
    # lists ensures each iteration's closure mutates its own independent cell.
    def _find_mutated_in_lambda(
      n: Any, active_decls: dict[str, tuple[int, int]], shadowed: set[str]
    ) -> None:
      # Stop at nested `FuncDeclNode` boundaries because Sapphire named
      # functions cannot capture enclosing locals.
      if n is None or isinstance(n, FuncDeclNode):
        return
      if isinstance(n, list):
        for item in n:
          _find_mutated_in_lambda(item, active_decls, shadowed)
        return
      if isinstance(n, LambdaNode):
        lam_sh = set(shadowed)
        for p in n.parameters:
          lam_sh.add(p.name)
        _find_mutated_in_lambda(n.body, active_decls, lam_sh)
        return
      if isinstance(n, BlockNode):
        blk_sh = set(shadowed)
        for s in n.statements:
          _find_mutated_in_lambda(s, active_decls, blk_sh)
        return
      if isinstance(n, VarDeclNode):
        for e in n.exprs or []:
          _find_mutated_in_lambda(e, active_decls, shadowed)
        for name in n.names:
          shadowed.add(name)
        return
      if isinstance(n, IfNode):
        br_sh = set(shadowed)
        for b in n.bindings:
          _find_mutated_in_lambda(b.expr, active_decls, br_sh)
          if (
            b.is_unwrap
            and b.is_mutable
            and isinstance(b.expr, IdentifierNode)
            and b.expr.name in active_decls
            and b.expr.name not in br_sh
          ):
            self._closure_boxed_decls.add(active_decls[b.expr.name])
          for name in b.let_names or [b.let_name]:
            if name:
              br_sh.add(name)
        if n.condition:
          _find_mutated_in_lambda(n.condition, active_decls, br_sh)
        _find_mutated_in_lambda(n.then_block, active_decls, set(br_sh))
        if n.else_block:
          _find_mutated_in_lambda(n.else_block, active_decls, set(shadowed))
        return
      if isinstance(n, GuardStmtNode):
        for cl in n.clauses:
          if cl.binding:
            _find_mutated_in_lambda(cl.binding.expr, active_decls, shadowed)
            if (
              cl.binding.is_unwrap
              and cl.binding.is_mutable
              and isinstance(cl.binding.expr, IdentifierNode)
            ):
              raw = cl.binding.expr.name
              if raw in active_decls and raw not in shadowed:
                self._closure_boxed_decls.add(active_decls[raw])
            for name in cl.binding.let_names or [cl.binding.let_name]:
              if name:
                shadowed.add(name)
          elif cl.condition:
            _find_mutated_in_lambda(cl.condition, active_decls, shadowed)
        _find_mutated_in_lambda(n.else_block, active_decls, set(shadowed))
        return
      if isinstance(n, ForNode):
        _find_mutated_in_lambda(n.iterable, active_decls, shadowed)
        lp_sh = set(shadowed)
        if n.val_var:
          lp_sh.add(n.val_var)
        if n.key_var:
          lp_sh.add(n.key_var)
        _find_mutated_in_lambda(n.block, active_decls, lp_sh)
        return
      if isinstance(n, AssignmentNode):
        for t in n.targets:
          if (
            isinstance(t, IdentifierNode)
            and t.name in active_decls
            and t.name not in shadowed
          ):
            self._closure_boxed_decls.add(active_decls[t.name])
      elif isinstance(n, CallNode):
        for var_arg in self._get_call_var_slot_args(n):
          if (
            isinstance(var_arg, IdentifierNode)
            and var_arg.name in active_decls
            and var_arg.name not in shadowed
          ):
            self._closure_boxed_decls.add(active_decls[var_arg.name])
      if isinstance(n, ASTNode):
        for k, v in n.iter_fields():
          if k.startswith("_"):
            continue
          if isinstance(v, (ASTNode, list)):
            _find_mutated_in_lambda(v, active_decls, shadowed)

    def _scan_loop(n: Any, active_decls: dict[str, tuple[int, int]]) -> None:
      if n is None or isinstance(n, FuncDeclNode):
        return
      if isinstance(n, list):
        for item in n:
          _scan_loop(item, active_decls)
        return
      if isinstance(n, LambdaNode):
        lam_sh = {p.name for p in n.parameters}
        _find_mutated_in_lambda(n.body, active_decls, lam_sh)
        return
      if isinstance(n, BlockNode):
        blk_decls = dict(active_decls)
        for s in n.statements:
          _scan_loop(s, blk_decls)
        return
      if isinstance(n, VarDeclNode):
        for e in n.exprs or []:
          _scan_loop(e, active_decls)
        for idx, name in enumerate(n.names):
          if n.is_mutable:
            active_decls[name] = (id(n), idx)
          else:
            active_decls.pop(name, None)
        return
      if isinstance(n, IfNode):
        br_decls = dict(active_decls)
        for b in n.bindings:
          _scan_loop(b.expr, br_decls)
          for name in b.let_names or [b.let_name]:
            if name:
              br_decls.pop(name, None)
        if n.condition:
          _scan_loop(n.condition, br_decls)
        _scan_loop(n.then_block, dict(br_decls))
        if n.else_block:
          _scan_loop(n.else_block, dict(active_decls))
        return
      if isinstance(n, ForNode):
        _scan_loop(n.iterable, active_decls)
        lp_decls = dict(active_decls)
        if n.val_var:
          lp_decls.pop(n.val_var, None)
        if n.key_var:
          lp_decls.pop(n.key_var, None)
        _scan_loop(n.block, lp_decls)
        return
      if isinstance(n, ASTNode):
        for k, v in n.iter_fields():
          if k.startswith("_"):
            continue
          if isinstance(v, (ASTNode, list)):
            _scan_loop(v, active_decls)

    _scan_loop(block, {})

  def _find_captured_loop_vars(
    self, node: Any, local_params: set[str] | None = None
  ) -> list[str]:
    """Finds loop-local Python var names referenced inside a lambda body."""
    if not self._loop_vars_stack:
      return []
    all_loop_vars: list[str] = []
    seen_lv: set[str] = set()
    for frame in self._loop_vars_stack:
      for v in frame:
        if v not in seen_lv:
          seen_lv.add(v)
          all_loop_vars.append(v)
    if not all_loop_vars:
      return []

    param_raws = set(local_params) if local_params else set()
    param_pys = {self._mangle_name(p) for p in param_raws}
    referenced_pys: set[str] = set()

    def _walk(n: Any, inner_locals: set[str]) -> None:
      if n is None:
        return
      if isinstance(n, FuncDeclNode):
        return
      if isinstance(n, LambdaNode):
        for cap in n.captures:
          if cap.name not in inner_locals and cap.name not in param_raws:
            if cap.name in self._var_param_boxes:
              referenced_pys.add(self._var_param_boxes[cap.name])
            else:
              referenced_pys.add(self._resolve_var_name(cap.name))
        lam = set(inner_locals)
        for p in n.parameters:
          lam.add(p.name)
        for cap in n.captures:
          lam.add(cap.name)
        _walk(n.body, lam)
        return
      if isinstance(n, BlockNode):
        blk = set(inner_locals)
        for s in n.statements:
          _walk(s, blk)
        return
      if isinstance(n, VarDeclNode):
        for e in n.exprs or []:
          _walk(e, inner_locals)
        for name in n.names:
          inner_locals.add(name)
        return
      if isinstance(n, (IdentifierNode, MoveNode)):
        if n.name not in inner_locals and n.name not in param_raws:
          if n.name in self._var_param_boxes:
            referenced_pys.add(self._var_param_boxes[n.name])
          else:
            referenced_pys.add(self._resolve_var_name(n.name))
        return
      if isinstance(n, ASTNode):
        for k, v in n.iter_fields():
          if k.startswith("_"):
            continue
          if isinstance(v, list):
            for item in v:
              _walk(item, inner_locals)
          elif isinstance(v, ASTNode):
            _walk(v, inner_locals)

    _walk(node, set(param_raws))
    return [
      v for v in all_loop_vars if v in referenced_pys and v not in param_pys
    ]

  def _collect_explicit_py_captures(
    self, node: LambdaNode
  ) -> list[tuple[str, str]]:
    """Returns `(param_name, arg_expr)` pairs for `[move x, copy y]` in Python.

    Also records moved outer variables so RAII drop-flag nulling stays accurate.
    """
    from sapphire.semantics.types import (
      EnumType,
      OptionalType,
      PrimitiveType,
      RangeType,
      SharedRefType,
      StringType,
      WeakRefType,
    )

    if not node.captures:
      return []
    cap_info = (
      self.semantic_context.get_closure_captures(node)
      if self.semantic_context is not None
      else None
    )
    cap_types = cap_info.captured_types if cap_info is not None else {}
    pairs: list[tuple[str, str]] = []
    for cap in node.captures:
      mangled = self._mangle_name(cap.name)
      src_expr = self._resolve_var_name(cap.name)
      if cap.mode == "move":
        self._record_move(mangled)
        pairs.append((mangled, src_expr))
        continue
      cap_t = cap_types.get(cap.name)
      base_t = cap_t.base_type if isinstance(cap_t, OptionalType) else cap_t
      if isinstance(base_t, SharedRefType):
        arg_expr = f"_sapphire_retain_shared_ref({src_expr})"
      elif isinstance(
        base_t, (PrimitiveType, StringType, EnumType, RangeType, WeakRefType)
      ):
        arg_expr = src_expr
      else:
        arg_expr = f"_sapphire_copy({src_expr})"
      pairs.append((mangled, arg_expr))
    return pairs

  def _prepare_py_lambda_captures(
    self, node: LambdaNode, param_raw_names: set[str]
  ) -> tuple[list[str], str, set[str]]:
    """Collects ordered wrapper captures, arg string, and explicit names."""
    explicit_pairs = self._collect_explicit_py_captures(node)
    explicit_arg_map = dict(explicit_pairs)
    caps = self._find_captured_loop_vars(node.body, param_raw_names)
    sref_caps = self._find_captured_shared_refs(node)
    sref_cap_set = set(sref_caps)
    bound_caps = [name for name, _ in explicit_pairs]
    for c_name in (*caps, *sref_caps):
      if c_name not in bound_caps:
        bound_caps.append(c_name)
    cap_arg_str = ", ".join(
      explicit_arg_map[c]
      if c in explicit_arg_map
      else (f"_sapphire_retain_shared_ref({c})" if c in sref_cap_set else c)
      for c in bound_caps
    )
    return bound_caps, cap_arg_str, set(explicit_arg_map.keys())

  def _lambda_needs_py_lifting(self, node: LambdaNode) -> bool:
    """Returns True when *node* should lower via `_emit_lifted_lambda`.

    Routing all block-bodied, liftable-bodied, and capture-bearing lambdas
    (explicit `[move]`/`[copy]` captures, loop-variable snapshots, and
    implicitly retained `SharedRef` captures) through `_emit_lifted_lambda`
    eliminates the duplicate double-IIFE capture path in `visit_LambdaNode`
    while keeping module-scope hoisting and inline `lambda` for capture-free
    expression lambdas.
    """
    if (
      isinstance(node.body, BlockNode)
      or bool(node.captures)
      or self._contains_liftable_expr(node.body, include_moves=False)
    ):
      return True
    param_raw_names = {p.name for p in node.parameters}
    return bool(
      self._find_captured_loop_vars(node.body, param_raw_names)
      or self._find_captured_shared_refs(node)
    )

  def _emit_lifted_lambda(self, node: LambdaNode) -> str:
    params = [self._mangle_name(p.name) for p in node.parameters]
    explicit_cap_raws = {c.name for c in node.captures}
    param_raw_names = {p.name for p in node.parameters} | explicit_cap_raws
    from sapphire.code_gen.base_transpiler import is_coroutine_func
    from sapphire.semantics.types import CoroutineType, FunctionType

    lam_t = self.get_inferred_type(node)
    is_coro = is_coroutine_func(node) or (
      isinstance(lam_t, FunctionType)
      and isinstance(lam_t.return_type, CoroutineType)
    )

    bound_caps, cap_arg_str, explicit_mangled = (
      self._prepare_py_lambda_captures(node, param_raw_names)
    )
    make_fn = ""
    assigned_nonlocals = self._find_assigned_nonlocals(
      node.body, param_raw_names
    )
    assigned_globals = self._find_assigned_globals(
      node.body, local_params=set(params) | explicit_mangled
    )
    # Any outer local that is NOT a global uses nonlocal; globals that are not
    # shadowed use global.
    assigned_globals = assigned_globals - assigned_nonlocals

    hoist_to_module = (
      not bound_caps
      and not assigned_nonlocals
      and self._can_hoist_lambda(node, is_coro=is_coro)
    )
    if hoist_to_module:
      hoist_idx = len(self._hoisted_lambdas) + 1
      fn_name = f"_sp_fn_{hoist_idx}"
    else:
      fn_name = self._next_temp_name("_lambda")

    # Isolate outer RAII / control-flow / match / lift state via FunctionFrame
    # so newly added EmitterState fields cannot leak across lifted lambdas.
    with self.scoped_function_state():
      for cap_name in explicit_cap_raws:
        self._var_param_boxes.pop(cap_name, None)
        self._identifier_map.pop(cap_name, None)
      for p in node.parameters:
        if self._is_var_param(p):
          mangled_p = self._mangle_name(p.name)
          self._var_param_boxes[p.name] = mangled_p
          self._identifier_map[p.name] = f"{mangled_p}[0]"
        else:
          self._var_param_boxes.pop(p.name, None)
          self._identifier_map.pop(p.name, None)
      self._lexical_scopes.append(set(param_raw_names))
      self._current_func_globals = set(assigned_globals)
      self._current_return_types = self._resolve_func_return_types(node)
      self._current_coro_yield_type = self._resolve_coro_yield_type(node)

      try:
        if bound_caps:
          make_fn = f"_make_{fn_name}"
          self.newline()
          self.emit(f"def {make_fn}({', '.join(bound_caps)}):")
          self.indent()

        if is_coro:
          gen_name = f"_gen_{fn_name}"
          self.newline()
          self.emit(f"def {gen_name}({', '.join(params)}):")
          self.indent()
          if assigned_nonlocals:
            self.newline()
            self.emit(f"nonlocal {', '.join(sorted(assigned_nonlocals))}")
          if assigned_globals:
            self.newline()
            self.emit(f"global {', '.join(sorted(assigned_globals))}")
          if isinstance(node.body, BlockNode):
            self.visit(node.body)
            if not self._body_has_coroutine_yield(node.body):
              self.newline()
              self.emit("if False: yield")
          else:
            self._lift_match_expressions(node.body)
            self.newline()
            self.emit("yield ")
            self._emit_nested_opt_wrapped_py(
              node.body, self._current_coro_yield_type, copy_fixed_array=True
            )
            self._drain_pending_null_vars("None")
          self.dedent()
          self.newline()
          self.emit(f"def {fn_name}({', '.join(params)}):")
          self.indent()
          self.newline()
          if params:
            self.emit(
              f"return _SapphireCoroutine({gen_name}, {', '.join(params)})"
            )
          else:
            self.emit(f"return _SapphireCoroutine({gen_name})")
          self.dedent()
        else:
          if hoist_to_module:
            prev_indent = self.indent_level
            self.indent_level = 0
            self._identifier_map = {
              p.name: f"{self._mangle_name(p.name)}[0]"
              for p in node.parameters
              if self._is_var_param(p)
            }
            self._var_param_boxes = {
              p.name: self._mangle_name(p.name)
              for p in node.parameters
              if self._is_var_param(p)
            }
            try:
              with self.scoped_buffer() as buf:
                self.emit(f"def {fn_name}({', '.join(params)}):")
                self.indent()
                if assigned_globals:
                  self.newline()
                  self.emit(f"global {', '.join(sorted(assigned_globals))}")
                if isinstance(node.body, BlockNode):
                  self.visit(node.body)
                else:
                  self._lift_match_expressions(node.body)
                  self.newline()
                  self.emit("return ")
                  ret_t = (
                    self._current_return_types[0]
                    if self._current_return_types
                    else None
                  )
                  self._emit_nested_opt_wrapped_py(
                    node.body, ret_t, copy_fixed_array=True
                  )
                  self._drain_pending_null_vars("None")
                self.dedent()
            finally:
              self.indent_level = prev_indent
            self._hoisted_lambdas.append((fn_name, buf.get_output()))
          else:
            self.newline()
            self.emit(f"def {fn_name}({', '.join(params)}):")
            self.indent()
            if assigned_nonlocals:
              self.newline()
              self.emit(f"nonlocal {', '.join(sorted(assigned_nonlocals))}")
            if assigned_globals:
              self.newline()
              self.emit(f"global {', '.join(sorted(assigned_globals))}")

            if isinstance(node.body, BlockNode):
              self.visit(node.body)
            else:
              self._lift_match_expressions(node.body)
              self.newline()
              self.emit("return ")
              ret_t = (
                self._current_return_types[0]
                if self._current_return_types
                else None
              )
              self._emit_nested_opt_wrapped_py(
                node.body, ret_t, copy_fixed_array=True
              )
              self._drain_pending_null_vars("None")

            self.dedent()

        if bound_caps:
          self.newline()
          self.emit(f"return {fn_name}")
          self.dedent()
          self.newline()
          self.emit(f"{fn_name} = {make_fn}({cap_arg_str})")
      finally:
        self._lexical_scopes.pop()

    return fn_name
