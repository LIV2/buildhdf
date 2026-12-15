"""Lexer and parser for Installer scripts.

Scripts are Latin-1 text. The parse result is a list of top-level nodes:

* ``Int(value)``, ``Str(value)`` and ``Sym(name)`` atoms
* ``List(items)`` for every parenthesised form
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .errors import ParseError

# Whitespace is explicit: str.isspace() would also accept 0xA0, the hard space,
# which scripts use inside strings and which is not a separator.
WHITESPACE = " \t\r\n\f\v"
SYMBOL_END = WHITESPACE + "();\"'"

_DEC = re.compile(r"[+-]?[0-9]+\Z")
_HEX = re.compile(r"\$[0-9a-fA-F]+\Z")
_BIN = re.compile(r"%[01]+\Z")

# Installer.guide 1.19: \h \v \b \f and \xXX (hex), \ooo (octal) came with V42.6
_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "h": "\t", "v": "\v", "b": "\b", "f": "\f", "0": "\0",
            '"': '"', "'": "'", "\\": "\\"}
_HEX_DIGITS = set("0123456789abcdefABCDEF")
_OCT_DIGITS = set("01234567")


@dataclass(frozen=True)
class Int:
    value: int
    line: int = 0


@dataclass(frozen=True)
class Str:
    value: str
    line: int = 0


@dataclass(frozen=True)
class Sym:
    name: str
    line: int = 0

    @property
    def key(self) -> str:
        """Case-insensitive lookup key."""
        return self.name.lower()


@dataclass
class List:
    items: list = field(default_factory=list)
    line: int = 0


Node = Int | Str | Sym | List


def _atom(text: str, line: int) -> Node:
    if _DEC.match(text):
        return Int(int(text), line)
    if _HEX.match(text):
        return Int(int(text[1:], 16), line)
    if _BIN.match(text):
        return Int(int(text[1:], 2), line)
    return Sym(text, line)


def parse(text: str) -> list[Node]:
    """Parse script text into a list of top-level nodes."""
    pos = 0
    line = 1
    n = len(text)
    stack: list[List] = [List(line=1)]

    while pos < n:
        c = text[pos]
        if c == "\n":
            line += 1
            pos += 1
        elif c in WHITESPACE:
            pos += 1
        elif c == ";":
            end = text.find("\n", pos)
            pos = n if end < 0 else end
        elif c == "(":
            stack.append(List(line=line))
            pos += 1
        elif c == ")":
            if len(stack) == 1:
                raise ParseError("unbalanced ')'", line)
            done = stack.pop()
            stack[-1].items.append(done)
            pos += 1
        elif c in "\"'":
            start_line = line
            quote = c
            pos += 1
            buf = []
            while True:
                if pos >= n:
                    raise ParseError("unterminated string", start_line)
                ch = text[pos]
                if ch == quote:
                    pos += 1
                    break
                if ch == "\\" and pos + 1 < n:
                    nxt = text[pos + 1]
                    code = text[pos + 1:pos + 4]
                    if len(code) == 3 and code[0] == "x" and set(code[1:]) <= _HEX_DIGITS:
                        buf.append(chr(int(code[1:], 16)))  # "\x1b[2p": the choice in proportional type
                        pos += 4
                        continue
                    if len(code) == 3 and set(code) <= _OCT_DIGITS:
                        buf.append(chr(int(code, 8) & 0xFF))
                        pos += 4
                        continue
                    if nxt in _ESCAPES:
                        buf.append(_ESCAPES[nxt])
                    else:
                        # unknown escape: keep both characters (AROS behaviour)
                        buf.append(ch + nxt)
                    if nxt == "\n":
                        line += 1
                    pos += 2
                    continue
                if ch == "\n":
                    line += 1
                buf.append(ch)
                pos += 1
            stack[-1].items.append(Str("".join(buf), start_line))
        else:
            start = pos
            while pos < n and text[pos] not in SYMBOL_END:
                pos += 1
            stack[-1].items.append(_atom(text[start:pos], line))

    if len(stack) != 1:
        raise ParseError("missing ')' for form opened here", stack[-1].line)
    return stack[0].items


def parse_bytes(data: bytes) -> list[Node]:
    return parse(data.decode("latin-1"))


def find_procedures(nodes) -> dict[str, List]:
    """Collect every (procedure NAME ...) form, at any depth.

    Procedures are defined at parse time, so they can be called before the place
    where they appear in the script.
    """
    found: dict[str, List] = {}

    def walk(node):
        if isinstance(node, List):
            items = node.items
            if (
                len(items) >= 2
                and isinstance(items[0], Sym)
                and items[0].key == "procedure"
                and isinstance(items[1], Sym)
            ):
                found[items[1].key] = node
            for item in items:
                walk(item)

    for node in nodes:
        walk(node)
    return found


def contains_call(nodes, name: str) -> bool:
    """True if a form headed by ``name`` appears anywhere (used for (welcome))."""
    name = name.lower()

    def walk(node):
        if isinstance(node, List):
            if node.items and isinstance(node.items[0], Sym) and node.items[0].key == name:
                return True
            return any(walk(i) for i in node.items)
        return False

    return any(walk(n) for n in nodes)
