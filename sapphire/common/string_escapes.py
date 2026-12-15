"""Canonical Sapphire string escape decoding and backend-safe encoding."""

_SIMPLE_ESCAPES = {
  "n": "\n",
  "r": "\r",
  "t": "\t",
  "\\": "\\",
  '"': '"',
  "'": "'",
  "0": "\0",
}

_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


def decode_sapphire_escape_at(
  raw: str, i: int, *, allow_braces: bool = False
) -> tuple[str, int]:
  """Decodes a single backslash escape starting at ``raw[i] == '\\\\'``.

  Returns ``(decoded_text, next_index)``. When ``allow_braces`` is True
  (interpolated f-strings), ``\\{`` and ``\\}`` decode to literal braces.
  Lone UTF-16 surrogate escapes (``\\uD800``..``\\uDFFF``) are preserved
  verbatim rather than producing invalid Unicode scalar values.
  """
  n = len(raw)
  if i + 1 >= n:
    return ("\\", i + 1)
  nxt = raw[i + 1]
  if nxt in _SIMPLE_ESCAPES:
    return (_SIMPLE_ESCAPES[nxt], i + 2)
  if allow_braces and nxt in ("{", "}"):
    return (nxt, i + 2)
  if (
    nxt == "x"
    and i + 3 < n
    and all(c in _HEX_DIGITS for c in raw[i + 2 : i + 4])
  ):
    return (chr(int(raw[i + 2 : i + 4], 16)), i + 4)
  if (
    nxt == "u"
    and i + 5 < n
    and all(c in _HEX_DIGITS for c in raw[i + 2 : i + 6])
  ):
    code = int(raw[i + 2 : i + 6], 16)
    if not (0xD800 <= code <= 0xDFFF):
      return (chr(code), i + 6)
  return ("\\" + nxt, i + 2)


def decode_sapphire_string(raw: str) -> str:
  """Decodes Sapphire string escape sequences from raw inner literal text.

  Supported escapes:
  - ``\\n``, ``\\r``, ``\\t``, ``\\\\``, ``\\"``, ``\\'``, ``\\0``
  - ``\\xNN`` (2 hex digits)
  - ``\\uXXXX`` (4 hex digits, excluding lone UTF-16 surrogates)

  Unknown escape sequences are preserved verbatim (``\\<ch>``) so backends
  never diverge on Python-only or Lua-only escape interpretations.
  """
  if "\\" not in raw:
    return raw
  out: list[str] = []
  i = 0
  n = len(raw)
  while i < n:
    ch = raw[i]
    if ch != "\\":
      out.append(ch)
      i += 1
      continue
    decoded, i = decode_sapphire_escape_at(raw, i, allow_braces=False)
    out.append(decoded)
  return "".join(out)


def encode_python_string(decoded: str) -> str:
  """Encodes a decoded string as a safe Python double-quoted string literal."""
  out: list[str] = ['"']
  for ch in decoded:
    code = ord(ch)
    if ch == "\\":
      out.append("\\\\")
    elif ch == '"':
      out.append('\\"')
    elif ch == "\n":
      out.append("\\n")
    elif ch == "\r":
      out.append("\\r")
    elif ch == "\t":
      out.append("\\t")
    elif code < 0x20 or code == 0x7F:
      out.append(f"\\x{code:02x}")
    elif 0xD800 <= code <= 0xDFFF:
      out.append(f"\\u{code:04x}")
    else:
      out.append(ch)
  out.append('"')
  return "".join(out)


def encode_lua_string(decoded: str) -> str:
  """Encodes a decoded string as a safe Lua 5.1 double-quoted string literal."""
  out: list[str] = ['"']
  for ch in decoded:
    code = ord(ch)
    if ch == "\\":
      out.append("\\\\")
    elif ch == '"':
      out.append('\\"')
    elif ch == "\n":
      out.append("\\n")
    elif ch == "\r":
      out.append("\\r")
    elif ch == "\t":
      out.append("\\t")
    elif code < 0x20 or code == 0x7F:
      # Always emit 3-digit zero-padded decimal escapes so trailing ASCII
      # digits (e.g. "\010" -> "\00010") are never absorbed into the escape.
      out.append(f"\\{code:03d}")
    elif 0xD800 <= code <= 0xDFFF:
      # Replace lone UTF-16 surrogates with UTF-8 U+FFFD bytes so emitted Lua
      # source always stays valid UTF-8.
      out.append("\\239\\191\\189")
    else:
      out.append(ch)
  out.append('"')
  return "".join(out)
