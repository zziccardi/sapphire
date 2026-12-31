"""LSP Hover provider for Sapphire.

Inspects Sapphire AST nodes and semantic types at cursor position to provide
rich hover tooltips, signatures, documentation, and parameter information.
"""

from typing import Any

from lsprotocol.types import Hover, HoverParams, MarkupContent, MarkupKind

from sapphire.lsp.definition_provider import find_local_decl
from sapphire.lsp.positions import get_doc_line, utf16_to_codepoint
from sapphire.lsp.semantic_tokens import find_node_at_position
from sapphire.parser.ast import (
  AnnotationNode,
  ASTNode,
  BasicTypeNode,
  BinaryOpNode,
  CallNode,
  EnumDeclNode,
  EnumMemberNode,
  ForNode,
  FuncDeclNode,
  HeaderBindingNode,
  IdentifierNode,
  ImplBlockNode,
  LiteralNode,
  MemberAccessNode,
  ParameterNode,
  ProgramNode,
  StructDeclNode,
  StructFieldNode,
  TraitDeclNode,
  TraitMemberNode,
  UnaryOpNode,
  VarDeclNode,
)
from sapphire.semantics.symbol_table import (
  EnumSymbol,
  EnumType,
  FunctionSymbol,
  FunctionType,
  ModuleType,
  OptionalType,
  RefType,
  SharedRefType,
  StructMethod,
  StructSymbol,
  StructType,
  TraitSymbol,
  TraitType,
  VariableSymbol,
)


def format_ast_expr(expr: Any) -> str:
  """Formats an AST expression into a human-readable Sapphire code string."""
  if expr is None:
    return ""
  if isinstance(expr, LiteralNode):
    if expr.lit_type == "string":
      return f'"{expr.value}"'
    elif expr.lit_type == "bool":
      return (
        "true"
        if expr.value is True or str(expr.value).lower() == "true"
        else "false"
      )
    elif expr.lit_type == "none":
      return "none"
    return str(expr.value)
  elif isinstance(expr, IdentifierNode):
    return expr.name
  elif isinstance(expr, MemberAccessNode):
    rec = format_ast_expr(expr.receiver)
    opt = "?." if expr.is_optional else "."
    return f"{rec}{opt}{expr.member}"
  elif isinstance(expr, UnaryOpNode):
    return f"{expr.op}{format_ast_expr(expr.expr)}"
  elif isinstance(expr, BinaryOpNode):
    return (
      f"{format_ast_expr(expr.left)} {expr.op} {format_ast_expr(expr.right)}"
    )
  elif isinstance(expr, CallNode):
    callee_str = format_ast_expr(expr.callee)
    args_str = ", ".join(
      f"{arg.name} = {format_ast_expr(arg.expr)}"
      if arg.name
      else format_ast_expr(arg.expr)
      for arg in expr.arguments
    )
    return f"{callee_str}({args_str})"
  elif isinstance(expr, BasicTypeNode):
    return expr.name
  return str(expr)


class HoverProvider:
  """Extracts hover documentation and tooltips from Sapphire AST and types."""

  @staticmethod
  def _match_binding_name(
    node: VarDeclNode | HeaderBindingNode, line: int, col: int
  ) -> str | None:
    """Finds the specific binding name under `(line, col)` in a multi-var node.
    """
    for info in node.binding_spans:
      if info.span.contains(line, col):
        return info.name
    return None

  @staticmethod
  def _resolve_call_hover(
    ls: Any, uri: str, node: CallNode, node_types: Any
  ) -> tuple[Any, Any]:
    """Resolves a hovered CallNode to its callee node and callable type."""
    if uri not in ls.symbol_table_cache:
      return node, None
    sym_table = ls.symbol_table_cache[uri]
    if isinstance(node.callee, IdentifierNode):  # pragma: no cover
      c_sym = sym_table.lookup(node.callee.name)
      if c_sym is not None:
        return node.callee, c_sym.symbol_type
      return node, None
    if isinstance(node.callee, MemberAccessNode):  # pragma: no cover
      rec_type = node_types.get(node.callee.receiver)
      if isinstance(rec_type, OptionalType):
        rec_type = rec_type.base_type
      if isinstance(rec_type, (SharedRefType, RefType)):
        rec_type = rec_type.inner_type
      method_obj: Any = None
      if isinstance(rec_type, StructType):
        method_obj = rec_type.get_method(node.callee.member, sym_table)
      elif isinstance(rec_type, TraitType) and node.callee.member in (
        rec_type.methods
      ):
        method_obj = rec_type.methods[node.callee.member]
      if method_obj is not None:
        resolved = (
          method_obj.method_type
          if isinstance(method_obj, StructMethod)
          else method_obj
        )
        return node.callee, resolved
    return node, None

  @classmethod
  def _resolve_hover_node_and_type(
    cls, ls: Any, uri: str, node: Any, line: int, col: int, node_types: Any
  ) -> tuple[Any, Any]:
    """Resolves the effective AST node and semantic Type for hover inspection.
    """
    node_type = None
    if isinstance(node, CallNode):
      node, node_type = cls._resolve_call_hover(ls, uri, node, node_types)

    if not node_type and isinstance(node, (VarDeclNode, HeaderBindingNode)):
      matched_name = cls._match_binding_name(node, line, col)
      if matched_name and matched_name in node.binding_types:
        node_type = node.binding_types[matched_name]

    if not node_type:
      node_type = node_types.get(node)
    if node_type or uri not in ls.symbol_table_cache:
      return node, node_type

    sym_table = ls.symbol_table_cache[uri]
    if isinstance(node, IdentifierNode):
      sym = sym_table.lookup(node.name)
      if sym is not None:
        node_type = sym.symbol_type
    elif isinstance(node, (StructDeclNode, EnumDeclNode, TraitDeclNode)):
      node_type = sym_table.lookup_type(node.name)
    elif isinstance(node, FuncDeclNode):  # pragma: no cover
      sym = sym_table.lookup(node.name)
      if sym is not None:
        node_type = sym.symbol_type
    elif isinstance(node, ImplBlockNode):
      t_span = node.trait_name_span
      s_span = node.struct_name_span
      if node.trait_name and t_span is not None and t_span.contains(line, col):
        node_type = sym_table.lookup_type(node.trait_name)
      elif s_span is None or s_span.contains(line, col):
        node_type = sym_table.lookup_type(node.struct_name)

    return node, node_type

  @staticmethod
  def _classify_symbol_category(sym: Any) -> str:
    """Maps a symbol table entry to its hover display category."""
    match sym:
      case VariableSymbol(is_parameter=is_param):
        return "parameter" if is_param else "variable"
      case FunctionSymbol():
        return "function"
      case StructSymbol():
        return "struct"
      case EnumSymbol():
        return "enum"
      case TraitSymbol():
        return "trait"
      case _:
        return "symbol"

  @staticmethod
  def _classify_type_category(node_type: Any, default: str = "symbol") -> str:
    """Maps a Sapphire Type instance to its hover display category."""
    match node_type:
      case StructType(is_prototype=is_proto):
        return "proto" if is_proto else "struct"
      case EnumType():
        return "enum"
      case TraitType():
        return "trait"
      case FunctionType():
        return "function"
      case _:
        return default

  @classmethod
  def _classify_identifier_hover(
    cls, ls: Any, uri: str, name: str, line: int
  ) -> str:
    """Classifies a hovered identifier, prioritizing locals over globals."""
    # Check local declarations first so locals/params shadowing globals are
    # not misclassified as global functions, structs, or enums.
    ast = ls.ast_cache.get(uri)
    local_decl = find_local_decl(ast, name, line) if ast is not None else None
    if isinstance(local_decl, ParameterNode):
      return "parameter"
    if local_decl is not None:
      return "variable"
    if uri in ls.symbol_table_cache:
      return cls._classify_symbol_category(
        ls.symbol_table_cache[uri].lookup(name)
      )
    return "symbol"

  @classmethod
  def _classify_member_hover(
    cls, node: MemberAccessNode, node_type: Any, node_types: Any
  ) -> str:
    """Classifies a hovered member access (export, enum, method, or field)."""
    receiver_type = node_types.get(node.receiver)
    match receiver_type:
      case ModuleType():
        return cls._classify_type_category(node_type, default="variable")
      case EnumType():
        return "enum member"
      case _:
        return "method" if isinstance(node_type, FunctionType) else "property"

  @classmethod
  def _classify_hover_node(
    cls,
    ls: Any,
    uri: str,
    node: Any,
    node_type: Any,
    line: int,
    col: int,
    node_types: Any,
  ) -> tuple[str, str]:
    """Determines the display name and category label for a hovered AST node."""
    node_name = ""
    category = "symbol"

    match node:
      case IdentifierNode(name=name):
        node_name = name
        category = cls._classify_identifier_hover(ls, uri, name, line)
      case MemberAccessNode(member=member):
        node_name = member
        category = cls._classify_member_hover(node, node_type, node_types)
      case StructDeclNode(name=name, is_prototype=is_proto):
        node_name, category = name, ("proto" if is_proto else "struct")
      case EnumDeclNode(name=name):
        node_name, category = name, "enum"
      case EnumMemberNode(name=name):
        node_name, category = name, "enum member"
      case TraitDeclNode(name=name):
        node_name, category = name, "trait"
      case ImplBlockNode():
        t_span = node.trait_name_span
        s_span = node.struct_name_span
        if (
          node.trait_name and t_span is not None and t_span.contains(line, col)
        ):
          node_name, category = node.trait_name, "trait"
        elif s_span is None or s_span.contains(line, col):
          node_name = node.struct_name
          sym_table = ls.symbol_table_cache.get(uri)
          st = (
            sym_table.lookup_type(node.struct_name)
            if sym_table is not None
            else None
          )
          category = (
            "proto"
            if isinstance(st, StructType) and st.is_prototype
            else "struct"
          )
      case ParameterNode(name=name):
        category, node_name = "parameter", name
      case StructFieldNode(name=name):
        category, node_name = "property", name
      case TraitMemberNode(name=name):
        category, node_name = "method", name
      case VarDeclNode():
        is_extern = any(a.name == "extern" for a in node.annotations)
        category = "extern variable" if is_extern else "variable"
        node_name = cls._match_binding_name(node, line, col) or node.name
      case FuncDeclNode(name=name):
        is_export = any(a.name == "export" for a in node.annotations)
        category = "exported function" if is_export else "function"
        node_name = name
      case HeaderBindingNode():
        category = "variable"
        node_name = cls._match_binding_name(node, line, col) or node.let_name
      case ForNode():
        category = "variable"
        if (
          node.key_var is not None
          and node.key_var_span is not None
          and node.key_var_span.contains(line, col)
        ):
          node_name = node.key_var
        else:
          node_name = node.val_var or node.loop_var
      case BasicTypeNode(name=name):
        node_name = name

    if category == "symbol" and node_type:
      category = cls._classify_type_category(node_type)

    return node_name, category

  @staticmethod
  def _format_param_modifier(
    node_type: FunctionType, ast_params: Any, idx: int
  ) -> str:
    """Formats `move` / `var` prefix for parameter at *idx*."""
    is_move = (
      node_type.param_moves[idx] if idx < len(node_type.param_moves) else False
    )
    is_mut = (
      node_type.param_mutabilities[idx]
      if idx < len(node_type.param_mutabilities)
      else False
    ) or (
      is_move
      and bool(ast_params)
      and idx < len(ast_params)
      and ast_params[idx].is_mutable
    )
    move_str = "move " if is_move else ""
    return f"{move_str}{'var ' if is_mut else ''}"

  @classmethod
  def _format_function_hover(
    cls,
    ls: Any,
    uri: str,
    node: Any,
    node_type: FunctionType,
    node_name: str,
    category: str,
  ) -> str:
    """Formats markdown hover text for a function or method signature."""
    params_lines = []
    ast_decl = node_type.ast_decl
    if not ast_decl and isinstance(node, (FuncDeclNode, TraitMemberNode)):
      ast_decl = node
    if (
      not ast_decl
      and category in ("function", "exported function")
      and uri in ls.symbol_table_cache
    ):
      target_sym = ls.symbol_table_cache[uri].lookup(node_name)
      if target_sym is not None:
        ast_decl = target_sym.ast_decl

    ast_params = (
      ast_decl.parameters
      if isinstance(ast_decl, (FuncDeclNode, TraitMemberNode))
      else None
    )
    p_defaults = node_type.param_defaults

    for idx, p_type in enumerate(node_type.param_types):
      p_name = (
        node_type.param_names[idx]
        if idx < len(node_type.param_names)
        else f"p{idx}"
      )
      mut_str = cls._format_param_modifier(node_type, ast_params, idx)

      default_str = ""
      if ast_params and idx < len(ast_params):
        d_expr = ast_params[idx].default_expr
        if d_expr is not None:
          default_str = f" = {format_ast_expr(d_expr)}"
      if (
        not default_str
        and p_defaults
        and idx < len(p_defaults)
        and p_defaults[idx] is not None
      ):  # pragma: no cover
        val = p_defaults[idx]
        if isinstance(val, ASTNode):
          default_str = f" = {format_ast_expr(val)}"
        else:
          default_str = f" = {val}"

      if p_name == "self":  # pragma: no cover
        params_lines.append("- `self`")
      else:
        params_lines.append(
          f"- `{mut_str}{p_name}: {p_type!s}{default_str}`"
        )

    params_section = "\n".join(params_lines)
    markdown_text = f"**({category})** `{node_name}`\n"
    if params_lines:
      markdown_text += f"\nParameters:\n{params_section}\n"
    else:
      markdown_text += "\nParameters: none\n"
    markdown_text += f"\nReturns: `{node_type.return_type!s}`"
    if node_type.comments:
      markdown_text += f"\n\n{node_type.comments}"
    return markdown_text

  @staticmethod
  def _format_annotation_hover(node: AnnotationNode) -> str:
    """Formats markdown hover documentation for a Sapphire `@annotation`."""
    ann_arg = node.arg
    ann_name = node.name
    ann_display = f"@{ann_name}" + (f'("{ann_arg}")' if ann_arg else "")
    if ann_name == "extern":
      return (
        f"**(annotation)** `{ann_display}`\n\n"
        "Declares an external host runtime binding:\n\n"
        "- **On a variable (`@extern var`)**: declares an external variable "
        "provided by the host runtime (using the Sapphire variable name, or "
        "the string argument as the external name).\n"
        "- **On a trait (`@extern trait`)**: declares an opaque, `O(1)` "
        "reference-semantics host handle (copyable without `copy`; cannot "
        "be implemented by Sapphire `struct` or `proto` types)."
      )
    if ann_name == "export":
      return (
        f"**(annotation)** `{ann_display}`\n\n"
        "Exposes a function to the host runtime environment under the name "
        "given as the argument."
      )
    if ann_name == "arena_safe":
      return (
        f"**(annotation)** `{ann_display}`\n\n"
        "Marks a trait as safe for implementation by arena-allocated `proto` "
        "types or structs holding arena references."
      )
    return f"**(annotation)** `{ann_display}`"

  @staticmethod
  def _lookup_field_comments(
    ls: Any, uri: str, ast: Any, node: Any, node_types: Any
  ) -> str:
    """Looks up doc comments attached to a hovered struct or member field."""
    if uri not in ls.symbol_table_cache:
      return ""
    sym_table = ls.symbol_table_cache[uri]
    if isinstance(node, StructFieldNode):
      declarations = ast.declarations if isinstance(ast, ProgramNode) else []
      parent_struct = next(
        (
          child
          for child in declarations
          if isinstance(child, StructDeclNode)
          and any(f is node for f in child.fields)
        ),
        None,
      )
      if parent_struct is None:
        return ""
      st = sym_table.lookup_type(parent_struct.name)
      if isinstance(st, StructType):
        if node.name in st.fields:
          return st.fields[node.name].comments
        if node.name in st.static_fields:
          return st.static_fields[node.name].comments
      return ""
    if isinstance(node, MemberAccessNode):
      receiver_type = node_types.get(node.receiver)
      if isinstance(receiver_type, OptionalType):
        receiver_type = receiver_type.base_type
      if isinstance(receiver_type, (SharedRefType, RefType)):
        receiver_type = receiver_type.inner_type
      if isinstance(receiver_type, StructType):
        if node.member in receiver_type.fields:
          return receiver_type.fields[node.member].comments
        static_field = receiver_type.get_static_field(node.member, sym_table)
        if static_field is not None:
          return static_field.comments
    return ""

  @classmethod
  def _format_hover_markdown(
    cls,
    ls: Any,
    uri: str,
    ast: Any,
    node: Any,
    node_type: Any,
    node_name: str,
    category: str,
    node_types: Any,
  ) -> str:
    """Formats the markdown tooltip body for a resolved hovered AST node."""
    if isinstance(node_type, FunctionType):
      return cls._format_function_hover(
        ls, uri, node, node_type, node_name, category
      )
    if isinstance(node_type, StructType) and category in ("struct", "proto"):
      kind = "proto" if node_type.is_prototype else "struct"
      inheritance = (
        f" : {', '.join(node_type.parent_names)}"
        if node_type.parent_names
        else ""
      )
      params_str = (
        f"<{', '.join(node_type.type_params)}>" if node_type.type_params else ""
      )
      md = f"**({kind})** `{node_type.name}{params_str}{inheritance}`"
      return f"{md}\n\n{node_type.comments}" if node_type.comments else md
    if isinstance(node_type, EnumType) and category == "enum":
      md = f"**(enum)** `{node_type.name}`"
      if node_type.variants:
        members_str = "\n".join(
          f"- `{k} = {v}`" for k, v in node_type.variants.items()
        )
        md += f"\n\nMembers:\n{members_str}"
      return f"{md}\n\n{node_type.comments}" if node_type.comments else md
    if isinstance(node_type, TraitType) and category == "trait":
      params_str = (
        f"<{', '.join(node_type.type_params)}>" if node_type.type_params else ""
      )
      kind_label = "@extern trait" if node_type.is_extern_handle else "trait"
      md = f"**({kind_label})** `{node_type.name}{params_str}`"
      return f"{md}\n\n{node_type.comments}" if node_type.comments else md
    type_desc = str(node_type)
    md = (
      f"**({category})** `{node_name}`: `{type_desc}`"
      if node_name
      else f"`{type_desc}`"
    )
    field_comments = cls._lookup_field_comments(ls, uri, ast, node, node_types)
    return f"{md}\n\n{field_comments}" if field_comments else md

  @classmethod
  def provide_hover(
    cls,
    ls: Any,
    params: HoverParams,
    find_node_fn: Any | None = None,
  ) -> Hover | None:
    """Triggered when user hovers over an identifier in the document."""
    uri = params.text_document.uri
    if uri not in ls.ast_cache or uri not in ls.node_types_cache:
      return None

    ast = ls.ast_cache[uri]
    node_types = ls.node_types_cache[uri]

    # LSP is 0-based UTF-16; parser/type checker line numbers are 1-based code
    # points.
    line = params.position.line + 1
    line_text = get_doc_line(ls, uri, line)
    col = (
      utf16_to_codepoint(line_text, params.position.character)
      if line_text is not None
      else params.position.character
    )

    if find_node_fn is None:
      find_node_fn = find_node_at_position
    node = find_node_fn(ast, line, col)
    if not node:
      return None

    node, node_type = cls._resolve_hover_node_and_type(
      ls, uri, node, line, col, node_types
    )
    if not node_type and not isinstance(node, AnnotationNode):
      return None

    if isinstance(node, AnnotationNode):
      return Hover(
        contents=MarkupContent(
          kind=MarkupKind.Markdown,
          value=cls._format_annotation_hover(node),
        )
      )

    node_name, category = cls._classify_hover_node(
      ls, uri, node, node_type, line, col, node_types
    )
    markdown_text = cls._format_hover_markdown(
      ls, uri, ast, node, node_type, node_name, category, node_types
    )
    return Hover(
      contents=MarkupContent(kind=MarkupKind.Markdown, value=markdown_text)
    )
