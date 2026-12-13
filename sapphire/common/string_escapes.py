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


def decode_sapphire_string(raw: str) -> str:
  """Decodes Sapphire string escape sequences from raw inner literal text.

  Supported escapes:
  - ``\\n``, ``\\r``, ``\\t``, ``\\\\``, ``\\"``, ``\\'``, ``\\0``
  - ``\\xNN`` (2 hex digits)
  - ``\\uXXXX`` (4 hex digits)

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
    if ch != "\\" or i + 1 >= n:
      out.append(ch)
      i += 1
      continue
    nxt = raw[i + 1]
    if nxt in _SIMPLE_ESCAPES:
      out.append(_SIMPLE_ESCAPES[nxt])
      i += 2
    elif (
      nxt == "x"
      and i + 3 < n
      and all(c in _HEX_DIGITS for c in raw[i + 2 : i + 4])
    ):
      out.append(chr(int(raw[i + 2 : i + 4], 16)))
      i += 4
    elif (
      nxt == "u"
      and i + 5 < n
      and all(c in _HEX_DIGITS for c in raw[i + 2 : i + 6])
    ):
      out.append(chr(int(raw[i + 2 : i + 6], 16)))
      i += 6
    else:
      out.append("\\")
      out.append(nxt)
      i += 2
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
    else:
      out.append(ch)
  out.append('"')
  return "".join(out)
