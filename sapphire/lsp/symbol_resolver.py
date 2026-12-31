"""Cursor-to-symbol resolution for Sapphire LSP refactoring and navigation.

Resolves LSP UTF-16 cursor positions to canonical `SymbolTarget` values.
"""

from __future__ import annotations

from typing import Any

from lsprotocol.types import Position

from sapphire.lsp.positions import get_doc_line, utf16_to_codepoint
from sapphire.lsp.symbol_target import (
  BUILTIN_TYPE_NAMES,
  NON_RENAMEABLE_NAMES,
  RESERVED_SPECIAL_NAMES,
  SAPPHIRE_KEYWORDS,
  SymbolKind,
  SymbolTarget,
  extract_decl_ast,
  find_local_binding_for_node,
  find_node_path_at_position,
  find_root_struct_method,
  find_struct_field_target,
  has_extern_annotation,
  is_readonly_uri,
  lookup_qualified_type,
  resolve_module_export_target,
  target_from_top_level_decl,
  targets_match,
  unwrap_receiver_type,
  uri_for_decl,
)
from sapphire.lsp.workspace_store import normalize_uri
from sapphire.parser.ast import (
  ArgumentNode,
  ArrayTypeNode,
  ASTNode,
  BasicTypeNode,
  CallNode,
  EnumDeclNode,
  EnumMemberNode,
  ExportSpecifierNode,
  ForNode,
  FuncDeclNode,
  HeaderBindingNode,
  IdentifierNode,
  ImplBlockNode,
  ImportStmtNode,
  LambdaNode,
  LambdaParamNode,
  MemberAccessNode,
  MoveNode,
  NamedSpan,
  ParameterNode,
  ProgramNode,
  SourceSpan,
  StructDeclNode,
  StructFieldNode,
  StructInitializerNode,
  TraitDeclNode,
  TraitMemberNode,
  VarDeclNode,
)
from sapphire.semantics.symbol_table import (
  EnumType,
  ModuleSymbol,
  ModuleType,
  StructType,
  TraitType,
  Type,
)

__all__ = [
  "BUILTIN_TYPE_NAMES",
  "NON_RENAMEABLE_NAMES",
  "RESERVED_SPECIAL_NAMES",
  "SAPPHIRE_KEYWORDS",
  "SymbolKind",
  "SymbolTarget",
  "is_readonly_uri",
  "resolve_call_target_decl",
  "resolve_member_access_target",
  "resolve_symbol_at_position",
  "targets_match",
]

_BUILTIN_MEMBER_FLAGS: tuple[str, ...] = (
  "is_array_method",
  "is_map_method",
  "is_coroutine_method",
  "is_string_from",
  "is_string_method",
  "is_enum_from",
  "is_shared_ref_share",
  "is_shared_ref_downgrade",
  "is_weak_ref_upgrade",
)


def _is_ident_char(ch: str) -> bool:
  return ch.isalnum() or ch == "_"


def _find_type_param_owner(path: list[ASTNode], name: str) -> ASTNode | None:
  for anc in reversed(path):
    if isinstance(
      anc,
      StructDeclNode
      | TraitDeclNode
      | ImplBlockNode
      | FuncDeclNode
      | TraitMemberNode,
    ) and name in anc.type_params:
      return anc
  return None


def _find_import_alias_decl(
  ast: ProgramNode, alias_name: str
) -> ImportStmtNode | None:
  return next((imp for imp in ast.imports if imp.alias == alias_name), None)


def _is_unaliased_import_name(ast: ProgramNode, name: str) -> bool:
  return any(
    imp.alias is None and imp.path.split(".")[-1] == name for imp in ast.imports
  )


def _resolve_qualified_path(
  ls: Any,
  ast: ProgramNode,
  sym_table: Any,
  uri: str,
  path_spans: list[NamedSpan],
  line: int,
  col: int,
  *,
  lookup_value: bool = False,
) -> SymbolTarget | None:
  """Resolves a 1- or 2-segment `identifierPath` (e.g. `mod.Type` or `Type`)."""
  hit_idx = next(
    (idx for idx, ns in enumerate(path_spans) if ns.span.contains(line, col)),
    None,
  )
  if hit_idx is None:
    return None
  hit = path_spans[hit_idx]
  if hit.name in NON_RENAMEABLE_NAMES:
    return None

  if len(path_spans) >= 2 and hit_idx == 0:
    # Module prefix segment: renameable only when bound via explicit `as alias`.
    imp = _find_import_alias_decl(ast, hit.name)
    if imp is None:
      return None
    return SymbolTarget(
      kind=SymbolKind.IMPORT_ALIAS,
      name=hit.name,
      defining_uri=normalize_uri(uri),
      decl_node=imp,
      cursor_span=hit.span,
    )

  if len(path_spans) >= 2:
    mod_sym = sym_table.lookup(path_spans[0].name)
    if isinstance(mod_sym, ModuleSymbol):
      return resolve_module_export_target(ls, mod_sym, hit.name, hit.span)
    return None

  sym = (
    sym_table.lookup(hit.name)
    if lookup_value
    else sym_table.lookup_type(hit.name)
  )
  decl = extract_decl_ast(sym)
  if decl is None and lookup_value:
    decl = extract_decl_ast(sym_table.lookup_type(hit.name))
  if decl is None:
    return None
  return target_from_top_level_decl(
    ls, decl, uri, hit.span, name_override=hit.name
  )


def _resolve_typed_member(
  ls: Any,
  sym_table: Any,
  uri: str,
  node: MemberAccessNode,
  unwrapped: Type | None,
  m_span: SourceSpan,
) -> SymbolTarget | None:
  """Resolves field, method, trait member, or enum member on *unwrapped*."""
  if isinstance(unwrapped, StructType):
    field_target = find_struct_field_target(
      ls, unwrapped, node.member, sym_table, uri, m_span
    )
    if field_target is not None:
      return field_target
    return find_root_struct_method(
      ls, unwrapped, node.member, sym_table, uri, m_span
    )

  if isinstance(unwrapped, TraitType) and isinstance(
    unwrapped.ast_decl, TraitDeclNode
  ):
    for member in unwrapped.ast_decl.members:
      if member.name == node.member:
        return SymbolTarget(
          kind=SymbolKind.TRAIT_METHOD,
          name=node.member,
          defining_uri=uri_for_decl(ls, unwrapped.ast_decl, uri),
          decl_node=member,
          cursor_span=m_span,
          owner_name=unwrapped.ast_decl.name,
          owner_decl=unwrapped.ast_decl,
        )

  if isinstance(unwrapped, EnumType) and isinstance(
    unwrapped.ast_decl, EnumDeclNode
  ):
    for member in unwrapped.ast_decl.members:
      if member.name == node.member:
        return SymbolTarget(
          kind=SymbolKind.ENUM_MEMBER,
          name=node.member,
          defining_uri=uri_for_decl(ls, unwrapped.ast_decl, uri),
          decl_node=member,
          cursor_span=m_span,
          owner_name=unwrapped.ast_decl.name,
          owner_decl=unwrapped.ast_decl,
        )
  return None


def resolve_member_access_target(
  ls: Any,
  ast: ProgramNode,
  sym_table: Any,
  node_types: dict[Any, Any],
  uri: str,
  path: list[ASTNode],
  node: MemberAccessNode,
  line: int,
  col: int,
) -> SymbolTarget | None:
  """Resolves cursor on `node.member_span` of a `MemberAccessNode`."""
  m_span = node.member_span
  if (
    m_span is None
    or not m_span.contains(line, col)
    or node.member in NON_RENAMEABLE_NAMES
  ):
    return None

  sem_ctx = ast.semantic_context
  member_res = sem_ctx.get_member(node) if sem_ctx is not None else None
  if member_res is not None and any(
    getattr(member_res, flag, False) for flag in _BUILTIN_MEMBER_FLAGS
  ):
    return None

  if member_res is not None and member_res.is_qualified_ancestor_call:
    anc_type = member_res.qualified_ancestor_type
    if isinstance(anc_type, StructType):
      return find_root_struct_method(
        ls, anc_type, node.member, sym_table, uri, m_span
      )

  recv_type = node_types.get(node.receiver)
  if isinstance(node.receiver, IdentifierNode) and (
    recv_type is None or isinstance(recv_type, ModuleType)
  ):
    # Generic impl templates are not type-checked until monomorphized, so
    # fall back to the enclosing impl block's struct type for `self`.
    if recv_type is None and node.receiver.name == "self":
      enclosing_impl = _find_enclosing_decl(path, ImplBlockNode)
      if enclosing_impl is not None:
        recv_type = sym_table.lookup_type(enclosing_impl.struct_name)
    if recv_type is None or isinstance(recv_type, ModuleType):
      sym = sym_table.lookup(node.receiver.name)
      if isinstance(sym, ModuleSymbol):
        return resolve_module_export_target(ls, sym, node.member, m_span)

  return _resolve_typed_member(
    ls, sym_table, uri, node, unwrap_receiver_type(recv_type), m_span
  )


def _find_struct_init_decl(
  ls: Any, struct_decl: StructDeclNode, struct_uri: str
) -> tuple[FuncDeclNode, str] | None:
  """Finds `__init__` on *struct_decl* for constructor named arguments."""
  mod_ast = ls.ast_cache.get(struct_uri)
  if isinstance(mod_ast, ProgramNode):
    for decl in mod_ast.declarations:
      if (
        isinstance(decl, ImplBlockNode)
        and decl.trait_name is None
        and decl.struct_name == struct_decl.name
      ):
        for member in decl.members:
          if member.func_decl.name == "__init__":
            return member.func_decl, struct_uri
  return None


def resolve_call_target_decl(
  ls: Any,
  ast: ProgramNode,
  sym_table: Any,
  node_types: dict[Any, Any],
  uri: str,
  call_node: CallNode,
  path: list[ASTNode] | None = None,
) -> tuple[FuncDeclNode | TraitMemberNode, str, str | None] | None:
  """Resolves `(decl, defining_uri, enclosing_type_name)` for *call_node*."""
  callee = call_node.callee
  if isinstance(callee, IdentifierNode):
    # Base initializers (`mod.Base(...)`) encode qualified callees as a dotted
    # `IdentifierNode`, so split module prefix before local lookup.
    if "." in callee.name:
      mod_name, sym_name = callee.name.split(".", 1)
      mod_sym = sym_table.lookup(mod_name)
      if not isinstance(mod_sym, ModuleSymbol):
        return None
      target = resolve_module_export_target(
        ls, mod_sym, sym_name, callee.name_span or SourceSpan()
      )
      if target is None:
        return None
      if isinstance(target.decl_node, FuncDeclNode):
        return target.decl_node, target.defining_uri, None
      if isinstance(target.decl_node, StructDeclNode):
        found = _find_struct_init_decl(
          ls, target.decl_node, target.defining_uri
        )
        return (found[0], found[1], target.decl_node.name) if found else None
      return None

    decl = extract_decl_ast(sym_table.lookup(callee.name))
    if isinstance(decl, FuncDeclNode):
      return decl, uri_for_decl(ls, decl, uri), None
    struct_type = sym_table.lookup_type(callee.name)
    if isinstance(struct_type, StructType) and isinstance(
      struct_type.ast_decl, StructDeclNode
    ):
      s_uri = uri_for_decl(ls, struct_type.ast_decl, uri)
      found = _find_struct_init_decl(ls, struct_type.ast_decl, s_uri)
      return (found[0], found[1], struct_type.name) if found else None
    return None

  if isinstance(callee, MemberAccessNode) and callee.member_span is not None:
    m_target = resolve_member_access_target(
      ls,
      ast,
      sym_table,
      node_types,
      uri,
      path or [],
      callee,
      callee.member_span.start_line or 0,
      callee.member_span.start_column or 0,
    )
    if m_target is None:
      return None
    if isinstance(m_target.decl_node, FuncDeclNode | TraitMemberNode):
      return m_target.decl_node, m_target.defining_uri, m_target.owner_name
    if isinstance(m_target.decl_node, StructDeclNode):
      found = _find_struct_init_decl(
        ls, m_target.decl_node, m_target.defining_uri
      )
      return (found[0], found[1], m_target.decl_node.name) if found else None
  return None


def _resolve_argument_node(
  ls: Any,
  ast: ProgramNode,
  sym_table: Any,
  node_types: dict[Any, Any],
  uri: str,
  path: list[ASTNode],
  node: ArgumentNode,
  line: int,
  col: int,
) -> SymbolTarget | None:
  """Resolves named argument label (`param = expr`) or struct init field."""
  if (
    not node.name
    or node.name in NON_RENAMEABLE_NAMES
    or node.name_span is None
    or not node.name_span.contains(line, col)
  ):
    return None
  parent = path[-2] if len(path) >= 2 else None
  if isinstance(parent, StructInitializerNode):
    init_type = unwrap_receiver_type(node_types.get(parent))
    if not isinstance(init_type, StructType):
      init_type = lookup_qualified_type(
        sym_table, parent.struct_name, StructType
      )
    if isinstance(init_type, StructType):
      return find_struct_field_target(
        ls, init_type, node.name, sym_table, uri, node.name_span
      )
    return None
  if isinstance(parent, CallNode):
    resolved = resolve_call_target_decl(
      ls, ast, sym_table, node_types, uri, parent, path=path
    )
    if resolved is None:
      return None
    fn_decl, fn_uri, enc_type = resolved
    if has_extern_annotation(fn_decl):
      return None
    for param in fn_decl.parameters:
      if param.name == node.name:
        return SymbolTarget(
          kind=SymbolKind.PARAMETER,
          name=param.name,
          defining_uri=fn_uri,
          decl_node=param,
          cursor_span=node.name_span,
          owner_name=fn_decl.name,
          owner_decl=fn_decl,
          enclosing_type_name=enc_type,
        )
  return None


def _resolve_identifier_or_move(
  ls: Any,
  ast: ProgramNode,
  sym_table: Any,
  uri: str,
  path: list[ASTNode],
  node: IdentifierNode | MoveNode,
  line: int,
  col: int,
) -> SymbolTarget | None:
  """Resolves an `IdentifierNode` or `MoveNode` reference."""
  if isinstance(node, IdentifierNode) and node.path_spans:
    return _resolve_qualified_path(
      ls, ast, sym_table, uri, node.path_spans, line, col
    )
  span = node.name_span
  if (
    span is None
    or not span.contains(line, col)
    or node.name in NON_RENAMEABLE_NAMES
  ):
    return None

  local = find_local_binding_for_node(path, node, node.name)
  if local is not None:
    return SymbolTarget(
      kind=local.kind,
      name=node.name,
      defining_uri=normalize_uri(uri),
      decl_node=local.decl_node,
      cursor_span=span,
      owner_name=getattr(local.owner_decl, "name", None),
      owner_decl=local.owner_decl,
      enclosing_type_name=local.enclosing_type_name,
    )

  imp_decl = _find_import_alias_decl(ast, node.name)
  if imp_decl is not None:
    return SymbolTarget(
      kind=SymbolKind.IMPORT_ALIAS,
      name=node.name,
      defining_uri=normalize_uri(uri),
      decl_node=imp_decl,
      cursor_span=span,
    )
  if _is_unaliased_import_name(ast, node.name):
    return None

  sym = sym_table.lookup(node.name)
  if isinstance(sym, ModuleSymbol):
    return None
  decl = extract_decl_ast(sym) or extract_decl_ast(
    sym_table.lookup_type(node.name)
  )
  if decl is None:
    return None
  return target_from_top_level_decl(
    ls, decl, uri, span, name_override=node.name
  )


def _find_enclosing_decl(path: list[ASTNode], cls_or_tuple: Any) -> Any:
  return next(
    (anc for anc in reversed(path[:-1]) if isinstance(anc, cls_or_tuple)), None
  )


def _match_type_param_span(
  owner: ASTNode,
  spans: list[NamedSpan],
  uri: str,
  line: int,
  col: int,
) -> SymbolTarget | None:
  for ns in spans:
    if ns.span.contains(line, col) and ns.name not in NON_RENAMEABLE_NAMES:
      return SymbolTarget(
        kind=SymbolKind.TYPE_PARAM,
        name=ns.name,
        defining_uri=uri,
        decl_node=owner,
        cursor_span=ns.span,
        owner_name=getattr(owner, "name", None),
        owner_decl=owner,
      )
  return None


def _resolve_export_specifier(
  ls: Any,
  ast: ProgramNode,
  sym_table: Any,
  uri: str,
  node: ExportSpecifierNode,
  line: int,
  col: int,
) -> SymbolTarget | None:
  if (
    node.alias
    and node.alias_span is not None
    and node.alias_span.contains(line, col)
  ):
    if node.alias in NON_RENAMEABLE_NAMES:
      return None
    return SymbolTarget(
      kind=SymbolKind.EXPORT_ALIAS,
      name=node.alias,
      defining_uri=normalize_uri(uri),
      decl_node=node,
      cursor_span=node.alias_span,
    )
  if (
    node.module_prefix
    and node.module_prefix_span is not None
    and node.module_prefix_span.contains(line, col)
  ):
    imp = _find_import_alias_decl(ast, node.module_prefix)
    if imp is None:
      return None
    return SymbolTarget(
      kind=SymbolKind.IMPORT_ALIAS,
      name=node.module_prefix,
      defining_uri=normalize_uri(uri),
      decl_node=imp,
      cursor_span=node.module_prefix_span,
    )
  if node.symbol_span is not None and node.symbol_span.contains(line, col):
    if node.module_prefix:
      mod_sym = sym_table.lookup(node.module_prefix)
      if isinstance(mod_sym, ModuleSymbol):
        return resolve_module_export_target(
          ls, mod_sym, node.symbol, node.symbol_span
        )
      return None
    sym = sym_table.lookup(node.symbol) or sym_table.lookup_type(node.symbol)
    decl = extract_decl_ast(sym)
    if decl is not None:
      return target_from_top_level_decl(
        ls, decl, uri, node.symbol_span, name_override=node.symbol
      )
  return None


def _resolve_struct_decl(
  ls: Any,
  ast: ProgramNode,
  sym_table: Any,
  uri: str,
  node: StructDeclNode,
  line: int,
  col: int,
) -> SymbolTarget | None:
  if node.name_span is not None and node.name_span.contains(line, col):
    return target_from_top_level_decl(ls, node, uri, node.name_span)
  tp = _match_type_param_span(
    node, node.type_param_spans, normalize_uri(uri), line, col
  )
  if tp is not None:
    return tp
  for segs in node.parent_path_spans:
    res = _resolve_qualified_path(ls, ast, sym_table, uri, segs, line, col)
    if res is not None:
      return res
  return None


def _resolve_impl_block(
  ls: Any,
  ast: ProgramNode,
  sym_table: Any,
  uri: str,
  node: ImplBlockNode,
  line: int,
  col: int,
) -> SymbolTarget | None:
  tp = _match_type_param_span(
    node, node.type_param_spans, normalize_uri(uri), line, col
  )
  if tp is not None:
    return tp
  if node.trait_path_spans:
    res = _resolve_qualified_path(
      ls, ast, sym_table, uri, node.trait_path_spans, line, col
    )
    if res is not None:
      return res
  s_span = node.struct_name_span
  if s_span is not None and s_span.contains(line, col):
    st = sym_table.lookup_type(node.struct_name)
    if isinstance(st, StructType) and st.ast_decl is not None:
      return target_from_top_level_decl(ls, st.ast_decl, uri, s_span)
  return None


def _resolve_func_decl(
  ls: Any,
  sym_table: Any,
  uri: str,
  path: list[ASTNode],
  node: FuncDeclNode,
  line: int,
  col: int,
) -> SymbolTarget | None:
  norm_uri = normalize_uri(uri)
  tp = _match_type_param_span(node, node.type_param_spans, norm_uri, line, col)
  if tp is not None:
    return tp
  if (
    node.name_span is None
    or not node.name_span.contains(line, col)
    or node.name in NON_RENAMEABLE_NAMES
    or has_extern_annotation(node)
  ):
    return None

  impl_block = _find_enclosing_decl(path, ImplBlockNode)
  if impl_block is not None:
    if impl_block.trait_name:
      trait_type = lookup_qualified_type(
        sym_table, impl_block.trait_name, TraitType
      )
      if isinstance(trait_type, TraitType) and isinstance(
        trait_type.ast_decl, TraitDeclNode
      ):
        for member in trait_type.ast_decl.members:
          if member.name == node.name:
            return SymbolTarget(
              kind=SymbolKind.TRAIT_METHOD,
              name=node.name,
              defining_uri=uri_for_decl(ls, trait_type.ast_decl, uri),
              decl_node=member,
              cursor_span=node.name_span,
              owner_name=trait_type.ast_decl.name,
              owner_decl=trait_type.ast_decl,
            )
    st = sym_table.lookup_type(impl_block.struct_name)
    if isinstance(st, StructType):
      found = find_root_struct_method(
        ls, st, node.name, sym_table, uri, node.name_span
      )
      if found is not None:
        return found
      # Un-instantiated generic impl methods are absent from
      # `StructType.methods`.
      return SymbolTarget(
        kind=SymbolKind.STRUCT_METHOD,
        name=node.name,
        defining_uri=uri_for_decl(ls, st.ast_decl or node, uri),
        decl_node=node,
        cursor_span=node.name_span,
        owner_name=st.name,
        owner_decl=st.ast_decl,
      )
    return None

  return target_from_top_level_decl(ls, node, uri, node.name_span)


def _resolve_param_decl(
  path: list[ASTNode],
  node: ParameterNode | LambdaParamNode,
  norm_uri: str,
  line: int,
  col: int,
) -> SymbolTarget | None:
  """Resolves parameter and lambda-parameter declaration tokens."""
  if (
    node.name_span is None
    or not node.name_span.contains(line, col)
    or node.name in NON_RENAMEABLE_NAMES
  ):
    return None
  if isinstance(node, LambdaParamNode):
    return SymbolTarget(
      kind=SymbolKind.LAMBDA_PARAM,
      name=node.name,
      defining_uri=norm_uri,
      decl_node=node,
      cursor_span=node.name_span,
      owner_decl=_find_enclosing_decl(path, LambdaNode),
    )
  owner_fn = _find_enclosing_decl(path, (FuncDeclNode, TraitMemberNode))
  if owner_fn is None or has_extern_annotation(owner_fn):
    return None
  enc_type: str | None = None
  enclosing_impl = _find_enclosing_decl(path, ImplBlockNode)
  if enclosing_impl is not None:
    enc_type = enclosing_impl.trait_name or enclosing_impl.struct_name
  else:
    enclosing_trait = _find_enclosing_decl(path, TraitDeclNode)
    if enclosing_trait is not None:
      enc_type = enclosing_trait.name
  return SymbolTarget(
    kind=SymbolKind.PARAMETER,
    name=node.name,
    defining_uri=norm_uri,
    decl_node=node,
    cursor_span=node.name_span,
    owner_name=owner_fn.name,
    owner_decl=owner_fn,
    enclosing_type_name=enc_type,
  )


def _resolve_member_or_param_decl(
  path: list[ASTNode], node: ASTNode, norm_uri: str, line: int, col: int
) -> SymbolTarget | None:
  """Resolves struct field, enum member, trait member, or param decl tokens."""
  # Member and parameter nodes rely on their enclosing declaration in *path*
  # for owner identity so renames stay scoped to the owning type or callable.
  match node:
    case TraitMemberNode():
      if node.name_span is not None and node.name_span.contains(line, col):
        if node.name in NON_RENAMEABLE_NAMES or has_extern_annotation(node):
          return None
        owner = _find_enclosing_decl(path, TraitDeclNode)
        if owner is not None:
          return SymbolTarget(
            kind=SymbolKind.TRAIT_METHOD,
            name=node.name,
            defining_uri=norm_uri,
            decl_node=node,
            cursor_span=node.name_span,
            owner_name=owner.name,
            owner_decl=owner,
          )
      return _match_type_param_span(
        node, node.type_param_spans, norm_uri, line, col
      )
    case EnumMemberNode() | StructFieldNode():
      if (
        node.name_span is None
        or not node.name_span.contains(line, col)
        or node.name in NON_RENAMEABLE_NAMES
      ):
        return None
      is_enum = isinstance(node, EnumMemberNode)
      owner = _find_enclosing_decl(
        path, EnumDeclNode if is_enum else StructDeclNode
      )
      if owner is None:
        return None
      return SymbolTarget(
        kind=SymbolKind.ENUM_MEMBER if is_enum else SymbolKind.STRUCT_FIELD,
        name=node.name,
        defining_uri=norm_uri,
        decl_node=node,
        cursor_span=node.name_span,
        owner_name=owner.name,
        owner_decl=owner,
      )
    case ParameterNode() | LambdaParamNode():
      return _resolve_param_decl(path, node, norm_uri, line, col)
  return None


def _resolve_decl_node(
  ls: Any,
  ast: ProgramNode,
  sym_table: Any,
  uri: str,
  path: list[ASTNode],
  node: ASTNode,
  line: int,
  col: int,
) -> SymbolTarget | None:
  """Resolves cursor directly on top-level or local declaration tokens."""
  norm_uri = normalize_uri(uri)
  match node:
    case ImportStmtNode(alias=alias, alias_span=a_span):
      if alias and a_span is not None and a_span.contains(line, col):
        return SymbolTarget(
          kind=SymbolKind.IMPORT_ALIAS,
          name=alias,
          defining_uri=norm_uri,
          decl_node=node,
          cursor_span=a_span,
        )
      return None
    case ExportSpecifierNode():
      return _resolve_export_specifier(ls, ast, sym_table, uri, node, line, col)
    case StructDeclNode():
      return _resolve_struct_decl(ls, ast, sym_table, uri, node, line, col)
    case TraitDeclNode():
      if node.name_span is not None and node.name_span.contains(line, col):
        return target_from_top_level_decl(ls, node, uri, node.name_span)
      return _match_type_param_span(
        node, node.type_param_spans, norm_uri, line, col
      )
    case EnumDeclNode():
      if node.name_span is not None and node.name_span.contains(line, col):
        return target_from_top_level_decl(ls, node, uri, node.name_span)
      return None
    case ImplBlockNode():
      return _resolve_impl_block(ls, ast, sym_table, uri, node, line, col)
    case FuncDeclNode():
      return _resolve_func_decl(ls, sym_table, uri, path, node, line, col)
    case VarDeclNode() | HeaderBindingNode():
      return _resolve_binding_decl(node, path, norm_uri, line, col)
    case ForNode():
      return _resolve_for_decl(node, norm_uri, line, col)
    case _:
      return _resolve_member_or_param_decl(path, node, norm_uri, line, col)


def _resolve_binding_decl(
  node: VarDeclNode | HeaderBindingNode,
  path: list[ASTNode],
  norm_uri: str,
  line: int,
  col: int,
) -> SymbolTarget | None:
  if isinstance(node, VarDeclNode) and has_extern_annotation(node):
    return None
  for info in node.binding_spans:
    if info.span.contains(line, col):
      if info.name in NON_RENAMEABLE_NAMES:
        return None
      is_top_level = (
        isinstance(node, VarDeclNode)
        and len(path) == 2
        and isinstance(path[0], ProgramNode)
      )
      return SymbolTarget(
        kind=SymbolKind.GLOBAL_VAR if is_top_level else SymbolKind.LOCAL_VAR,
        name=info.name,
        defining_uri=norm_uri,
        decl_node=node,
        cursor_span=info.span,
      )
  return None


def _resolve_for_decl(
  node: ForNode, norm_uri: str, line: int, col: int
) -> SymbolTarget | None:
  for name, span in (
    (node.key_var, node.key_var_span),
    (node.val_var, node.val_var_span),
    (node.loop_var, node.loop_var_span),
  ):
    if (
      name
      and name not in NON_RENAMEABLE_NAMES
      and span is not None
      and span.contains(line, col)
    ):
      return SymbolTarget(
        kind=SymbolKind.LOCAL_VAR,
        name=name,
        defining_uri=norm_uri,
        decl_node=node,
        cursor_span=span,
      )
  return None


def _resolve_at_codepoint(
  ls: Any,
  ast: ProgramNode,
  sym_table: Any,
  node_types: dict[Any, Any],
  uri: str,
  line: int,
  col: int,
) -> SymbolTarget | None:
  """Resolves a 1-based line and 0-based codepoint column to a SymbolTarget."""
  path = find_node_path_at_position(ast, line, col)
  if not path:
    return None
  node = path[-1]
  # Dispatch by innermost AST node kind; type references check enclosing
  # generic parameters before module/global type lookup to honor shadowing.
  match node:
    case IdentifierNode() | MoveNode():
      return _resolve_identifier_or_move(
        ls, ast, sym_table, uri, path, node, line, col
      )
    case MemberAccessNode():
      return resolve_member_access_target(
        ls, ast, sym_table, node_types, uri, path, node, line, col
      )
    case ArgumentNode():
      return _resolve_argument_node(
        ls, ast, sym_table, node_types, uri, path, node, line, col
      )
    case StructInitializerNode():
      spans = node.path_spans or (
        [NamedSpan(node.struct_name, node.name_span)]
        if node.name_span is not None
        else []
      )
      return _resolve_qualified_path(ls, ast, sym_table, uri, spans, line, col)
    case BasicTypeNode():
      if (
        len(node.path_spans) <= 1
        and node.name_span is not None
        and node.name_span.contains(line, col)
      ):
        tp_owner = _find_type_param_owner(path, node.name)
        if tp_owner is not None:
          return SymbolTarget(
            kind=SymbolKind.TYPE_PARAM,
            name=node.name,
            defining_uri=normalize_uri(uri),
            decl_node=tp_owner,
            cursor_span=node.name_span,
            owner_name=getattr(tp_owner, "name", None),
            owner_decl=tp_owner,
          )
      spans = node.path_spans or (
        [NamedSpan(node.name, node.name_span)]
        if node.name_span is not None
        else []
      )
      return _resolve_qualified_path(ls, ast, sym_table, uri, spans, line, col)
    case ArrayTypeNode():
      return _resolve_qualified_path(
        ls,
        ast,
        sym_table,
        uri,
        node.size_expr_path_spans,
        line,
        col,
        lookup_value=True,
      )
    case _:
      return _resolve_decl_node(
        ls, ast, sym_table, uri, path, node, line, col
      )


def resolve_symbol_at_position(
  ls: Any, uri: str, position: Position
) -> SymbolTarget | None:
  """Resolves the LSP *position* in *uri* to a renameable `SymbolTarget`.

  Returns `None` if the document has syntax errors, the cursor is not on a
  renameable identifier, or the resolved symbol lives in a read-only file.
  """
  if ls.store.has_syntax_errors(uri):
    return None
  if uri not in ls.ast_cache or uri not in ls.symbol_table_cache:
    return None

  ast = ls.ast_cache[uri]
  sym_table = ls.symbol_table_cache[uri]
  node_types = ls.node_types_cache.get(uri, {})

  line = position.line + 1
  line_text = get_doc_line(ls, uri, line)
  col = (
    utf16_to_codepoint(line_text, position.character)
    if line_text is not None
    else position.character
  )

  target = _resolve_at_codepoint(ls, ast, sym_table, node_types, uri, line, col)
  # Support cursor placed immediately at the end of an identifier (`foo|`).
  if (
    target is None
    and col > 0
    and (
      line_text is None
      or (col - 1 < len(line_text) and _is_ident_char(line_text[col - 1]))
    )
  ):
    target = _resolve_at_codepoint(
      ls, ast, sym_table, node_types, uri, line, col - 1
    )

  if target is None or is_readonly_uri(
    ls, target.defining_uri, request_uri=uri
  ):
    return None
  return target
