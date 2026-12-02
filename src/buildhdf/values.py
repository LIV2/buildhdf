"""Runtime values.

A value is a Python ``int`` (kept in signed 32-bit range), a ``str``, ``None``
for an unset variable (NIL), or a ``Tag`` produced by a parameter form such as
``(prompt ...)``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

NIL = None

_ATOL = re.compile(r"[ \t\n\r\f\v]*([+-]?[0-9]+)")


@dataclass
class Tag:
    """A parameter form like (prompt "a" "b"), collected by its statement."""

    name: str
    values: list = field(default_factory=list)
    nodes: list = field(default_factory=list)  # unevaluated args, for (back ...)


def wrap32(v: int) -> int:
    return ((v + 0x80000000) & 0xFFFFFFFF) - 0x80000000


def u32(v: int) -> int:
    return v & 0xFFFFFFFF


def atol(s: str) -> int:
    m = _ATOL.match(s)
    return wrap32(int(m.group(1))) if m else 0


def to_int(v) -> int:
    if v is None:
        return 0
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, int):
        return v
    if isinstance(v, str):
        return atol(v)
    if isinstance(v, Tag):
        return 0
    raise TypeError(f"cannot convert {v!r} to int")


def to_str(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, str):
        return v
    if isinstance(v, Tag):
        return ""
    raise TypeError(f"cannot convert {v!r} to str")


def truth(v) -> bool:
    """0, "" and NIL are false. Any non-empty string, "0" included, is true."""
    if v is None:
        return False
    if isinstance(v, str):
        return v != ""
    if isinstance(v, int):
        return v != 0
    return False


def _string_is_number(s: str) -> bool:
    return atol(s) != 0 or s == "0"


def compare(a, b) -> int:
    """Three-way comparison with InstallerLG's mixed-type rules."""
    a_num = a is None or isinstance(a, int)
    b_num = b is None or isinstance(b, int)
    if a_num and b_num:
        x, y = to_int(a), to_int(b)
        return (x > y) - (x < y)
    if isinstance(a, str) and isinstance(b, str):
        return (a > b) - (a < b)
    # mixed string / number
    if isinstance(a, str):
        if a == "":
            return -1
        if _string_is_number(a):
            x, y = atol(a), to_int(b)
            return (x > y) - (x < y)
        return 1
    # b is the string
    if b == "":
        return 1
    if _string_is_number(b):
        x, y = to_int(a), atol(b)
        return (x > y) - (x < y)
    return -1


def show(v) -> str:
    """Human-readable form for logs and (debug)."""
    if v is None:
        return "<NIL>"
    if isinstance(v, Tag):
        return f"({v.name} ...)"
    return to_str(v)
