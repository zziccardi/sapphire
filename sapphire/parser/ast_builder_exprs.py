# pyright: reportIncompatibleMethodOverride=false
"""Expression, literal, f-string, and match AST builder visitors.

Extracted from `sapphire/parser/ast_builder.py`.
"""

from __future__ import annotations

from dataclasses import fields as dataclass_fields
from typing import Any, override

from antlr4.tree.Tree import TerminalNodeImpl

from sapphire.common.errors import SapphireSyntaxError
from sapphire.common.string_escapes import decode_sapphire_escape_at
from sapphire.parser.ast import (
  ArgumentNode,
  ArrayLiteralNode,
  ASTNode,
  BinaryOpNode,
  CallNode,
  CastExprNode,
  CloneNode,
  CopyNode,
  EllipsisPatternNode,
  IdentifierNode,
  IndexExprNode,
  InterpolatedStringNode,
  LambdaCaptureNode,
  LambdaNode,
  LambdaParamNode,
  LiteralNode,
  MapEntryNode,
  MapLiteralNode,
  MatchCaseNode,
  MatchExprNode,
  MemberAccessNode,
  MoveNode,
  NamedSpan,
  SourceSpan,
  StructInitializerNode,
  TernaryExprNode,
  UnaryOpNode,
  YieldNode,
)
from sapphire.parser.gen.SapphireVisitor import SapphireVisitor


class ASTBuilderExprsMixin(SapphireVisitor):
  """Constructs expression, literal, and match AST nodes."""

  @staticmethod
  def _span_from_terminal(term: Any) -> SourceSpan | None:
    """Builds a single-line SourceSpan from an ANTLR terminal node."""
    if not isinstance(term, TerminalNodeImpl):
      return None
    token = term.getSymbol()
    if token is None or token.text is None:
      return None
    return SourceSpan(
      start_line=token.line,
      start_column=token.column,
      length=len(token.text),
    )

  @classmethod
  def _identifier_path_spans(cls, id_path_ctx: Any) -> list[NamedSpan]:
    """Extracts per-segment NamedSpan entries from an `identifierPath` ctx."""
    if id_path_ctx is None or not hasattr(id_path_ctx, "IDENTIFIER"):
      return []
    spans: list[NamedSpan] = []
    for ident in id_path_ctx.IDENTIFIER():
      span = cls._span_from_terminal(ident)
      if span is not None:
        spans.append(NamedSpan(name=ident.getText(), span=span))
    return spans

  @override
  def visit(self, tree: Any) -> Any:
    return super().visit(tree)

  @override
  def visitNonLambdaExpr(self, ctx: Any) -> ASTNode:
    return self.visit(ctx.nonLambdaExpression())

  @override
  def visitMultiplicativeExpr(self, ctx: Any) -> BinaryOpNode:
    left = self.visit(ctx.nonLambdaExpression(0))
    op = ctx.getChild(1).getText()
    right = self.visit(ctx.nonLambdaExpression(1))
    return BinaryOpNode(left, op, right)

  @override
  def visitAdditiveExpr(self, ctx: Any) -> BinaryOpNode:
    left = self.visit(ctx.nonLambdaExpression(0))
    op = ctx.getChild(1).getText()
    right = self.visit(ctx.nonLambdaExpression(1))
    return BinaryOpNode(left, op, right)

  @override
  def visitRelationalExpr(self, ctx: Any) -> BinaryOpNode:
    left = self.visit(ctx.nonLambdaExpression(0))
    op = ctx.getChild(1).getText()
    right = self.visit(ctx.nonLambdaExpression(1))
    return BinaryOpNode(left, op, right)

  @override
  def visitEqualityExpr(self, ctx: Any) -> BinaryOpNode:
    left = self.visit(ctx.nonLambdaExpression(0))
    op = ctx.getChild(1).getText()
    right = self.visit(ctx.nonLambdaExpression(1))
    return BinaryOpNode(left, op, right)

  @override
  def visitLogicalAndExpr(self, ctx: Any) -> BinaryOpNode:
    left = self.visit(ctx.nonLambdaExpression(0))
    right = self.visit(ctx.nonLambdaExpression(1))
    return BinaryOpNode(left, "&&", right)

  @override
  def visitLogicalOrExpr(self, ctx: Any) -> BinaryOpNode:
    left = self.visit(ctx.nonLambdaExpression(0))
    right = self.visit(ctx.nonLambdaExpression(1))
    return BinaryOpNode(left, "||", right)

  @override
  def visitTernaryExpr(self, ctx: Any) -> TernaryExprNode:
    condition = self.visit(ctx.nonLambdaExpression())
    true_expr = self.visit(ctx.expression(0))
    false_expr = self.visit(ctx.expression(1))
    return TernaryExprNode(condition, true_expr, false_expr)

  @override
  def visitCoalesceExpr(self, ctx: Any) -> BinaryOpNode:
    left = self.visit(ctx.nonLambdaExpression(0))
    right = self.visit(ctx.nonLambdaExpression(1))
    return BinaryOpNode(left, "??", right)

  @override
  def visitUnaryExpr(self, ctx: Any) -> UnaryOpNode:
    op = ctx.getChild(0).getText()
    expr = self.visit(ctx.nonLambdaExpression())
    return UnaryOpNode(op, expr)

  @override
  def visitCastExpr(self, ctx: Any) -> CastExprNode:
    expr = self.visit(ctx.nonLambdaExpression())
    target_type = self.visit(ctx.type_())
    return CastExprNode(expr, target_type)

  @override
  def visitCloneExpr(self, ctx: Any) -> CloneNode:
    expr = self.visit(ctx.postfixExpression(0))
    initializer_block = None
    if ctx.LBRACE() is not None:
      initializer_block = [self.visit(s) for s in ctx.statement()]
    arena_expr = None
    if ctx.IN() is not None:
      arena_expr = self.visit(ctx.postfixExpression(1))
    return CloneNode(expr, initializer_block, arena_expr)

  @override
  def visitMoveExpr(self, ctx: Any) -> MoveNode:
    ident: Any = ctx.IDENTIFIER()
    name = ident.getText()
    node = MoveNode(name)
    token = ident.getSymbol() if isinstance(ident, TerminalNodeImpl) else None
    if token is not None:
      node.name_span = SourceSpan(
        start_line=token.line, start_column=token.column, length=len(name)
      )
    return node

  @override
  def visitCopyExpr(self, ctx: Any) -> CopyNode:
    expr = self.visit(ctx.postfixExpression())
    return CopyNode(expr)

  @override
  def visitIndexExpr(self, ctx: Any) -> IndexExprNode:
    array = self.visit(ctx.nonLambdaExpression())
    index = self.visit(ctx.expression())
    return IndexExprNode(array, index)

  @override
  def visitArgumentList(self, ctx: Any) -> list[ArgumentNode]:
    return [self.visit(arg) for arg in ctx.argument()]

  @override
  def visitArgument(self, ctx: Any) -> ArgumentNode:
    if ctx.IDENTIFIER():
      name = ctx.IDENTIFIER().getText()
      expr = self.visit(ctx.expression())
      node = ArgumentNode(name, expr)
      # Positioning for Language Server:
      name_token = ctx.IDENTIFIER().getSymbol()
      node.name_span = SourceSpan(
        start_line=name_token.line,
        start_column=name_token.column,
        length=len(name_token.text),
      )
      return node
    else:
      expr = self.visit(ctx.expression())
      return ArgumentNode(None, expr)

  def _build_member_access(self, receiver: ASTNode, ctx) -> MemberAccessNode:
    is_optional = ctx.OPT_DOT() is not None
    member = ctx.memberAccess().getText()
    node = MemberAccessNode(receiver, member, is_optional)
    # Positioning for Language Server:
    member_token = ctx.memberAccess().start
    node.member_span = SourceSpan(
      start_line=member_token.line,
      start_column=member_token.column,
      length=len(member_token.text),
    )
    return node

  @override
  def visitCallExpr(self, ctx: Any) -> CallNode:
    callee = self.visit(ctx.nonLambdaExpression())
    type_args = (
      self.visit(ctx.typeArgumentList()) if ctx.typeArgumentList() else []
    )
    args = self.visit(ctx.argumentList()) if ctx.argumentList() else []
    return CallNode(callee, args, type_args=type_args)

  @override
  def visitMemberAccessExpr(self, ctx: Any) -> MemberAccessNode:
    return self._build_member_access(self.visit(ctx.nonLambdaExpression()), ctx)

  @override
  def visitPostfixExpr(self, ctx: Any) -> ASTNode:
    return self.visit(ctx.postfixExpression())

  @override
  def visitPostfixIndexExpr(self, ctx: Any) -> IndexExprNode:
    array = self.visit(ctx.postfixExpression())
    index = self.visit(ctx.expression())
    return IndexExprNode(array, index)

  @override
  def visitPostfixCallExpr(self, ctx: Any) -> CallNode:
    callee = self.visit(ctx.postfixExpression())
    type_args = (
      self.visit(ctx.typeArgumentList()) if ctx.typeArgumentList() else []
    )
    args = self.visit(ctx.argumentList()) if ctx.argumentList() else []
    return CallNode(callee, args, type_args=type_args)

  @override
  def visitPostfixMemberAccessExpr(self, ctx: Any) -> MemberAccessNode:
    return self._build_member_access(self.visit(ctx.postfixExpression()), ctx)

  @override
  def visitPostfixPrimaryExpr(self, ctx: Any) -> ASTNode:
    return self.visit(ctx.primaryExpression())

  @override
  def visitLambdaExpr(self, ctx: Any) -> LambdaNode:
    return self.visit(ctx.lambdaExpression())

  @override
  def visitLambdaExpression(self, ctx: Any) -> LambdaNode:
    captures = (
      self.visit(ctx.lambdaCaptureList()) if ctx.lambdaCaptureList() else []
    )
    params = self.visit(ctx.lambdaParameters())
    return_type = self.visit(ctx.type_()) if ctx.type_() else None
    body_ctx = ctx.block() or ctx.expression()
    body = self.visit(body_ctx)
    return LambdaNode(params, return_type, body, captures=captures)

  @override
  def visitLambdaCaptureList(self, ctx: Any) -> list[LambdaCaptureNode]:
    return [self.visit(item) for item in ctx.lambdaCaptureItem()]

  @override
  def visitLambdaCaptureItem(self, ctx: Any) -> LambdaCaptureNode:
    mode = "move" if ctx.MOVE() else "copy"
    ident = ctx.IDENTIFIER()
    name = ident.getText()
    node = LambdaCaptureNode(mode=mode, name=name)
    tok = ident.getSymbol()
    node.name_span = SourceSpan(
      start_line=tok.line, start_column=tok.column, length=len(tok.text)
    )
    return node

  @override
  def visitLambdaParameters(self, ctx: Any) -> list[LambdaParamNode]:
    if ctx.IDENTIFIER():
      ident = ctx.IDENTIFIER()
      name = ident.getText()
      node = LambdaParamNode(name, None)
      tok = ident.getSymbol()
      node.start_line = tok.line
      node.start_column = tok.column
      node.end_line = tok.line
      node.end_column = tok.column + len(tok.text)
      node.length = len(tok.text)
      node.name_span = SourceSpan(
        start_line=tok.line, start_column=tok.column, length=len(tok.text)
      )
      return [node]
    else:
      return [self.visit(p) for p in ctx.lambdaParameter()]

  @override
  def visitLambdaParameter(self, ctx: Any) -> LambdaParamNode:
    ident = ctx.IDENTIFIER()
    name = ident.getText()
    param_type = self.visit(ctx.type_()) if ctx.type_() else None
    node = LambdaParamNode(name, param_type)
    tok = ident.getSymbol()
    node.name_span = SourceSpan(
      start_line=tok.line, start_column=tok.column, length=len(tok.text)
    )
    return node

  @override
  def visitPrimaryExpression(self, ctx: Any) -> ASTNode:
    if ctx.literal():
      return self.visit(ctx.literal())
    elif ctx.IDENTIFIER():
      node = IdentifierNode(ctx.IDENTIFIER().getText())
      token = ctx.IDENTIFIER().getSymbol()
      node.name_span = SourceSpan(
        start_line=token.line, start_column=token.column, length=len(token.text)
      )
      return node
    elif ctx.SELF():
      node = IdentifierNode("self")
      token = ctx.SELF().getSymbol()
      node.name_span = SourceSpan(
        start_line=token.line, start_column=token.column, length=len(token.text)
      )
      return node
    elif ctx.arrayLiteral():
      return self.visit(ctx.arrayLiteral())
    elif ctx.mapLiteral():
      return self.visit(ctx.mapLiteral())
    elif ctx.structInitializer():
      return self.visit(ctx.structInitializer())
    elif ctx.matchExpression():
      return self.visit(ctx.matchExpression())
    else:
      node = self.visit(ctx.expression())
      if isinstance(node, ASTNode):
        node.is_parenthesized = True
      return node

  @override
  def visitLiteral(self, ctx: Any) -> ASTNode:
    if ctx.INT_LIT():
      return LiteralNode(int(ctx.INT_LIT().getText()), "int")
    elif ctx.FLOAT_LIT():
      return LiteralNode(float(ctx.FLOAT_LIT().getText()), "float")
    elif ctx.STRING_LIT():
      val = ctx.STRING_LIT().getText()[1:-1]
      return LiteralNode(val, "string")
    elif ctx.INTERPOLATED_STRING_LIT():
      token = ctx.INTERPOLATED_STRING_LIT().getSymbol()
      raw_text = token.text[2:-1]
      return self._parse_interpolated_string(
        raw_text,
        base_line=token.line,
        base_column=token.column + 2,
      )
    elif ctx.TRUE():
      return LiteralNode(True, "bool")
    elif ctx.FALSE():
      return LiteralNode(False, "bool")
    else:
      return LiteralNode(None, "none")

  def _offset_ast_positions(
    self, node: ASTNode, line_offset: int, col_offset: int
  ) -> None:
    """Shifts 1-based line and 0-based column attributes on an AST subtree."""
    if node.start_line is not None:
      if node.start_line == 1 and node.start_column is not None:
        node.start_column += col_offset
      node.start_line += line_offset
    if node.end_line is not None:
      if node.end_line == 1 and node.end_column is not None:
        node.end_column += col_offset
      node.end_line += line_offset
    for f in dataclass_fields(node):
      val = getattr(node, f.name)
      if isinstance(val, SourceSpan):
        setattr(node, f.name, val.offset(line_offset, col_offset))
      elif isinstance(val, ASTNode):
        self._offset_ast_positions(val, line_offset, col_offset)
      elif isinstance(val, list):
        for idx, item in enumerate(val):
          if isinstance(item, ASTNode):
            self._offset_ast_positions(item, line_offset, col_offset)
          elif isinstance(item, NamedSpan):
            val[idx] = NamedSpan(
              name=item.name,
              span=item.span.offset(line_offset, col_offset),
              val_type=item.val_type,
            )

  @staticmethod
  def _compute_fstring_expr_offset(
    raw_text: str, start_expr: int, base_line: int, base_column: int
  ) -> tuple[int, int]:
    """Computes `(line_offset, col_offset)` for an interpolation expression."""
    prefix = raw_text[:start_expr]
    if "\n" in prefix:
      return (
        (base_line - 1) + prefix.count("\n"),
        len(prefix) - prefix.rfind("\n") - 1,
      )
    return base_line - 1, base_column + start_expr

  @staticmethod
  def _scan_fstring_brace_end(
    raw_text: str,
    start_expr: int,
    expr_line_offset: int,
    expr_col_offset: int,
  ) -> int:
    """Scans from *start_expr* to the matching closing `}` of an interpolation.

    Tracks nested string, f-string, and brace frames so quoted `{` or `}`
    inside nested f-strings (e.g. `f"{f"a {"}"}"}"`) do not corrupt depth.
    """
    n = len(raw_text)
    i = start_expr
    scan_stack: list[str] = ["interp"]

    while i < n and scan_stack:
      c = raw_text[i]
      top = scan_stack[-1]
      if top == "str":
        if c == "\\":
          i += 2
          continue
        if c == '"':
          scan_stack.pop()
        i += 1
        continue
      if top == "fstr":
        if c == "\\":
          i += 2
          continue
        if c == '"':
          scan_stack.pop()
          i += 1
        elif c in ("{", "}") and i + 1 < n and raw_text[i + 1] == c:
          i += 2
        elif c == "{":
          scan_stack.append("interp")
          i += 1
        else:
          i += 1
        continue

      # Expression / brace frame: handle escapes, comments, strings, braces.
      if c == "\\":
        i += 2
        continue
      if c == "/" and i + 1 < n and raw_text[i + 1] == "*":
        end_comment = raw_text.find("*/", i + 2)
        if end_comment == -1:
          i = n
          break
        i = end_comment + 2
        continue
      if c == "/" and i + 1 < n and raw_text[i + 1] == "/":
        end_line = raw_text.find("\n", i + 2)
        i = n if end_line == -1 else end_line + 1
        continue
      if (
        c == "f"
        and i + 1 < n
        and raw_text[i + 1] == '"'
        and (
          i == start_expr
          or not (raw_text[i - 1].isalnum() or raw_text[i - 1] == "_")
        )
      ):
        scan_stack.append("fstr")
        i += 2
      elif c == '"':
        scan_stack.append("str")
        i += 1
      elif c == "{":
        scan_stack.append("brace")
        i += 1
      elif c == "}":
        scan_stack.pop()
        if not scan_stack:
          break
        i += 1
      else:
        i += 1

    if scan_stack:
      raise SapphireSyntaxError(
        "Unterminated '{' in f-string interpolation.",
        line=expr_line_offset + 1,
        column=max(0, expr_col_offset - 1),
      )
    return i

  def _parse_fstring_subexpr(
    self,
    expr_str: str,
    expr_line_offset: int,
    expr_col_offset: int,
  ) -> ASTNode:
    """Parses a single `{expr}` payload inside an interpolated string."""
    from antlr4 import Token

    from sapphire.parser.error_listener import CustomErrorListener
    from sapphire.parser.parse_utils import parse_source

    if not expr_str.strip():
      raise SapphireSyntaxError(
        "Empty interpolation expression '{}' in f-string.",
        line=expr_line_offset + 1,
        column=expr_col_offset,
      )

    err_listener = CustomErrorListener(quiet=True)
    parse_res = parse_source(
      expr_str,
      rule="expression",
      error_listener=err_listener,
      require_eof=True,
    )
    tokens = parse_res.token_stream
    expr_tree = parse_res.tree

    if err_listener.errors > 0:
      diag = err_listener.diagnostics[0]
      err_line = (
        diag.line + expr_line_offset
        if diag.line is not None
        else expr_line_offset + 1
      )
      if diag.line == 1 and diag.column is not None:
        err_col = diag.column + expr_col_offset
      elif diag.column is not None:
        err_col = diag.column
      else:
        err_col = expr_col_offset
      raise SapphireSyntaxError(
        f"Invalid expression in f-string interpolation: {diag.message}",
        line=err_line,
        column=err_col,
      )

    if tokens.LA(1) != Token.EOF:
      extra_tok = tokens.LT(1)
      assert extra_tok is not None
      tok_line = extra_tok.line + expr_line_offset
      tok_col = (
        extra_tok.column + expr_col_offset
        if extra_tok.line == 1
        else extra_tok.column
      )
      raise SapphireSyntaxError(
        f"Unexpected token '{extra_tok.text}' in f-string interpolation.",
        line=tok_line,
        column=tok_col,
      )

    expr_ast = self.visit(expr_tree)
    if expr_ast is None:
      raise SapphireSyntaxError(
        "Invalid expression in f-string interpolation.",
        line=expr_line_offset + 1,
        column=expr_col_offset,
      )
    self._offset_ast_positions(expr_ast, expr_line_offset, expr_col_offset)
    return expr_ast

  def _parse_interpolated_string(
    self, raw_text: str, base_line: int = 1, base_column: int = 0
  ) -> InterpolatedStringNode:
    parts: list[ASTNode] = []
    current_lit: list[str] = []
    i = 0
    n = len(raw_text)

    while i < n:
      ch = raw_text[i]
      if ch == "{":
        if i + 1 < n and raw_text[i + 1] == "{":
          current_lit.append("{")
          i += 2
          continue
        if current_lit:
          parts.append(LiteralNode("".join(current_lit), "string"))
          current_lit = []
        start_expr = i + 1
        expr_line_offset, expr_col_offset = self._compute_fstring_expr_offset(
          raw_text, start_expr, base_line, base_column
        )
        end_expr = self._scan_fstring_brace_end(
          raw_text, start_expr, expr_line_offset, expr_col_offset
        )
        expr_str = raw_text[start_expr:end_expr]
        i = end_expr + 1  # Skip closing '}'
        parts.append(
          self._parse_fstring_subexpr(
            expr_str, expr_line_offset, expr_col_offset
          )
        )
      elif ch == "}":
        if i + 1 < n and raw_text[i + 1] == "}":
          current_lit.append("}")
          i += 2
          continue
        raise SapphireSyntaxError(
          "Unescaped '}' in interpolated string; use '}}' for a literal '}'.",
          line=base_line,
          column=base_column + i,
        )
      elif ch == "\\":
        decoded_esc, i = decode_sapphire_escape_at(
          raw_text, i, allow_braces=True
        )
        current_lit.append(decoded_esc)
      else:
        current_lit.append(ch)
        i += 1

    if current_lit:
      parts.append(LiteralNode("".join(current_lit), "string"))

    return InterpolatedStringNode(parts)

  @override
  def visitArrayLiteral(self, ctx: Any) -> ArrayLiteralNode:
    elements = [self.visit(expr) for expr in ctx.expression()]
    return ArrayLiteralNode(elements)

  @override
  def visitMapLiteral(self, ctx: Any) -> MapLiteralNode:
    entries = (
      [self.visit(entry) for entry in ctx.mapEntry()] if ctx.mapEntry() else []
    )
    return MapLiteralNode(entries)

  @override
  def visitMapEntry(self, ctx: Any) -> MapEntryNode:
    key = self.visit(ctx.expression(0))
    value = self.visit(ctx.expression(1))
    return MapEntryNode(key, value)

  @override
  def visitStructInitializer(self, ctx: Any) -> StructInitializerNode:
    struct_name = ctx.identifierPath().getText()
    type_args = (
      self.visit(ctx.typeArgumentList()) if ctx.typeArgumentList() else []
    )
    fields = []
    if ctx.structInitFieldList():
      fields = self.visit(ctx.structInitFieldList())
    arena_expr = None
    if ctx.IN() is not None:
      arena_expr = self.visit(ctx.postfixExpression())
    node = StructInitializerNode(
      struct_name, fields, arena_expr, type_args=type_args
    )
    # Positioning for Language Server:
    start_token = ctx.identifierPath().start
    node.name_span = SourceSpan(
      start_line=start_token.line,
      start_column=start_token.column,
      length=len(struct_name),
    )
    node.path_spans = self._identifier_path_spans(ctx.identifierPath())
    return node

  @override
  def visitStructInitFieldList(self, ctx: Any) -> list[ArgumentNode]:
    return [self.visit(field) for field in ctx.structInitField()]

  @override
  def visitStructInitField(self, ctx: Any) -> ArgumentNode:
    ident: Any = ctx.IDENTIFIER()
    name = ident.getText()
    expr_ctx = ctx.expression()
    name_token = (
      ident.getSymbol() if isinstance(ident, TerminalNodeImpl) else None
    )
    if expr_ctx is None:
      raise SapphireSyntaxError(
        f"Field '{name}' in struct initializer must be assigned an expression "
        "using '='.",
        line=name_token.line if name_token is not None else None,
        column=name_token.column if name_token is not None else None,
      )
    expr = self.visit(expr_ctx)
    node = ArgumentNode(name, expr)
    # Positioning for Language Server:
    if name_token is not None:
      node.name_span = SourceSpan(
        start_line=name_token.line,
        start_column=name_token.column,
        length=len(name_token.text),
      )
    return node

  @override
  def visitYieldStatement(self, ctx: Any) -> YieldNode:
    exprs = (
      [self.visit(e) for e in ctx.expression()] if ctx.expression() else []
    )
    return YieldNode(exprs)

  @override
  def visitMatchExpression(self, ctx: Any) -> MatchExprNode:
    subject = self.visit(ctx.expression())
    cases = [self.visit(case_ctx) for case_ctx in ctx.matchCase()]
    return MatchExprNode(subject, cases)

  @override
  def visitMatchCase(self, ctx: Any) -> MatchCaseNode:
    patterns = self.visit(ctx.matchPattern())
    if ctx.block():
      body = self.visit(ctx.block())
    else:
      body = self.visit(ctx.expression())
    return MatchCaseNode(patterns, body)

  @override
  def visitMatchPattern(self, ctx: Any) -> list[ASTNode]:
    if ctx.ELLIPSIS():
      node = EllipsisPatternNode()
      tok = ctx.ELLIPSIS().getSymbol()
      node.start_line = tok.line
      node.start_column = tok.column
      node.end_line = tok.line
      node.end_column = tok.column + len(tok.text)
      node.length = len(tok.text)
      return [node]
    return [self.visit(expr_ctx) for expr_ctx in ctx.nonLambdaExpression()]
