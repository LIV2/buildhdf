"""User-interaction built-ins, answered from the answers file.

A question counts as "shown" when the real Installer would display it (not in
novice mode). Answer rules apply to shown questions, or to all questions if
the rule sets ``always = true``. Otherwise the (default) is used.
"""
from __future__ import annotations

import re

from .answers import Question
from .errors import ERR_BADPARM, ScriptError
from .interp import builtin
from .values import to_int, to_str, wrap32


def _base(it, nodes, function, default):
    a = it.args(nodes)
    q = Question(
        function=function,
        prompt=a.text("prompt"),
        help=a.text("help"),
        choices=[to_str(v) for v in (a.tag("choices").values if a.has("choices") else [])],
        default=a.value("default", default=default),
        shown=it.user_level >= 1,
    )
    return a, q


# console control sequences in a label (P96's "\x1b[2pAltais"): not part of its text
_CONTROL = re.compile(r"(?:\x1b\[|\x9b)[0-9;]*[ -/]*[@-~]")


def _label_index(choices, value) -> int | None:
    text = _CONTROL.sub("", str(value)).strip().lower()
    for i, c in enumerate(choices):
        if _CONTROL.sub("", c).strip().lower() == text:
            return i
    return None


def _bad(function, value, why):
    raise ScriptError(ERR_BADPARM, f"{function}: invalid answer {value!r}: {why}")


def yes_no(function, value, labels=("Yes", "No")) -> int:
    """An askbool-style answer as 1 or 0: true/false, 1/0, yes/no or a label."""
    if isinstance(value, (bool, int)):
        return 1 if value else 0
    if isinstance(value, str):
        idx = _label_index(labels, value)
        if idx is not None:
            return 1 if idx == 0 else 0
        low = value.strip().lower()
        if low in ("yes", "y", "true", "1"):
            return 1
        if low in ("no", "n", "false", "0", ""):
            return 0
        _bad(function, value, f"expected yes/no or one of {list(labels)}")
    return 1 if to_int(value) else 0


@builtin("askbool")
def _askbool(it, nodes):
    a, q = _base(it, nodes, "askbool", 0)
    return yes_no("askbool", it.ask(q), q.choices or ["Yes", "No"])


@builtin("askchoice")
def _askchoice(it, nodes):
    a, q = _base(it, nodes, "askchoice", 0)
    value = it.ask(q)
    if isinstance(value, str) and not value.strip().lstrip("-").isdigit():
        idx = _label_index(q.choices, value)
        if idx is None:
            _bad("askchoice", value, f"not one of {q.choices}")
        return idx
    idx = to_int(value)
    if q.choices and not 0 <= idx < len(q.choices) and it.strict:
        _bad("askchoice", value, "index out of range")
    return idx


@builtin("askoptions")
def _askoptions(it, nodes):
    a, q = _base(it, nodes, "askoptions", -1)
    value = it.ask(q)
    if isinstance(value, (list, tuple)):
        mask = 0
        for item in value:
            if isinstance(item, int):
                bit = item
            else:
                bit = _label_index(q.choices, item)
                if bit is None:
                    _bad("askoptions", item, f"not one of {q.choices}")
            mask |= 1 << bit
        return wrap32(mask)
    return wrap32(to_int(value))


@builtin("askstring")
def _askstring(it, nodes):
    a, q = _base(it, nodes, "askstring", "")
    return to_str(it.ask(q))


@builtin("asknumber")
def _asknumber(it, nodes):
    a, q = _base(it, nodes, "asknumber", 0)
    rng = a.tag("range")
    value = to_int(it.ask(q))
    if rng is not None and len(rng.values) >= 2:
        lo, hi = to_int(rng.values[0]), to_int(rng.values[1])
        d = to_int(q.default)
        lo, hi = min(lo, d), max(hi, d)  # the range is extended to include the default
        if not lo <= value <= hi:
            _bad("asknumber", value, f"outside range {lo}..{hi}")
    return value


def _clean_path(p: str) -> str:
    if len(p) > 1 and p.endswith("/") and not p.endswith(":/"):
        return p[:-1]
    return p


@builtin("askdir")
def _askdir(it, nodes):
    a, q = _base(it, nodes, "askdir", "")
    return _clean_path(to_str(it.ask(q)))


@builtin("askfile")
def _askfile(it, nodes):
    a, q = _base(it, nodes, "askfile", "")
    return to_str(it.ask(q))
