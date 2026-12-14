"""Core built-ins that need no filesystem: control flow, variables, math,
strings, tags, error handling, messages and debugging."""

from __future__ import annotations

import functools

from . import parser as P
from . import patterns
from .errors import ERR_BADPARM, ERR_SCRIPT, ScriptAbort, ScriptError, ScriptExit
from .interp import PENDING, builtin
from .values import Tag, compare, show, to_int, to_str, truth, u32, wrap32

# --------------------------------------------------------------------- tags

TAG_NAMES = [
    "prompt", "help", "source", "dest", "newname", "choices", "all", "pattern",
    "files", "infos", "fonts", "optional", "delopts", "confirm", "safe",
    "nogauge", "noreq", "append", "include", "default", "range", "command",
    "settooltype", "setdefaulttool", "setstack", "setposition", "noposition",
    "swapcolors", "disk", "assigns", "newpath", "quiet", "resident", "override",
    "compression", "getdefaulttool", "getstack", "getposition", "gettooltype",
]


def _make_tag(name):
    def tag(it, nodes):
        return Tag(name, [it.ev(n) for n in nodes])

    return tag


for _name in TAG_NAMES:
    builtin(_name)(_make_tag(_name))


def _make_varname_tag(name, first_is_value=False):
    """(getstack v), (gettooltype "NAME" v): variable names may be bare symbols."""

    def tag(it, nodes):
        vals = []
        for i, n in enumerate(nodes):
            if isinstance(n, P.Sym) and not (first_is_value and i == 0):
                vals.append(n.name)
            else:
                vals.append(it.ev(n))
        return Tag(name, vals)

    return tag


for _name in ("getdefaulttool", "getstack", "getposition"):
    builtin(_name)(_make_varname_tag(_name))
builtin("gettooltype")(_make_varname_tag("gettooltype", first_is_value=True))


@builtin("back")
def _back(it, nodes):
    # statements run only if the user presses "Back": keep them unevaluated
    return Tag("back", [], list(nodes))


# FS / system statements implemented in a later stage
PENDING.update({
    "copyfiles", "copylib", "makedir", "delete", "rename", "protect", "textfile",
    "tooltype", "startup", "makeassign", "run", "execute", "rexx", "exists",
    "getsize", "getdiskspace", "getdevice", "getassign", "getenv", "earlier",
    "getsum", "foreach", "expandpath", "iconinfo", "askdisk",
})

# ---------------------------------------------------------------- control


@builtin("if")
def _if(it, nodes):
    if not nodes:
        return 0
    cond = truth(it.ev(nodes[0]))
    if cond:
        return it.ev(nodes[1]) if len(nodes) > 1 else 0
    if len(nodes) > 2:
        return it.ev(nodes[2])
    if len(nodes) > 1 and isinstance(nodes[1], P.Str):
        return ""
    return 0


@builtin("while")
def _while(it, nodes):
    if not nodes:
        return 0
    result = 0
    while truth(it.ev(nodes[0])):
        result = it.run_block(nodes[1:])
    return result


@builtin("until")
def _until(it, nodes):
    # Tested before each pass, like while: a condition that already holds runs
    # the body not at all. The Installer guide calls it "test end of loop", but
    # Installer 43.3 and InstallerLG (its test.until) test first, and scripts rely
    # on it: AmiNetXDuo's (until (> (bitand CARD_MASK (shiftleft 1 PRIMARY_INDEX)) 0)
    # (set PRIMARY_INDEX (+ PRIMARY_INDEX 1))) would never end for bit 0.
    if not nodes:
        return 0
    result = 0
    while not truth(it.ev(nodes[0])):
        result = it.run_block(nodes[1:])
    return result


@builtin("select")
def _select(it, nodes):
    if not nodes:
        return 0
    n = to_int(it.ev(nodes[0]))
    items = nodes[1:]
    if 0 <= n < len(items):
        return it.ev(items[n])
    if it.strict:
        raise ScriptError(ERR_BADPARM, f"select: no item {n}")
    return 0


@builtin("procedure")
def _procedure(it, nodes):
    # Procedures are defined at parse time, so they can be called before their
    # definition. Executing the definition redefines it: scripts such as
    # Picasso96's define the same procedure in every language branch and
    # expect the branch that runs to win.
    from .interp import Procedure

    if nodes and isinstance(nodes[0], P.Sym):
        proc = Procedure.from_node(P.List([P.Sym("procedure")] + list(nodes)))
        it.procs[proc.name] = proc
    return 0


@builtin("onerror")
def _onerror(it, nodes):
    it.onerror = list(nodes)
    return 0


@builtin("trap")
def _trap(it, nodes):
    if not nodes:
        return 0
    flags = to_int(it.ev(nodes[0]))
    try:
        it.run_block(nodes[1:])
    except ScriptError as e:
        if flags == e.code:
            it.vars["@error-msg"] = e.msg
            return e.code
        raise
    return 0


@builtin("abort")
def _abort(it, nodes):
    a = it.args(nodes)
    raise ScriptAbort("\n".join(to_str(v) for v in a.pos) or "aborted")


@builtin("exit")
def _exit(it, nodes):
    a = it.args(nodes)
    raise ScriptExit("\n".join(to_str(v) for v in a.pos), quiet=a.has("quiet"))


@builtin("trace")
def _trace(it, nodes):
    return 1


@builtin("retrace")
def _retrace(it, nodes):
    # only reachable through (back ...), which never fires when unattended
    it.emit("warning", "(retrace) ignored")
    return 0


# -------------------------------------------------------------- variables


def _set_pairs(it, nodes, name_of):
    result = 0
    for i in range(0, len(nodes), 2):
        name = name_of(nodes[i])
        value = it.ev(nodes[i + 1]) if i + 1 < len(nodes) else None
        it.vars[name] = value
        result = value
    return result


def _static_name(node):
    if isinstance(node, P.Sym):
        return node.key
    if isinstance(node, P.Str):
        return node.value.lower()
    raise ScriptError(ERR_SCRIPT, "set: variable name expected")


@builtin("set")
def _set(it, nodes):
    return _set_pairs(it, nodes, _static_name)


@builtin("symbolset")
def _symbolset(it, nodes):
    return _set_pairs(it, nodes, lambda n: to_str(it.ev(n)).lower())


@builtin("symbolval")
def _symbolval(it, nodes):
    if not nodes:
        return None
    return it.vars.get(to_str(it.ev(nodes[0])).lower())


# ------------------------------------------------------------------- math


def _ints(it, nodes):
    return [to_int(v) for v in it.args(nodes).pos]


def _two(it, nodes, name):
    vals = _ints(it, nodes)
    if len(vals) < 2:
        if it.strict:
            raise ScriptError(ERR_BADPARM, f"{name}: two arguments expected")
        vals += [0] * (2 - len(vals))
    return vals[0], vals[1]


@builtin("+")
def _plus(it, nodes):
    return wrap32(sum(_ints(it, nodes)))


@builtin("-")
def _minus(it, nodes):
    vals = _ints(it, nodes)
    if len(vals) == 1:
        return wrap32(-vals[0])
    a, b = (vals + [0, 0])[:2]
    return wrap32(a - b)


@builtin("*")
def _times(it, nodes):
    r = 1
    for v in _ints(it, nodes):
        r = wrap32(r * v)
    return r


@builtin("/")
def _div(it, nodes):
    a, b = _two(it, nodes, "/")
    if b == 0:
        raise ScriptError(ERR_BADPARM, "division by zero")
    q = abs(a) // abs(b)
    return wrap32(q if (a < 0) == (b < 0) else -q)


def _cmp_builtin(name, test):
    def fn(it, nodes):
        vals = it.args(nodes).pos
        if len(vals) < 2:
            return 1  # (= x) is accepted by the CBM Installer
        return 1 if test(compare(vals[0], vals[1])) else 0

    builtin(name)(fn)


_cmp_builtin("=", lambda c: c == 0)
_cmp_builtin("<>", lambda c: c != 0)
_cmp_builtin("<", lambda c: c < 0)
_cmp_builtin("<=", lambda c: c <= 0)
_cmp_builtin(">", lambda c: c > 0)
_cmp_builtin(">=", lambda c: c >= 0)


@builtin("and")
def _and(it, nodes):
    vals = [truth(v) for v in it.args(nodes).pos]
    return 1 if vals and all(vals) else 0


@builtin("or")
def _or(it, nodes):
    return 1 if any(truth(v) for v in it.args(nodes).pos) else 0


@builtin("xor")
def _xor(it, nodes):
    vals = [truth(v) for v in it.args(nodes).pos]
    return 1 if sum(vals) % 2 == 1 else 0


@builtin("not")
def _not(it, nodes):
    vals = it.args(nodes).pos
    return 0 if vals and truth(vals[0]) else 1


def _bits(it, nodes, name, op):
    """bitand/bitor/bitxor over all their arguments: the manual shows two, but
    scripts give more (AHI's installer builds its defaults with (bitor a b c d))."""
    vals = _ints(it, nodes)
    if len(vals) < 2:
        if it.strict:
            raise ScriptError(ERR_BADPARM, f"{name}: two arguments expected")
        vals += [0] * (2 - len(vals))
    return wrap32(functools.reduce(op, vals))


@builtin("bitand")
def _bitand(it, nodes):
    return _bits(it, nodes, "bitand", lambda a, b: a & b)


@builtin("bitor")
def _bitor(it, nodes):
    return _bits(it, nodes, "bitor", lambda a, b: a | b)


@builtin("bitxor")
def _bitxor(it, nodes):
    return _bits(it, nodes, "bitxor", lambda a, b: a ^ b)


@builtin("bitnot")
def _bitnot(it, nodes):
    vals = _ints(it, nodes)
    return wrap32(~(vals[0] if vals else 0))


@builtin("shiftleft")
def _shl(it, nodes):
    a, b = _two(it, nodes, "shiftleft")
    return wrap32(u32(a) << b) if 0 <= b < 32 else 0


@builtin("shiftrght", "shiftright")
def _shr(it, nodes):
    a, b = _two(it, nodes, "shiftright")
    return wrap32(u32(a) >> b) if 0 <= b < 32 else 0


@builtin("in")
def _in(it, nodes):
    vals = _ints(it, nodes)
    if not vals:
        return 0
    mask = 0
    for bit in vals[1:]:
        if 0 <= bit < 32:
            mask |= 1 << bit
    return wrap32(u32(vals[0]) & mask)


# ---------------------------------------------------------------- strings


@builtin("cat")
def _cat(it, nodes):
    return "".join(to_str(v) for v in it.args(nodes).pos)


@builtin("substr")
def _substr(it, nodes):
    a = it.args(nodes)
    it.need(a, 2, "substr")
    s = to_str(a.pos[0])
    start = max(0, to_int(a.pos[1]))
    if len(a.pos) > 2:
        count = max(0, to_int(a.pos[2]))
        return s[start : start + count]
    return s[start:]


@builtin("strlen")
def _strlen(it, nodes):
    a = it.args(nodes)
    if not a.pos or isinstance(a.pos[0], int):
        return 0
    return len(to_str(a.pos[0]))


def tackon(path: str, name: str) -> str:
    """dos.library AddPart() semantics."""
    if not path:
        return name
    if not name:
        return path
    if ":" in name:
        return name
    if path[-1] in ":/":
        return path + name
    return path + "/" + name


def fileonly(path: str) -> str:
    i = max(path.rfind("/"), path.rfind(":"))
    return path[i + 1 :]


def pathonly(path: str) -> str:
    i = max(path.rfind("/"), path.rfind(":"))
    if i < 0:
        return ""
    if path[i] == ":":
        return path[: i + 1]
    head = path[:i]
    return head if head else "/"


@builtin("tackon")
def _tackon(it, nodes):
    a = it.args(nodes)
    it.need(a, 2, "tackon")
    return tackon(to_str(a.pos[0]), to_str(a.pos[1]))


@builtin("fileonly")
def _fileonly(it, nodes):
    a = it.args(nodes)
    it.need(a, 1, "fileonly")
    return fileonly(to_str(a.pos[0]))


@builtin("pathonly")
def _pathonly(it, nodes):
    a = it.args(nodes)
    it.need(a, 1, "pathonly")
    return pathonly(to_str(a.pos[0]))


@builtin("patmatch")
def _patmatch(it, nodes):
    a = it.args(nodes)
    it.need(a, 2, "patmatch")
    try:
        return 1 if patterns.match(to_str(a.pos[0]), to_str(a.pos[1])) else 0
    except patterns.PatternError as e:
        raise ScriptError(ERR_BADPARM, f"bad pattern: {e}")


# ------------------------------------------------- messages and debugging


@builtin("message")
def _message(it, nodes):
    a = it.args(nodes)
    text = "".join(to_str(v) for v in a.pos)
    shown = it.user_level >= 1 or a.has("all")
    it.emit("message" if shown else "message-hidden", text)
    return 1


@builtin("welcome")
def _welcome(it, nodes):
    a = it.args(nodes)
    it.emit("welcome", "".join(to_str(v) for v in a.pos))
    return 1


@builtin("working")
def _working(it, nodes):
    a = it.args(nodes)
    it.emit("working", "".join(to_str(v) for v in a.pos))
    return 1


@builtin("complete")
def _complete(it, nodes):
    a = it.args(nodes)
    n = to_int(a.pos[0]) if a.pos else 0
    it.emit("complete", f"{n}%")
    return n


@builtin("transcript")
def _transcript(it, nodes):
    text = "".join(to_str(v) for v in it.args(nodes).pos)
    it.emit("transcript", text)
    return text


@builtin("debug")
def _debug(it, nodes):
    text = " ".join(show(v) for v in it.args(nodes).pos)
    it.emit("debug", text)
    return text


@builtin("user")
def _user(it, nodes):
    a = it.args(nodes)
    v = a.pos[0] if a.pos else 0
    if isinstance(v, str) and not v.strip().lstrip("-").isdigit():
        level = {"novice": 0, "average": 1, "expert": 2}.get(v.lower(), 0)
    else:
        level = to_int(v)
    it.vars["@user-level"] = level
    return level


# ----------------------------------------------- system profile queries


def _version_number(text: str) -> int:
    major, _, minor = str(text).partition(".")
    return wrap32((int(major or 0) << 16) | int(minor or 0))


@builtin("database")
def _database(it, nodes):
    a = it.args(nodes)
    feature = to_str(a.pos[0]).lower() if a.pos else ""
    defaults = {
        "vblank": "50",
        "cpu": "68020",
        "fpu": "NOFPU",
        "chiprev": "AGA",
        "graphics-mem": "1048576",
        "total-mem": "9437184",
        "os": "AmigaOS",
    }
    value = it.system.get(feature, defaults.get(feature, "unknown"))
    return to_str(value)


def getversion_system(it) -> int:
    return _version_number(it.system.get("kickstart", "40.68"))


# (getversion) with a file argument is in the filesystem stage; without
# arguments it reports the configured Kickstart version.
@builtin("getversion")
def _getversion(it, nodes):
    a = it.args(nodes)
    if not a.pos:
        return getversion_system(it)
    if a.has("resident"):
        name = to_str(a.pos[0]).lower()
        resident = {k.lower(): v for k, v in it.system.get("resident", {}).items()}
        if name in resident:
            return _version_number(resident[name])
        return getversion_system(it)
    raise ScriptError(ERR_SCRIPT, "'getversion' of a file is not implemented yet")


# ------------------------------------------- V44 GUI / Workbench extras
# None of these mean anything when installing into a disk image unattended:
# accept them, log them, report success.


@builtin("reboot")
def _reboot(it, nodes):
    it.emit("action", "(reboot) requested: ignored (unattended install into an image)")
    return 0


@builtin("effect")
def _effect(it, nodes):
    a = it.args(nodes)
    if len(a.pos) > 1 and to_str(a.pos[1]).lower() not in ("horizontal", "radial"):
        raise ScriptError(ERR_BADPARM, f"effect: unknown type {to_str(a.pos[1])!r}")
    return 1


@builtin("showmedia")
def _showmedia(it, nodes):
    it.emit("info", "(showmedia) ignored")
    return 0


@builtin("setmedia", "closemedia", "showwbobject", "closewbobject")
def _media_noop(it, nodes):
    it.args(nodes)
    return 0


@builtin("openwbobject")
def _openwbobject(it, nodes):
    a = it.args(nodes)
    return 1 if it.pretend and not a.has("safe") else 0


@builtin("querydisplay")
def _querydisplay(it, nodes):
    a = it.args(nodes)
    obj = to_str(a.pos[0]).lower() if a.pos else ""
    opt = to_str(a.pos[1]).lower() if len(a.pos) > 1 else ""
    screen = {"width": 640, "height": 256, "depth": 4, "colors": 16}
    window = {"width": 640, "height": 240, "upper": 0, "lower": 0, "left": 0, "right": 0}
    return {"screen": screen, "window": window}.get(obj, {}).get(opt, 0)
