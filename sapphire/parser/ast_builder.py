# pyright: reportIncompatibleMethodOverride=false

from __future__ import annotations

from typing import Any, override

from antlr4.ParserRuleContext import ParserRuleContext
from antlr4.Token import Token
from antlr4.tree.Tree import TerminalNodeImpl

from sapphire.common.errors import SapphireSyntaxError
from sapphire.parser.ast import (
  AnnotationNode,
  ArrayTypeNode,
  AssignmentNode,
  ASTNode,
  BasicTypeNode,
  BlockNode,
  BreakNode,
  CallNode,
  ContinueNode,
  DeclNode,
  EnumDeclNode,
  EnumMemberNode,
  ExportSpecifierNode,
  ExportStmtNode,
  ExprStmtNode,
  ForNode,
  FuncDeclNode,
  FunctionTypeNode,
  GuardStmtNode,
  HeaderBindingNode,
  IdentifierNode,
  IfNode,
  ImplBlockNode,
  ImplMemberNode,
  ImportStmtNode,
  MapTypeNode,
  NamedSpan,
  OptionalTypeNode,
  ParameterNode,
  ProgramNode,
  ReturnNode,
  SourceSpan,
  StmtNode,
  StructDeclNode,
  StructFieldNode,
  TraitDeclNode,
  TraitMemberNode,
  TypeNode,
  VarDeclNode,
  WhileNode,
)
from sapphire.parser.ast_builder_exprs import ASTBuilderExprsMixin


class ASTBuilder(ASTBuilderExprsMixin):
  """Walks the ANTLR Parse Tree and constructs a Sapphire AST."""

  @override
  def visit(self, tree: Any) -> Any:
    # This override is only needed for the language server to track token
    # locations.
    # It does not affect compilation/transpilation.
    if tree is None:
      return None
    node = super().visit(tree)
    if (
      isinstance(node, ASTNode)
      and isinstance(tree, ParserRuleContext)
      and tree.start is not None
    ):
      node.start_line = tree.start.line
      node.start_column = tree.start.column
      if tree.stop is not None:
        node.end_line = tree.stop.line
        node.end_column = tree.stop.column + len(tree.stop.text)
        if node.start_line == node.end_line:
          node.length = node.end_column - node.start_column
    return node

  @override
  def visitProgram(self, ctx: Any) -> ProgramNode:
    declarations = []
    imports = []
    export_block = None
    for item in ctx.topLevelItem():
      node = self.visit(item)
      if isinstance(node, ImportStmtNode):
        imports.append(node)
      elif isinstance(node, ExportStmtNode):
        if export_block is not None:
          raise SapphireSyntaxError(
            "Only a single export block is allowed per file.",
            line=node.start_line,
            column=node.start_column,
          )
        export_block = node
      elif node is not None:
        declarations.append(node)
    return ProgramNode(declarations, imports=imports, export_block=export_block)

  @override
  def visitTopLevelItem(self, ctx: Any) -> ASTNode | None:
    if ctx and ctx.children:
      return self.visit(ctx.getChild(0))
    return None

  @override
  def visitImportStatement(self, ctx: Any) -> ImportStmtNode:
    path = ctx.identifierPath().getText()
    alias = ctx.IDENTIFIER().getText() if ctx.IDENTIFIER() else None
    node = ImportStmtNode(path=path, alias=alias)
    if ctx.identifierPath():
      token = ctx.identifierPath().start
      node.path_span = SourceSpan(
        start_line=token.line,
        start_column=token.column,
        length=len(ctx.identifierPath().getText()),
      )
    return node

  @override
  def visitExportStatement(self, ctx: Any) -> ExportStmtNode:
    specifiers = [self.visit(spec) for spec in ctx.exportSpecifier()]
    return ExportStmtNode(specifiers=specifiers)

  @override
  def visitExportSpecifier(self, ctx: Any) -> ExportSpecifierNode:
    has_dot = ctx.DOT() is not None
    has_as = ctx.AS() is not None
    identifiers = ctx.IDENTIFIER()

    module_prefix = None
    symbol = ""
    alias = None

    if has_dot:
      module_prefix = identifiers[0].getText()
      symbol = identifiers[1].getText() if len(identifiers) > 1 else ""
      if has_as and len(identifiers) > 2:
        alias = identifiers[2].getText()
    else:
      symbol = identifiers[0].getText() if identifiers else ""
      if has_as and len(identifiers) > 1:
        alias = identifiers[1].getText()

    return ExportSpecifierNode(
      symbol=symbol, module_prefix=module_prefix, alias=alias
    )

  @override
  def visitDeclaration(self, ctx: Any) -> DeclNode:
    return self.visit(ctx.getChild(0))

  @override
  def visitAnnotation(self, ctx: Any) -> AnnotationNode:
    name_token = ctx.IDENTIFIER() or ctx.EXPORT() or ctx.IMPORT()
    name = name_token.getText()
    arg = ctx.STRING_LIT().getText()[1:-1] if ctx.STRING_LIT() else None
    node = AnnotationNode(name, arg)
    token = name_token.getSymbol()
    at_token = ctx.AT().getSymbol()
    node.at_span = SourceSpan(
      start_line=at_token.line, start_column=at_token.column, length=1
    )
    node.name_span = SourceSpan(
      start_line=token.line,
      start_column=token.column,
      length=len(token.text),
    )
    node.length = len(token.text)
    node.start_line = at_token.line
    node.start_column = at_token.column
    node.end_line = token.line
    node.end_column = token.column + len(token.text)
    if ctx.RPAREN():
      rparen = ctx.RPAREN().getSymbol()
      node.end_line = rparen.line
      node.end_column = rparen.column + 1
    return node

  @override
  def visitTypeParamList(self, ctx: Any) -> list[str]:
    return [id_token.getText() for id_token in ctx.IDENTIFIER()]

  @override
  def visitTypeArgumentList(self, ctx: Any) -> list[TypeNode]:
    return [self.visit(t) for t in ctx.type_()]

  @override
  def visitStructDeclaration(self, ctx: Any) -> StructDeclNode:
    name = ctx.IDENTIFIER().getText()
    parent_paths = ctx.identifierPath() or []
    parent_names = [p.getText() for p in parent_paths]
    type_params = (
      self.visitTypeParamList(ctx.typeParamList())
      if ctx.typeParamList()
      else []
    )
    fields = (
      [self.visit(field) for field in ctx.structField()]
      if ctx.structField()
      else []
    )
    is_prototype = ctx.PROTO_KEYWORD() is not None
    node = StructDeclNode(
      name, parent_names, fields, is_prototype, type_params=type_params
    )
    # Positioning for Language Server:
    name_token = ctx.IDENTIFIER().getSymbol()
    node.name_span = SourceSpan(
      start_line=name_token.line,
      start_column=name_token.column,
      length=len(name_token.text),
    )
    node.parent_spans = []
    for p in parent_paths:
      start_sym = p.start
      p_text = p.getText()
      node.parent_spans.append(
        NamedSpan(
          name=p_text,
          span=SourceSpan(
            start_line=start_sym.line,
            start_column=start_sym.column,
            length=len(p_text),
          ),
        )
      )
    return node

  @override
  def visitEnumDeclaration(self, ctx: Any) -> EnumDeclNode:
    name = ctx.IDENTIFIER().getText()
    members = [self.visit(member) for member in ctx.enumMember()]
    node = EnumDeclNode(name, members)
    name_token = ctx.IDENTIFIER().getSymbol()
    node.name_span = SourceSpan(
      start_line=name_token.line,
      start_column=name_token.column,
      length=len(name_token.text),
    )
    return node

  @override
  def visitEnumMember(self, ctx: Any) -> EnumMemberNode:
    name = ctx.IDENTIFIER().getText()
    val = None
    if ctx.INT_LIT():
      val = int(ctx.INT_LIT().getText())
      if ctx.SUB():
        val = -val
    elif ctx.STRING_LIT():
      raw_str = ctx.STRING_LIT().getText()
      val = raw_str[1:-1]
    node = EnumMemberNode(name, val)
    name_token = ctx.IDENTIFIER().getSymbol()
    node.name_span = SourceSpan(
      start_line=name_token.line,
      start_column=name_token.column,
      length=len(name_token.text),
    )
    return node

  @override
  def visitStructField(self, ctx: Any) -> StructFieldNode:
    is_static = ctx.STATIC() is not None
    is_mutable = ctx.VAR() is not None
    name = ctx.IDENTIFIER().getText()
    field_type = self.visit(ctx.type_()) if ctx.type_() else None
    default_expr = self.visit(ctx.expression()) if ctx.expression() else None
    node = StructFieldNode(
      is_mutable, name, field_type, default_expr, is_static=is_static
    )
    # Positioning for Language Server:
    name_token = ctx.IDENTIFIER().getSymbol()
    node.name_span = SourceSpan(
      start_line=name_token.line,
      start_column=name_token.column,
      length=len(name_token.text),
    )
    return node

  @override
  def visitImplBlock(self, ctx: Any) -> ImplBlockNode:
    trait_name = None
    if ctx.traitName is not None:
      tn: Any = ctx.traitName
      trait_name = (
        tn.getText()
        if isinstance(tn, (ParserRuleContext, TerminalNodeImpl))
        else (tn.text if isinstance(tn, Token) else str(tn))
      )
    sn: Any = ctx.structName
    struct_name = (
      sn.getText()
      if isinstance(sn, (ParserRuleContext, TerminalNodeImpl))
      else (sn.text if isinstance(sn, Token) else str(sn))
    )
    tpl = ctx.typeParamList()
    if tpl:
      type_params = self.visitTypeParamList(
        tpl[0] if isinstance(tpl, list) else tpl
      )
    else:
      type_params = []

    type_args_list = ctx.typeArgumentList()
    trait_type_args = []
    struct_type_args = []
    if ctx.traitName and ctx.FOR():
      if len(type_args_list) == 2:
        trait_type_args = self.visitTypeArgumentList(type_args_list[0])
        struct_type_args = self.visitTypeArgumentList(type_args_list[1])
      elif len(type_args_list) == 1:
        for_start = ctx.FOR().getSymbol().tokenIndex
        arg_start = type_args_list[0].start.tokenIndex
        if arg_start < for_start:
          trait_type_args = self.visitTypeArgumentList(type_args_list[0])
        else:
          struct_type_args = self.visitTypeArgumentList(type_args_list[0])
    else:
      if len(type_args_list) == 1:
        struct_type_args = self.visitTypeArgumentList(type_args_list[0])

    members = [self.visit(m) for m in ctx.implMember()]

    node = ImplBlockNode(
      struct_name,
      trait_name,
      members,
      type_params=type_params,
      trait_type_args=trait_type_args,
      struct_type_args=struct_type_args,
    )
    # Positioning for Language Server:
    struct_token = ctx.structName
    s_line = struct_token.line if isinstance(struct_token, Token) else None
    s_col = struct_token.column if isinstance(struct_token, Token) else None
    node.struct_name_span = SourceSpan(
      start_line=s_line, start_column=s_col, length=len(struct_name)
    )
    if trait_name and ctx.traitName is not None:
      trait_token = (
        ctx.traitName.start
        if isinstance(ctx.traitName, ParserRuleContext)
        else ctx.traitName
      )
      t_line = trait_token.line if isinstance(trait_token, Token) else None
      t_col = trait_token.column if isinstance(trait_token, Token) else None
      node.trait_name_span = SourceSpan(
        start_line=t_line, start_column=t_col, length=len(trait_name)
      )
    return node

  @override
  def visitImplMember(self, ctx: Any) -> ImplMemberNode:
    leading_annotations = (
      [self.visit(a) for a in ctx.annotation()] if ctx.annotation() else []
    )
    modifier = None
    if ctx.STATIC():
      modifier = "static"
    elif ctx.VAR():
      modifier = "var"
    func_decl = self.visit(ctx.functionDeclaration())
    if leading_annotations:
      func_decl.annotations = leading_annotations + func_decl.annotations
    return ImplMemberNode(modifier, func_decl)

  @override
  def visitTraitDeclaration(self, ctx: Any) -> TraitDeclNode:
    annotations = (
      [self.visit(a) for a in ctx.annotation()] if ctx.annotation() else []
    )
    name = ctx.IDENTIFIER().getText()
    type_params = (
      self.visitTypeParamList(ctx.typeParamList())
      if ctx.typeParamList()
      else []
    )
    members = [self.visit(m) for m in ctx.traitMember()]
    node = TraitDeclNode(
      name, members, type_params=type_params, annotations=annotations
    )
    # Positioning for Language Server:
    name_token = ctx.IDENTIFIER().getSymbol()
    node.name_span = SourceSpan(
      start_line=name_token.line,
      start_column=name_token.column,
      length=len(name_token.text),
    )
    return node

  @override
  def visitReturnTypeList(self, ctx: Any) -> list[TypeNode]:
    return [self.visit(t) for t in ctx.type_()]

  @override
  def visitTraitMember(self, ctx: Any) -> TraitMemberNode:
    annotations = (
      [self.visit(a) for a in ctx.annotation()] if ctx.annotation() else []
    )
    modifier = None
    if ctx.STATIC():
      modifier = "static"
    elif ctx.VAR():
      modifier = "var"
    name = ctx.IDENTIFIER().getText()
    type_params = (
      self.visitTypeParamList(ctx.typeParamList())
      if ctx.typeParamList()
      else []
    )
    params = self.visit(ctx.parameterList()) if ctx.parameterList() else []
    return_types = (
      self.visit(ctx.returnTypeList()) if ctx.returnTypeList() else []
    )
    body = self.visit(ctx.block()) if ctx.block() else None
    node = TraitMemberNode(
      name,
      params,
      return_types,
      modifier=modifier,
      annotations=annotations,
      type_params=type_params,
      body=body,
    )
    # Positioning for Language Server:
    name_token = ctx.IDENTIFIER().getSymbol()
    node.name_span = SourceSpan(
      start_line=name_token.line,
      start_column=name_token.column,
      length=len(name_token.text),
    )
    return node

  @override
  def visitFunctionDeclaration(self, ctx: Any) -> FuncDeclNode:
    annotations = (
      [self.visit(a) for a in ctx.annotation()] if ctx.annotation() else []
    )
    name = ctx.functionName().getText()
    tp_ctx = ctx.typeParamList()
    type_params = self.visitTypeParamList(tp_ctx) if tp_ctx else []
    params = self.visit(ctx.parameterList()) if ctx.parameterList() else []
    return_types = (
      self.visit(ctx.returnTypeList()) if ctx.returnTypeList() else []
    )
    base_initializers = (
      self.visitBaseInitializerList(ctx.baseInitializerList())
      if ctx.baseInitializerList()
      else []
    )
    body = self.visit(ctx.block()) if ctx.block() else None
    node = FuncDeclNode(
      name,
      params,
      return_types,
      body,
      annotations=annotations,
      type_params=type_params,
      base_initializers=base_initializers,
    )
    # Positioning for Language Server:
    fn_name_ctx = ctx.functionName()
    name_tok_node = (
      (fn_name_ctx.IDENTIFIER() or fn_name_ctx.INIT()) if fn_name_ctx else None
    )
    if name_tok_node is not None:
      name_token = name_tok_node.getSymbol()
      node.name_span = SourceSpan(
        start_line=name_token.line,
        start_column=name_token.column,
        length=len(name_token.text),
      )
    return node

  @override
  def visitBaseInitializerList(self, ctx: Any) -> list[CallNode]:
    return [self.visit(b) for b in ctx.baseInitializer()]

  @override
  def visitBaseInitializer(self, ctx: Any) -> CallNode:
    id_path = ctx.identifierPath()
    callee_name = id_path.getText()
    callee = IdentifierNode(callee_name)
    start_tok = id_path.start
    stop_tok = id_path.stop
    callee.start_line = start_tok.line
    callee.start_column = start_tok.column
    if stop_tok is not None:
      end_col = stop_tok.column + len(stop_tok.text)
      callee.end_line = stop_tok.line
      callee.end_column = end_col
      if start_tok.line == stop_tok.line:
        callee.length = end_col - start_tok.column
    callee.name_span = SourceSpan(
      start_line=start_tok.line,
      start_column=start_tok.column,
      length=callee.length or len(callee_name),
    )
    type_args = (
      self.visitTypeArgumentList(ctx.typeArgumentList())
      if ctx.typeArgumentList()
      else []
    )
    args = self.visit(ctx.argumentList()) if ctx.argumentList() else []
    return CallNode(callee, args, type_args=type_args)

  @override
  def visitParameterList(self, ctx: Any) -> list[ParameterNode]:
    return [self.visit(p) for p in ctx.parameter()]

  @override
  def visitParameter(self, ctx: Any) -> ParameterNode:
    is_mutable = ctx.VAR() is not None
    if ctx.SELF():
      name = "self"
      name_token = ctx.SELF().getSymbol()
    else:
      name_token = (
        ctx.IDENTIFIER().getSymbol() if ctx.IDENTIFIER() else ctx.start
      )
      name = (
        name_token.text
        if isinstance(name_token, Token) and name_token.text
        else "p"
      )

    param_type = self.visit(ctx.type_()) if ctx.type_() else None
    default_expr = self.visit(ctx.expression()) if ctx.expression() else None
    node = ParameterNode(is_mutable, name, param_type, default_expr)
    # Positioning for Language Server:
    name_len = (
      len(name_token.text)
      if isinstance(name_token, Token) and name_token.text
      else len(name)
    )
    node.name_span = SourceSpan(
      start_line=name_token.line,
      start_column=name_token.column,
      length=name_len,
    )
    return node

  @override
  def visitType(self, ctx: Any) -> TypeNode:
    if ctx.QUESTION():
      base: Any = (
        self.visit(ctx.type_()) if ctx.type_() else self.visitChildren(ctx)
      )
      return OptionalTypeNode(base)
    elif ctx.COALESCE():
      base_co: Any = (
        self.visit(ctx.type_()) if ctx.type_() else self.visitChildren(ctx)
      )
      inner = OptionalTypeNode(base_co)
      if ctx.start is not None:
        co_tok = ctx.COALESCE().getSymbol()
        end_col = co_tok.column + 1
        inner.start_line = ctx.start.line
        inner.start_column = ctx.start.column
        inner.end_line = co_tok.line
        inner.end_column = end_col
        if ctx.start.line == co_tok.line:
          inner.length = end_col - ctx.start.column
      return OptionalTypeNode(inner)
    elif ctx.baseType():
      return self.visit(ctx.baseType())
    elif ctx.functionType():
      return self.visit(ctx.functionType())
    elif ctx.collectionType():
      return self.visit(ctx.collectionType())
    else:
      return self.visit(ctx.type_())

  @override
  def visitCollectionType(self, ctx: Any) -> TypeNode:
    key_type = self.visit(ctx.keyType)
    if ctx.valType:
      val_type = self.visit(ctx.valType)
      return MapTypeNode(key_type, val_type)
    elif ctx.size:
      return ArrayTypeNode(key_type, size=int(ctx.size.text))
    elif ctx.sizePath:
      return ArrayTypeNode(key_type, size_expr=ctx.sizePath.getText())
    else:
      return ArrayTypeNode(key_type)

  @override
  def visitBaseType(self, ctx: Any) -> BasicTypeNode:
    type_args = (
      self.visitTypeArgumentList(ctx.typeArgumentList())
      if ctx.typeArgumentList()
      else []
    )
    name = (
      ctx.identifierPath().getText() if ctx.identifierPath() else ctx.getText()
    )
    node = BasicTypeNode(name, type_args=type_args)
    # Positioning for Language Server:
    token = ctx.start
    node.name_span = SourceSpan(
      start_line=token.line, start_column=token.column, length=len(name)
    )
    return node

  @override
  def visitFunctionType(self, ctx: Any) -> FunctionTypeNode:
    param_types = (
      [self.visit(t) for t in ctx.functionParamTypes().type_()]
      if ctx.functionParamTypes()
      else []
    )
    if ctx.multiReturnTypeList():
      return_types = [self.visit(t) for t in ctx.multiReturnTypeList().type_()]
    elif ctx.type_():
      return_types = [self.visit(ctx.type_())]
    else:
      return_types = []
    return FunctionTypeNode(param_types, return_types)

  @override
  def visitStatement(self, ctx: Any) -> StmtNode | None:
    if ctx and ctx.getChildCount() > 0 and ctx.getChild(0) is not None:
      return self.visit(ctx.getChild(0))
    return None

  @override
  def visitBlock(self, ctx: Any) -> BlockNode:
    statements = [self.visit(s) for s in ctx.statement() if s is not None]
    statements = [s for s in statements if s is not None]
    return BlockNode(statements)

  @override
  def visitVarBinding(self, ctx: Any):
    name = ctx.IDENTIFIER().getText()
    val_type = self.visit(ctx.type_()) if ctx.type_() else None
    token = ctx.IDENTIFIER().getSymbol()
    return {"name": name, "val_type": val_type, "token": token}

  @override
  def visitVariableDeclarationStatement(self, ctx: Any) -> VarDeclNode:
    annotations = (
      [self.visit(a) for a in ctx.annotation()] if ctx.annotation() else []
    )
    is_mutable = ctx.VAR() is not None
    bindings = [
      self.visitVarBinding(b) for b in ctx.varBindingList().varBinding()
    ]
    names = [b["name"] for b in bindings]
    val_types = [b["val_type"] for b in bindings]
    exprs = (
      [self.visit(e) for e in ctx.expressionList().expression()]
      if ctx.expressionList()
      else []
    )
    node = VarDeclNode(
      is_mutable, names, val_types, exprs, annotations=annotations
    )
    if bindings:
      name_token = bindings[0]["token"]
      node.name_span = SourceSpan(
        start_line=name_token.line,
        start_column=name_token.column,
        length=len(name_token.text),
      )
      node.binding_spans = [
        NamedSpan(
          name=b["name"],
          span=SourceSpan(
            start_line=b["token"].line,
            start_column=b["token"].column,
            length=len(b["token"].text),
          ),
          val_type=b["val_type"],
        )
        for b in bindings
      ]
    return node

  @override
  def visitAssignmentStatement(self, ctx: Any) -> AssignmentNode:
    targets = [self.visit(t) for t in ctx.targetList().expression()]
    op = ctx.getChild(1).getText()
    exprs = [self.visit(e) for e in ctx.expressionList().expression()]
    return AssignmentNode(targets, op, exprs)

  @override
  def visitExpressionStatement(self, ctx: Any) -> ExprStmtNode:
    return ExprStmtNode(self.visit(ctx.expression()))

  @override
  def visitMatchStatement(self, ctx: Any) -> ExprStmtNode:
    match_expr = self.visit(ctx.matchExpression())
    match_expr.is_statement = True
    node = ExprStmtNode(match_expr)
    node.start_line = ctx.start.line
    node.start_column = ctx.start.column
    return node

  @override
  def visitReturnStatement(self, ctx: Any) -> ReturnNode:
    exprs = (
      [self.visit(e) for e in ctx.expression()] if ctx.expression() else []
    )
    return ReturnNode(exprs)

  @override
  def visitBreakStatement(self, ctx: Any) -> BreakNode:
    return BreakNode()

  @override
  def visitContinueStatement(self, ctx: Any) -> ContinueNode:
    return ContinueNode()

  @override
  def visitIfStatement(self, ctx: Any) -> IfNode:
    else_block = None
    if ctx.block(1):
      else_block = self.visit(ctx.block(1))
    elif ctx.ifStatement():
      else_block = self.visit(ctx.ifStatement())

    bindings = []
    if ctx.letOrVarBinding():
      b_contexts = (
        ctx.letOrVarBinding()
        if isinstance(ctx.letOrVarBinding(), list)
        else [ctx.letOrVarBinding()]
      )
      bindings = [self.visit(b) for b in b_contexts]

    condition = None
    if ctx.expression():
      condition = self.visit(ctx.expression())

    then_block = self.visit(ctx.block(0))
    return IfNode(
      condition=condition,
      then_block=then_block,
      else_block=else_block,
      bindings=bindings,
    )

  @override
  def visitWhileStatement(self, ctx: Any) -> WhileNode:
    condition = self.visit(ctx.expression())
    block = self.visit(ctx.block())
    return WhileNode(condition, block)

  @override
  def visitGuardStatement(self, ctx: Any) -> GuardStmtNode:
    bindings = []
    if ctx.letOrVarBinding():
      b_contexts = (
        ctx.letOrVarBinding()
        if isinstance(ctx.letOrVarBinding(), list)
        else [ctx.letOrVarBinding()]
      )
      bindings = [self.visit(b) for b in b_contexts]

    condition = None
    if ctx.expression():
      condition = self.visit(ctx.expression())

    else_block = self.visit(ctx.block())
    return GuardStmtNode(
      else_block=else_block, bindings=bindings, condition=condition
    )

  @override
  def visitLetOrVarBinding(self, ctx: Any) -> HeaderBindingNode:
    is_mutable = ctx.VAR() is not None
    is_unwrap = ctx.UNWRAP_ASSIGN() is not None
    expr = self.visit(ctx.expression())

    bindings = ctx.varBindingList().varBinding()
    let_names = [b.IDENTIFIER().getText() for b in bindings]
    let_name = let_names[0]
    type_nodes: list[TypeNode | None] = []
    binding_spans: list[NamedSpan] = []
    for b in bindings:
      tok = b.IDENTIFIER().getSymbol()
      b_type: TypeNode | None = self.visit(b.type_()) if b.type_() else None
      type_nodes.append(b_type)
      binding_spans.append(
        NamedSpan(
          name=tok.text,
          span=SourceSpan(
            start_line=tok.line, start_column=tok.column, length=len(tok.text)
          ),
          val_type=b_type,
        )
      )
    type_node = type_nodes[0]
    first_token = bindings[0].IDENTIFIER().getSymbol()

    node = HeaderBindingNode(
      is_mutable,
      let_name,
      type_node,
      expr,
      is_unwrap,
      let_names=let_names,
      type_nodes=type_nodes,
    )
    node.let_name_span = SourceSpan(
      start_line=first_token.line,
      start_column=first_token.column,
      length=len(first_token.text),
    )
    node.binding_spans = binding_spans
    return node

  @override
  def visitForStatement(self, ctx: Any) -> ForNode:
    is_mutable = ctx.VAR() is not None
    id_nodes = ctx.IDENTIFIER()
    if len(id_nodes) >= 2:
      key_token = id_nodes[0].getSymbol()
      val_token = id_nodes[1].getSymbol()
      key_var = key_token.text
      val_var = val_token.text
      loop_var = key_var
    elif len(id_nodes) == 1:
      key_token = None
      val_token = id_nodes[0].getSymbol()
      key_var = None
      val_var = val_token.text
      loop_var = val_var
    else:
      key_token = None
      val_token = None
      key_var = None
      val_var = ""
      loop_var = ""

    iterable = self.visit(ctx.expression())
    block = self.visit(ctx.block())
    node = ForNode(
      is_mutable, loop_var, iterable, block, key_var=key_var, val_var=val_var
    )
    if key_token:
      node.key_var_span = SourceSpan(
        start_line=key_token.line,
        start_column=key_token.column,
        length=len(key_token.text),
      )
    if val_token:
      node.val_var_span = SourceSpan(
        start_line=val_token.line,
        start_column=val_token.column,
        length=len(val_token.text),
      )

    var_token = key_token or val_token
    if var_token:
      node.loop_var_span = SourceSpan(
        start_line=var_token.line,
        start_column=var_token.column,
        length=len(var_token.text),
      )
    return node

  # ==========================================
  # Expression labeled alternatives visitor
  # ==========================================
