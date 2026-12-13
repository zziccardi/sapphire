const CONTROL_KEYWORDS = new Set([
  '__init__',
  '__proto__',
  'as',
  'break',
  'clone',
  'continue',
  'copy',
  'else',
  'export',
  'for',
  'guard',
  'if',
  'import',
  'in',
  'match',
  'move',
  'return',
  'while',
  'yield',
]);

const MODIFIER_KEYWORDS = new Set([
  'enum',
  'func',
  'impl',
  'let',
  'proto',
  'static',
  'struct',
  'trait',
  'var',
]);

const CONSTANTS = new Set(['false', 'none', 'self', 'true']);

const BUILTIN_TYPES = new Set([
  'Arena',
  'Array',
  'Coroutine',
  'Dynamic',
  'Map',
  'Range',
  'Ref',
  'SharedRef',
  'String',
  'WeakRef',
  'bool',
  'float',
  'int',
  'void',
]);

function escapeHtml(text: string): string {
  return text
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;');
}

function wrap(cls: string, text: string): string {
  return `<span class="hl-${cls}">${escapeHtml(text)}</span>`;
}

function isIdentStart(ch: string): boolean {
  return (ch >= 'a' && ch <= 'z') || (ch >= 'A' && ch <= 'Z') || ch === '_';
}

function isIdentPart(ch: string): boolean {
  return isIdentStart(ch) || (ch >= '0' && ch <= '9');
}

function isDigit(ch: string): boolean {
  return ch >= '0' && ch <= '9';
}

function tokenizeRange(code: string, start: number, end: number): string {
  let out = '';
  let i = start;

  while (i < end) {
    const ch = code[i];
    const next = i + 1 < end ? code[i + 1] : '';

    // Line comment
    if (ch === '/' && next === '/') {
      let j = i + 2;
      while (j < end && code[j] !== '\n') j += 1;
      out += wrap('comment', code.slice(i, j));
      i = j;
      continue;
    }

    // Block comment
    if (ch === '/' && next === '*') {
      let j = i + 2;
      while (j + 1 < end && !(code[j] === '*' && code[j + 1] === '/')) j += 1;
      j = j + 1 < end ? j + 2 : end;
      out += wrap('comment', code.slice(i, j));
      i = j;
      continue;
    }

    // f-string: f"..."
    if (
      ch === 'f' &&
      next === '"' &&
      (i === start || !isIdentPart(code[i - 1]))
    ) {
      out += wrap('string', 'f"');
      i += 2;
      let chunkStart = i;
      while (i < end && code[i] !== '"') {
        if (code[i] === '\\' && i + 1 < end) {
          i += 2;
          continue;
        }
        if (code[i] === '{' && code[i + 1] === '{') {
          i += 2;
          continue;
        }
        if (code[i] === '}' && code[i + 1] === '}') {
          i += 2;
          continue;
        }
        if (code[i] === '{') {
          if (i > chunkStart) {
            out += wrap('string', code.slice(chunkStart, i));
          }
          out += escapeHtml('{');
          i += 1;
          const exprStart = i;
          let depth = 1;
          let inStr = false;
          while (i < end && depth > 0) {
            if (inStr) {
              if (code[i] === '\\' && i + 1 < end) {
                i += 2;
                continue;
              }
              if (code[i] === '"') inStr = false;
              i += 1;
              continue;
            }
            if (code[i] === '"') {
              inStr = true;
            } else if (code[i] === '{') {
              depth += 1;
            } else if (code[i] === '}') {
              depth -= 1;
              if (depth === 0) break;
            }
            i += 1;
          }
          out += tokenizeRange(code, exprStart, i);
          if (i < end && code[i] === '}') {
            out += escapeHtml('}');
            i += 1;
          }
          chunkStart = i;
          continue;
        }
        i += 1;
      }
      if (i > chunkStart) {
        out += wrap('string', code.slice(chunkStart, i));
      }
      if (i < end && code[i] === '"') {
        out += wrap('string', '"');
        i += 1;
      }
      continue;
    }

    // Standard double-quoted string
    if (ch === '"') {
      let j = i + 1;
      while (j < end && code[j] !== '"') {
        if (code[j] === '\\' && j + 1 < end) {
          j += 2;
        } else {
          j += 1;
        }
      }
      if (j < end && code[j] === '"') j += 1;
      out += wrap('string', code.slice(i, j));
      i = j;
      continue;
    }

    // Annotation / decorator: @extern, @export, @test, ...
    if (ch === '@' && i + 1 < end && isIdentStart(code[i + 1])) {
      let j = i + 2;
      while (j < end && isIdentPart(code[j])) j += 1;
      out += wrap('annotation', code.slice(i, j));
      i = j;
      continue;
    }

    // Number literal
    if (isDigit(ch) && (i === start || !isIdentPart(code[i - 1]))) {
      let j = i + 1;
      while (j < end && isDigit(code[j])) j += 1;
      if (j + 1 < end && code[j] === '.' && isDigit(code[j + 1])) {
        j += 2;
        while (j < end && isDigit(code[j])) j += 1;
      }
      out += wrap('number', code.slice(i, j));
      i = j;
      continue;
    }

    // Identifier / keyword / type / function call
    if (isIdentStart(ch)) {
      let j = i + 1;
      while (j < end && isIdentPart(code[j])) j += 1;
      const word = code.slice(i, j);
      if (CONTROL_KEYWORDS.has(word) || MODIFIER_KEYWORDS.has(word)) {
        out += wrap('keyword', word);
      } else if (CONSTANTS.has(word)) {
        out += wrap('const', word);
      } else if (BUILTIN_TYPES.has(word)) {
        out += wrap('type', word);
      } else if (word[0] >= 'A' && word[0] <= 'Z' && /[a-z]/.test(word)) {
        out += wrap('type', word);
      } else {
        let k = j;
        while (k < end && (code[k] === ' ' || code[k] === '\t')) k += 1;
        if (k < end && code[k] === '(') {
          out += wrap('func', word);
        } else {
          out += escapeHtml(word);
        }
      }
      i = j;
      continue;
    }

    out += escapeHtml(ch);
    i += 1;
  }

  return out;
}

/**
 * Highlight Sapphire source code into safe HTML spans for the playground editor.
 * Appends a trailing space when ending in a newline so <pre> height matches <textarea>.
 */
export function highlightSapphireToHtml(code: string): string {
  const html = tokenizeRange(code, 0, code.length);
  return code.endsWith('\n') ? `${html} ` : html;
}
