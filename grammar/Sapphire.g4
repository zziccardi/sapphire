grammar Sapphire;

// ==========================================
// Parser Rules
// ==========================================

program
    : topLevelItem* EOF
    ;

topLevelItem
    : declaration
    | statement
    | importStatement
    | exportStatement
    ;

importStatement
    : IMPORT identifierPath (AS IDENTIFIER)? SEMICOLON
    ;

exportStatement
    : EXPORT LBRACE (exportSpecifier (COMMA exportSpecifier)* COMMA?)? RBRACE
    ;

exportSpecifier
    : (IDENTIFIER DOT)? IDENTIFIER (AS IDENTIFIER)?
    ;

identifierPath
    : IDENTIFIER (DOT IDENTIFIER)*
    ;

annotation
    : AT (IDENTIFIER | EXPORT | IMPORT) (LPAREN STRING_LIT RPAREN)?
    ;

declaration
    : structDeclaration
    | enumDeclaration
    | implBlock
    | traitDeclaration
    | functionDeclaration
    | variableDeclarationStatement
    ;

enumDeclaration
    : ENUM IDENTIFIER LBRACE (enumMember (COMMA enumMember)* COMMA?)? RBRACE
    ;

enumMember
    : IDENTIFIER (ASSIGN (SUB? INT_LIT | STRING_LIT))?
    ;

typeParamList
    : LT IDENTIFIER (COMMA IDENTIFIER)* GT
    ;

typeArgumentList
    : LT type (COMMA type)* GT
    ;

structDeclaration
    : (STRUCT | PROTO_KEYWORD) IDENTIFIER typeParamList? (COLON identifierPath (COMMA identifierPath)*)? LBRACE structField* RBRACE
    ;

structField
    : STATIC? (LET | VAR) IDENTIFIER (COLON type)? (ASSIGN expression)? SEMICOLON
    ;

implBlock
    : IMPL typeParamList? (traitName=identifierPath typeArgumentList? FOR)? structName=IDENTIFIER typeArgumentList? LBRACE implMember* RBRACE
    ;

implMember
    : annotation* (STATIC | VAR)? functionDeclaration
    ;

traitDeclaration
    : annotation* TRAIT IDENTIFIER typeParamList? LBRACE traitMember* RBRACE
    ;

returnTypeList
    : type (COMMA type)*
    ;

traitMember
    : annotation* (STATIC | VAR)? FUNC IDENTIFIER typeParamList? LPAREN parameterList? RPAREN (COLON returnTypeList)? (block | SEMICOLON)
    ;

functionDeclaration
    : annotation* FUNC functionName typeParamList? LPAREN parameterList? RPAREN (COLON (baseInitializerList | returnTypeList))? block
    ;

baseInitializerList
    : baseInitializer (COMMA baseInitializer)*
    ;

baseInitializer
    : identifierPath typeArgumentList? LPAREN argumentList? RPAREN
    ;

functionName
    : IDENTIFIER
    | INIT
    ;

parameterList
    : parameter (COMMA parameter)*
    ;

parameter
    : VAR? (SELF | IDENTIFIER) (COLON type)? (ASSIGN expression)?
    ;

type
    : baseType
    | functionType
    | collectionType
    | type QUESTION
    | type COALESCE
    | LPAREN type RPAREN
    ;

collectionType
    : LBRACKET keyType=type (COLON valType=type | SEMICOLON (size=INT_LIT | sizePath=identifierPath))? RBRACKET
    ;

baseType
    : INT_TYPE
    | FLOAT_TYPE
    | BOOL_TYPE
    | identifierPath typeArgumentList?
    ;

functionParamTypes
    : type (COMMA type)*
    ;

multiReturnTypeList
    : type COMMA type (COMMA type)*
    ;

functionType
    : LPAREN functionParamTypes? RPAREN ARROW (LPAREN RPAREN | LPAREN multiReturnTypeList RPAREN | type)
    ;

statement
    : block
    | variableDeclarationStatement
    | assignmentStatement
    | ifStatement
    | guardStatement
    | whileStatement
    | forStatement
    | matchStatement
    | returnStatement
    | breakStatement
    | continueStatement
    | yieldStatement
    | expressionStatement
    ;

matchStatement
    : matchExpression SEMICOLON?
    ;

breakStatement
    : BREAK SEMICOLON
    ;

continueStatement
    : CONTINUE SEMICOLON
    ;

yieldStatement
    : YIELD (expression (COMMA expression)*)? SEMICOLON
    ;

matchExpression
    : MATCH expression LBRACE (matchCase (COMMA matchCase)* COMMA?)? RBRACE
    ;

matchCase
    : matchPattern ARROW (block | expression)
    ;

matchPattern
    : ELLIPSIS
    | nonLambdaExpression (COMMA nonLambdaExpression)*
    ;

block
    : LBRACE statement* RBRACE
    ;

varBinding
    : IDENTIFIER (COLON type)?
    ;

varBindingList
    : varBinding (COMMA varBinding)*
    ;

expressionList
    : expression (COMMA expression)*
    ;

variableDeclarationStatement
    : annotation* (LET | VAR) varBindingList (ASSIGN expressionList)? SEMICOLON
    ;

targetList
    : expression (COMMA expression)*
    ;

assignmentStatement
    : targetList (ASSIGN | ADD_ASSIGN | SUB_ASSIGN | MUL_ASSIGN | DIV_ASSIGN | MOD_ASSIGN) expressionList SEMICOLON
    ;

expressionStatement
    : expression SEMICOLON
    ;

returnStatement
    : RETURN (expression (COMMA expression)*)? SEMICOLON
    ;

ifStatement
    : IF expression block (ELSE ifStatement | ELSE block)?
    | IF letOrVarBinding (SEMICOLON letOrVarBinding)* (SEMICOLON expression)? block (ELSE ifStatement | ELSE block)?
    ;

guardStatement
    : GUARD expression ELSE block
    | GUARD letOrVarBinding (SEMICOLON letOrVarBinding)* (SEMICOLON expression)? ELSE block
    ;

whileStatement
    : WHILE expression block
    ;

letOrVarBinding
    : (LET | VAR) varBindingList (ASSIGN | UNWRAP_ASSIGN) expression
    ;

forStatement
    : FOR VAR? IDENTIFIER (COMMA IDENTIFIER)? IN expression block
    ;

expression
    : lambdaExpression                                                                # LambdaExpr
    | nonLambdaExpression                                                             # NonLambdaExpr
    ;

nonLambdaExpression
    : nonLambdaExpression LBRACKET expression RBRACKET                                          # IndexExpr
    | nonLambdaExpression typeArgumentList? LPAREN argumentList? RPAREN                         # CallExpr
    | nonLambdaExpression (DOT | OPT_DOT) memberAccess                                          # MemberAccessExpr
    | (SUB | ADD | NOT) nonLambdaExpression                                                     # UnaryExpr
    | CLONE postfixExpression (LBRACE statement* RBRACE)? (IN postfixExpression)?               # CloneExpr
    | MOVE IDENTIFIER                                                                           # MoveExpr
    | COPY postfixExpression                                                                    # CopyExpr
    | nonLambdaExpression AS type                                                               # CastExpr
    | nonLambdaExpression (MUL | DIV | MOD) nonLambdaExpression                                 # MultiplicativeExpr
    | nonLambdaExpression (ADD | SUB) nonLambdaExpression                                       # AdditiveExpr
    | nonLambdaExpression (LT | LE | GT | GE) nonLambdaExpression                               # RelationalExpr
    | nonLambdaExpression (EQ | NEQ) nonLambdaExpression                                        # EqualityExpr
    | nonLambdaExpression COALESCE nonLambdaExpression                                          # CoalesceExpr
    | nonLambdaExpression AND nonLambdaExpression                                               # LogicalAndExpr
    | nonLambdaExpression OR nonLambdaExpression                                                # LogicalOrExpr
    | <assoc=right> nonLambdaExpression QUESTION expression COLON expression                    # TernaryExpr
    | postfixExpression                                                                         # PostfixExpr
    ;

postfixExpression
    : postfixExpression LBRACKET expression RBRACKET                                            # PostfixIndexExpr
    | postfixExpression typeArgumentList? LPAREN argumentList? RPAREN                           # PostfixCallExpr
    | postfixExpression (DOT | OPT_DOT) memberAccess                                            # PostfixMemberAccessExpr
    | primaryExpression                                                                         # PostfixPrimaryExpr
    ;

lambdaExpression
    : lambdaParameters ARROW type block
    | lambdaParameters ARROW (block | expression)
    ;

lambdaParameters
    : IDENTIFIER
    | LPAREN (lambdaParameter (COMMA lambdaParameter)*)? RPAREN
    ;

lambdaParameter
    : IDENTIFIER (COLON type)?
    ;

argumentList
    : argument (COMMA argument)*
    ;

argument
    : IDENTIFIER ASSIGN expression
    | expression
    ;

memberAccess
    : IDENTIFIER
    | PROTO
    | INIT
    ;

primaryExpression
    : literal
    | IDENTIFIER
    | SELF
    | arrayLiteral
    | mapLiteral
    | LPAREN expression RPAREN
    | structInitializer
    | matchExpression
    ;

mapLiteral
    : LBRACE (mapEntry (COMMA mapEntry)* COMMA?)? RBRACE
    ;

mapEntry
    : expression COLON expression
    ;

structInitializer
    : identifierPath typeArgumentList? LBRACE structInitFieldList? RBRACE (IN postfixExpression)?
    ;

structInitFieldList
    : structInitField (COMMA structInitField)* COMMA?
    ;

structInitField
    : IDENTIFIER ASSIGN expression
    ;

literal
    : INT_LIT
    | FLOAT_LIT
    | STRING_LIT
    | INTERPOLATED_STRING_LIT
    | TRUE
    | FALSE
    | NONE
    ;

arrayLiteral
    : LBRACKET (expression (COMMA expression)* COMMA?)? RBRACKET
    ;


// ==========================================
// Lexer Rules
// ==========================================

// Keywords
ENUM : 'enum';
PROTO_KEYWORD : 'proto';
LET : 'let';
VAR : 'var';
FUNC : 'func';
STRUCT : 'struct';
IMPL : 'impl';
TRAIT : 'trait';
FOR : 'for';
IN : 'in';
STATIC : 'static';
CLONE : 'clone';
MOVE : 'move';
COPY : 'copy';
IF : 'if';
ELSE : 'else';
GUARD : 'guard';
WHILE : 'while';
BREAK : 'break';
CONTINUE : 'continue';
NONE : 'none';
RETURN : 'return';
MATCH : 'match';
YIELD : 'yield';
TRUE : 'true';
FALSE : 'false';
SELF : 'self';
IMPORT : 'import';
EXPORT : 'export';
AS : 'as';

// Special keywords/identifiers
INIT : '__init__';
PROTO : '__proto__';

// Primitive Types
INT_TYPE : 'int';
FLOAT_TYPE : 'float';
BOOL_TYPE : 'bool';

// Operators
ASSIGN : '=';
UNWRAP_ASSIGN : '?=';
ADD_ASSIGN : '+=';
SUB_ASSIGN : '-=';
MUL_ASSIGN : '*=';
DIV_ASSIGN : '/=';
MOD_ASSIGN : '%=';

ARROW : '->';
COLON : ':';
QUESTION : '?';
COALESCE : '??';
SEMICOLON : ';';
COMMA : ',';
DOT : '.';
OPT_DOT : '?.';
ELLIPSIS : '...';

EQ : '==';
NEQ : '!=';
LT : '<';
LE : '<=';
GT : '>';
GE : '>=';

ADD : '+';
SUB : '-';
MUL : '*';
DIV : '/';
MOD : '%';

AND : '&&';
OR : '||';
NOT : '!';

LPAREN : '(';
RPAREN : ')';
LBRACE : '{';
RBRACE : '}';
LBRACKET : '[';
RBRACKET : ']';
AT : '@';

// Literals & Identifiers
IDENTIFIER : [a-zA-Z_][a-zA-Z0-9_]*;

INT_LIT : [0-9]+;
FLOAT_LIT : [0-9]+ '.' [0-9]+;
STRING_LIT : '"' (~["\\] | '\\' .)* '"';
INTERPOLATED_STRING_LIT
    : 'f"' ( '{{' | '}}' | '\\' . | FSTRING_INTERP | ~["\\{] )* '"'
    ;

fragment FSTRING_INTERP
    : '{' ( '/*' .*? '*/' | '//' ~[\r\n]* | 'f"' ( '{{' | '}}' | '\\' . | FSTRING_INTERP | ~["\\{] )* '"' | '"' (~["\\] | '\\' .)* '"' | '\\' . | FSTRING_INTERP | ~["\\{}] )* '}'
    ;

// Whitespace and Comments
WS : [ \t\r\n]+ -> skip;
LINE_COMMENT : '//' ~[\r\n]* -> skip;
BLOCK_COMMENT : '/*' .*? '*/' -> skip;
