"""LSP signature help provider for Sapphire."""

import re
from typing import Any

from lsprotocol.types import (
  MarkupContent,
  MarkupKind,
  ParameterInformation,
  SignatureHelp,
  SignatureHelpParams,
  SignatureInformation,
)

from sapphire.lsp.completion_provider import _find_enclosing_impl_struct
from sapphire.lsp.definition_provider import find_local_decl as _find_local_decl
from sapphire.lsp.positions import utf16_to_codepoint
from sapphire.parser.ast import (
  ASTNode,
  ForNode,
  HeaderBindingNode,
  IdentifierNode,
  ImportStmtNode,
  MemberAccessNode,
  ParameterNode,
  StructFieldNode,
  VarDeclNode,
)
from sapphire.semantics.symbol_table import (
  STRING_METHODS,
  FunctionSymbol,
  FunctionType,
  ModuleSymbol,
  OptionalType,
  PrimitiveType,
  RefType,
  SharedRefType,
  StringType,
  StructMethod,
  StructSymbol,
  StructType,
  Symbol,
  TraitType,
  WeakRefType,
)


def _strip_trailing_type_args(text: str) -> str:
  """Strips balanced trailing generic type arguments `<...>` from a callee."""
  s = text.rstrip()
  if not s.endswith(">"):
    return s
  depth = 0
  for idx in range(len(s) - 1, -1, -1):
    ch = s[idx]
    if ch == ">":
      depth += 1
    elif ch == "<":
      depth -= 1
      if depth == 0:
        return s[:idx].rstrip()
  return s


def _struct_constructor_signature(st: Any) -> FunctionType | None:
  """Builds a constructor FunctionType from `__init__` if defined, else struct
  fields.
  """
  if not isinstance(st, StructType):
    return None
  if "__init__" in st.methods:
    init_method = st.methods["__init__"]
    m_type = init_method.method_type
    if isinstance(m_type, FunctionType):
      param_names = list(m_type.param_names)
      param_types = list(m_type.param_types)
      param_mutabilities = list(m_type.param_mutabilities)
      param_moves = list(m_type.param_moves)
      param_defaults = list(m_type.param_defaults)
      if param_names and param_names[0] == "self":
        param_names = param_names[1:]
        param_types = param_types[1:]
        if param_mutabilities:
          param_mutabilities = param_mutabilities[1:]
        if param_moves:
          param_moves = param_moves[1:]
        if param_defaults:
          param_defaults = param_defaults[1:]
      ctor_sig = FunctionType(
        param_types,
        st,
        param_mutabilities=param_mutabilities,
        param_moves=param_moves,
        param_names=param_names,
        num_defaults=m_type.num_defaults,
        param_defaults=param_defaults,
        ast_decl=m_type.ast_decl,
      )
      ctor_sig.comments = m_type.comments or st.comments
      return ctor_sig

  param_names = list(st.fields.keys())
  param_types = [f_obj.field_type for f_obj in st.fields.values()]
  ctor_sig = FunctionType(param_types, st, param_names=param_names)
  ctor_sig.comments = st.comments
  return ctor_sig


def _node_binding_name(node: ASTNode) -> str | None:
  """Extracts the primary bound/referenced identifier name from an AST node."""
  if isinstance(node, (IdentifierNode, ParameterNode, StructFieldNode)):
    return node.name
  if isinstance(node, VarDeclNode):
    return node.name
  if isinstance(node, MemberAccessNode):
    return node.member
  if isinstance(node, ImportStmtNode):
    return node.alias
  if isinstance(node, HeaderBindingNode):
    return node.let_name
  if isinstance(node, ForNode):
    return node.key_var or node.val_var or node.loop_var
  return None


class SignatureProvider:
  """Resolves active call signatures and parameter hints for Sapphire code."""

  @staticmethod
  def _is_balanced_type_arg_open(text: str, start_idx: int) -> bool:
    """Returns True if `<` at *start_idx* opens a balanced type-arg list."""
    depth = 1
    j = start_idx + 1
    n = len(text)
    while j < n and depth > 0:
      c = text[j]
      if c == "<":
        depth += 1
      elif c == ">":
        depth -= 1
        if depth == 0:
          rest = text[j + 1 :].lstrip(" \t")
          return not rest or rest[0] in ("(", ",", ")", ">", "?", "]")
      elif not (c.isalnum() or c in "_ \t,?[]:;."):
        return False
      j += 1
    return False

  @classmethod
  def _parse_active_call(
    cls, text_before_cursor: str
  ) -> tuple[str, int] | None:
    """Scans forward to cursor to find active `(callee_name, active_param_idx)`.
    """
    stack: list = []  # Each entry: [open_char, index, comma_count]
    matching = {")": "(", "]": "[", "}": "{"}
    n = len(text_before_cursor)
    i = 0
    in_string: str | None = None
    in_fstring = False
    fstring_brace_stack: list[int] = []
    angle_depth = 0
    in_line_comment = False
    in_block_comment = False

    while i < n:
      ch = text_before_cursor[i]
      nxt = text_before_cursor[i + 1] if i + 1 < n else ""

      if in_line_comment:
        if ch == "\n":
          in_line_comment = False
        i += 1
        continue
      if in_block_comment:
        if ch == "*" and nxt == "/":
          in_block_comment = False
          i += 2
          continue
        i += 1
        continue
      if in_string is not None:
        if ch == "\\" and i + 1 < n:
          i += 2
          continue
        if in_fstring and ch == "{":
          if nxt == "{":
            i += 2
            continue
          fstring_brace_stack.append(len(stack))
          in_string = None
          in_fstring = False
          i += 1
          continue
        if ch == in_string:
          in_string = None
          in_fstring = False
        i += 1
        continue

      if ch == "/" and nxt == "/":
        in_line_comment = True
        i += 2
        continue
      if ch == "/" and nxt == "*":
        in_block_comment = True
        i += 2
        continue
      if ch == "f" and nxt == '"':
        in_string = '"'
        in_fstring = True
        i += 2
        continue
      if ch in ('"', "'"):
        in_string = ch
        in_fstring = False
        i += 1
        continue

      if (
        ch == "}"
        and fstring_brace_stack
        and len(stack) == fstring_brace_stack[-1]
      ):
        fstring_brace_stack.pop()
        in_string = '"'
        in_fstring = True
        i += 1
        continue

      if ch == "<":
        # Track likely generic type-argument lists (e.g. Map<int, String>)
        # without letting `<` comparison operators suppress comma counting.
        prev_ch = text_before_cursor[i - 1] if i > 0 else ""
        if (prev_ch.isalnum() or prev_ch in ("_", ">", "]")) and (
          cls._is_balanced_type_arg_open(text_before_cursor, i)
        ):
          angle_depth += 1
      elif ch == ">" and angle_depth > 0:
        angle_depth -= 1
      elif ch in ("(", "[", "{"):
        stack.append([ch, i, 0, angle_depth])
        angle_depth = 0
      elif ch in (")", "]", "}"):
        expected = matching[ch]
        if stack and stack[-1][0] == expected:
          angle_depth = stack.pop()[3]
      elif ch == "," and angle_depth == 0 and stack and stack[-1][0] == "(":
        stack[-1][2] += 1
      i += 1

    call_entry = None
    for entry in reversed(stack):
      if entry[0] == "(":
        call_entry = entry
        break
    if call_entry is None:
      return None

    call_end_index = call_entry[1]
    commas = call_entry[2]

    callee_text = _strip_trailing_type_args(text_before_cursor[:call_end_index])
    match = re.search(
      r"([a-zA-Z_][a-zA-Z0-9_]*(?:[ \t]*\??\.[ \t]*[a-zA-Z_][a-zA-Z0-9_]*)*)$",
      callee_text,
    )
    if not match:
      return None
    callee_name = re.sub(r"[ \t]*\??\.[ \t]*", ".", match.group(1))
    return callee_name, commas

  @staticmethod
  def _resolve_module_export_callable(
    mod_sym: ModuleSymbol, member_name: str
  ) -> FunctionType | None:
    """Resolves a callable function or struct constructor exported from a
    module.
    """
    exp = mod_sym.lookup_export(member_name)
    if exp is None:
      return None
    if isinstance(exp, FunctionSymbol):
      return (
        exp.symbol_type if isinstance(exp.symbol_type, FunctionType) else None
      )
    if isinstance(exp, FunctionType):
      return exp
    if isinstance(exp, StructSymbol) and isinstance(
      exp.symbol_type, StructType
    ):
      return _struct_constructor_signature(exp.symbol_type)
    if isinstance(exp, StructType):
      return _struct_constructor_signature(exp)
    if isinstance(exp, Symbol) and isinstance(exp.symbol_type, FunctionType):
      return exp.symbol_type
    return None

  @classmethod
  def _resolve_member_callee(
    cls,
    ls: Any,
    uri: str,
    callee_name: str,
    line: int,
    sym_table: Any,
    node_types: dict,
  ) -> tuple[FunctionType | None, str]:
    """Resolves a dotted `obj.method`, `a.b.method`, or `mod.func` call to its
    FunctionType and display name.
    """
    parts = callee_name.split(".")
    root_name = parts[0]
    hops = parts[1:-1]
    method_name = parts[-1]
    ast = ls.ast_cache.get(uri)

    receiver_type = None
    local_decl = (
      _find_local_decl(ast, root_name, line)
      if ast is not None and root_name != "self"
      else None
    )
    if root_name == "self":
      receiver_type = _find_enclosing_impl_struct(ast, sym_table, line)
    elif local_decl is not None:
      if (
        isinstance(local_decl, (VarDeclNode, HeaderBindingNode))
        and root_name in local_decl.binding_types
      ):
        receiver_type = local_decl.binding_types[root_name]
      else:
        receiver_type = node_types.get(local_decl)

    # Check imported module exports when no local binding shadows root_name.
    mod_sym = sym_table.lookup(root_name) if local_decl is None else None
    if isinstance(mod_sym, ModuleSymbol) and not hops:
      func_type = cls._resolve_module_export_callable(mod_sym, method_name)
      return func_type, method_name

    active_mod_sym: ModuleSymbol | None = (
      mod_sym if isinstance(mod_sym, ModuleSymbol) else None
    )

    if receiver_type is None and node_types:
      min_dist = float("inf")
      for node in node_types:
        if (
          isinstance(node, (VarDeclNode, HeaderBindingNode))
          and root_name in node.binding_types
        ):
          s_line = node.start_line or (
            node.name_span.line if node.name_span is not None else None
          )
          dist = abs(s_line - line) if s_line else 0
          if dist < min_dist:
            min_dist = dist
            receiver_type = node.binding_types[root_name]
          continue
        n_name = _node_binding_name(node) if isinstance(node, ASTNode) else None
        if n_name == root_name:
          s_line = node.start_line or (
            node.name_span.line if node.name_span is not None else None
          )
          dist = abs(s_line - line) if s_line else 0
          if dist < min_dist:
            min_dist = dist
            receiver_type = node_types.get(node)

    if not receiver_type:
      sym = sym_table.lookup(root_name)
      if sym is not None:
        receiver_type = sym.symbol_type
    if not receiver_type:  # pragma: no cover
      receiver_type = sym_table.lookup_type(root_name)

    from sapphire.lsp.completion_provider import resolve_member_chain

    receiver_type, active_mod_sym, ok = resolve_member_chain(
      receiver_type, active_mod_sym, hops, sym_table
    )
    if not ok:
      return None, method_name

    if active_mod_sym is not None:
      func_type = cls._resolve_module_export_callable(
        active_mod_sym, method_name
      )
      return func_type, method_name

    if not receiver_type:
      return None, method_name

    if isinstance(receiver_type, OptionalType):
      receiver_type = receiver_type.base_type
    if isinstance(receiver_type, (SharedRefType, RefType)) and not (
      isinstance(receiver_type, SharedRefType)
      and method_name in ("share", "downgrade")
    ):
      receiver_type = receiver_type.inner_type

    func_type = None
    if isinstance(receiver_type, StructType):
      method_obj = receiver_type.get_method(method_name, sym_table)
      if method_obj is not None:
        func_type = method_obj.method_type
    elif isinstance(receiver_type, TraitType) and (
      method_name in receiver_type.methods
    ):
      method_obj = receiver_type.methods[method_name]
      func_type = (
        method_obj.method_type
        if isinstance(method_obj, StructMethod)
        else method_obj
      )
    elif isinstance(receiver_type, StringType) or (
      isinstance(receiver_type, PrimitiveType)
      and receiver_type.name == "String"
    ):
      func_type = STRING_METHODS.get(method_name)
    elif isinstance(receiver_type, SharedRefType) and method_name in (
      "share",
      "downgrade",
    ):
      ret_t = (
        receiver_type
        if method_name == "share"
        else WeakRefType(receiver_type.inner_type)
      )
      func_type = FunctionType([], ret_t)

    return func_type, method_name

  @staticmethod
  def _resolve_direct_callee(
    callee_name: str, sym_table: Any
  ) -> FunctionType | None:
    """Resolves a direct function call or struct constructor signature."""
    sym = sym_table.lookup(callee_name)
    if sym is not None:
      if isinstance(sym, FunctionSymbol):
        return (
          sym.symbol_type if isinstance(sym.symbol_type, FunctionType) else None
        )
      if isinstance(sym, StructSymbol) and isinstance(
        sym.symbol_type, StructType
      ):
        return _struct_constructor_signature(sym.symbol_type)
      return None

    st = sym_table.lookup_type(callee_name)
    if isinstance(st, StructType):
      return _struct_constructor_signature(st)
    return None

  @staticmethod
  def _format_signature_params(
    func_type: FunctionType, callee_name: str
  ) -> tuple[list[str], list[ParameterInformation]]:
    """Builds display labels and LSP ParameterInformation for *func_type*."""
    param_names = list(func_type.param_names)
    param_types = list(func_type.param_types)
    param_mutabilities = list(func_type.param_mutabilities)
    param_moves = list(func_type.param_moves)

    if (
      func_type.has_self
      and param_names
      and param_names[0] == "self"
      and "." in callee_name
    ):
      param_names = param_names[1:]
      param_types = param_types[1:]
      if param_mutabilities:
        param_mutabilities = param_mutabilities[1:]
      if param_moves:
        param_moves = param_moves[1:]

    param_infos = []
    param_strs = []
    for idx, p_name in enumerate(param_names):
      p_type = param_types[idx] if idx < len(param_types) else "Any"
      is_move = param_moves[idx] if idx < len(param_moves) else False
      is_mut = (
        param_mutabilities[idx] if idx < len(param_mutabilities) else False
      )
      move_str = "move " if is_move else ""
      mut_str = "var " if is_mut else ""
      p_label = f"{move_str}{mut_str}{p_name}: {p_type}"
      param_strs.append(p_label)
      param_infos.append(ParameterInformation(label=p_label))
    return param_strs, param_infos

  @classmethod
  def provide_signature_help(
    cls, ls: Any, params: SignatureHelpParams
  ) -> SignatureHelp | None:
    """Computes SignatureHelp for the call expression at the cursor."""
    uri = params.text_document.uri
    if uri not in ls.symbol_table_cache:  # pragma: no cover
      return None

    sym_table = ls.symbol_table_cache[uri]
    node_types = ls.node_types_cache.get(uri, {})
    line = params.position.line + 1
    col = params.position.character

    text_before_cursor = ""
    try:
      doc = ls.workspace.get_text_document(uri)
      source = doc.source if doc is not None else None
      if isinstance(source, str):
        lines = source.splitlines()
        if 0 <= line - 1 < len(lines):
          cp_col = utf16_to_codepoint(lines[line - 1], col)
          prefix_lines = lines[: line - 1]
          prefix_lines.append(lines[line - 1][:cp_col])
          text_before_cursor = "\n".join(prefix_lines)
        elif line - 1 >= len(lines):
          text_before_cursor = source
    except Exception:  # pragma: no cover
      pass

    parsed = cls._parse_active_call(text_before_cursor)
    if not parsed:
      return None
    callee_name, active_param_idx = parsed

    if "." in callee_name:
      func_type, fn_display_name = cls._resolve_member_callee(
        ls, uri, callee_name, line, sym_table, node_types
      )
    else:
      func_type = cls._resolve_direct_callee(callee_name, sym_table)
      fn_display_name = callee_name

    if not func_type or not isinstance(func_type, FunctionType):
      return None

    param_strs, param_infos = cls._format_signature_params(
      func_type, callee_name
    )

    sig_label = (
      f"{fn_display_name}({', '.join(param_strs)}) -> {func_type.return_type}"
    )
    doc_comments = func_type.comments
    doc_content = (
      MarkupContent(kind=MarkupKind.Markdown, value=doc_comments)
      if doc_comments
      else None
    )

    sig_info = SignatureInformation(
      label=sig_label,
      documentation=doc_content,
      parameters=param_infos,
      active_parameter=(
        active_param_idx
        if active_param_idx < len(param_infos)
        else (len(param_infos) - 1 if param_infos else 0)
      ),
    )

    return SignatureHelp(
      signatures=[sig_info],
      active_signature=0,
      active_parameter=active_param_idx,
    )
