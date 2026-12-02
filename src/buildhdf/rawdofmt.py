"""printf-style formatting compatible with exec.library RawDoFmt.

Supported: %[-][0][width][.prec][l]{d,u,x,X,s,c,b} and %%. ``%d`` without ``l``
is treated as ``%ld``, as InstallerLG and AROS do. Arguments are coerced to
whatever the conversion needs.
"""

from __future__ import annotations

import re

from .values import to_int, to_str, u32

_SPEC = re.compile(r"%(?P<flags>[-0]*)(?P<width>[0-9]*)(?:\.(?P<prec>[0-9]+))?(?P<long>l?)(?P<conv>[dDuUxXsScCbB%])")


class FormatArgsMissing(Exception):
    pass


def rawdofmt(fmt: str, args: list, strict: bool = False) -> str:
    out = []
    pos = 0
    argi = 0

    def next_arg():
        nonlocal argi
        if argi < len(args):
            v = args[argi]
            argi += 1
            return v
        if strict:
            raise FormatArgsMissing(fmt)
        argi += 1
        return None

    for m in _SPEC.finditer(fmt):
        out.append(fmt[pos : m.start()])
        pos = m.end()
        conv = m.group("conv")
        if conv == "%":
            out.append("%")
            continue
        flags = m.group("flags")
        width = int(m.group("width") or 0)
        prec = m.group("prec")
        c = conv.lower()
        v = next_arg()
        if c == "s":
            s = to_str(v)
            # a C string ends at NUL
            s = s.split("\0", 1)[0]
            if prec is not None:
                s = s[: int(prec)]
        elif c == "c":
            s = chr(to_int(v) & 0xFF)
        elif c == "d":
            s = str(to_int(v))
        elif c == "u":
            s = str(u32(to_int(v)))
        elif c == "x":
            s = format(u32(to_int(v)), "x" if conv == "x" else "X")
        elif c == "b":  # BSTR in RawDoFmt; treat as a plain string
            s = to_str(v)
        else:  # pragma: no cover
            s = ""
        if len(s) < width:
            if "-" in flags:
                s = s.ljust(width)
            elif "0" in flags and c in "dux":
                neg = s.startswith("-")
                digits = s[1:] if neg else s
                s = ("-" if neg else "") + digits.rjust(width - neg, "0")
            else:
                s = s.rjust(width)
        out.append(s)
    out.append(fmt[pos:])
    return "".join(out)
