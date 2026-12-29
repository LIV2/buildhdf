"""AmigaDOS command lines: parsing, redirection and built-in commands.

``run`` and ``execute`` lines are parsed here. Commands that only make sense
on a real machine, or that buildhdf can do better itself, are handled by
:data:`INTERNAL`. Anything else goes to an
external runner (vamos, stage 3). Without one it is logged and skipped.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from . import patterns
from .amigafs import AmigaFSError
from .amigafs.backend import ERROR_OBJECT_NOT_FOUND

RETURN_OK = 0
RETURN_WARN = 5
RETURN_ERROR = 10
RETURN_FAIL = 20
NOT_HERE = object()  # an internal command's answer: run the real command (vamos) instead


@dataclass
class CommandLine:
    command: str
    args: list[str] = field(default_factory=list)
    stdin: str | None = None
    stdout: str | None = None
    append: bool = False
    raw_args: str = ""

    @property
    def name(self) -> str:
        """Command name without path, lower case ("Install3.1:C/IconPos" -> "iconpos")."""
        c = self.command
        i = max(c.rfind("/"), c.rfind(":"))
        return c[i + 1 :].lower()


def tokenize(line: str) -> list[tuple[str, bool]]:
    """Split an AmigaDOS argument string. Returns (text, was_quoted) pairs.

    Inside quotes ``*"`` is a quote, ``*n`` a newline, ``*e`` ESC and ``**`` a star.
    """
    out: list[tuple[str, bool]] = []
    i, n = 0, len(line)
    while i < n:
        c = line[i]
        if c in " \t\r\n":
            i += 1
            continue
        if c == ";":
            break
        if c == '"':
            i += 1
            buf = []
            while i < n and line[i] != '"':
                if line[i] == "*" and i + 1 < n:
                    nxt = line[i + 1]
                    buf.append({'"': '"', "n": "\n", "N": "\n", "e": "\x1b", "E": "\x1b", "*": "*"}.get(nxt, "*" + nxt))
                    i += 2
                    continue
                buf.append(line[i])
                i += 1
            i += 1
            out.append(("".join(buf), True))
            continue
        start = i
        while i < n and line[i] not in " \t\r\n":
            if line[i] == '"' and i > start and line[i - 1] in "<>=":
                # >"file name" or KEY="value"
                j = line.find('"', i + 1)
                i = n if j < 0 else j + 1
                continue
            i += 1
        out.append((line[start:i], False))
    return out


def _unquote(s: str) -> str:
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return s[1:-1]
    return s


def parse_command_line(line: str) -> CommandLine | None:
    tokens = tokenize(line.strip())
    if not tokens:
        return None
    cl = CommandLine(command="")
    words: list[str] = []
    # "> NIL:" (a space after the operator, as VisualPrefs' installer writes it) is
    # a redirection too: join a lone >, >> or < with the word after it
    joined: list[tuple[str, bool]] = []
    i = 0
    while i < len(tokens):
        text, quoted = tokens[i]
        if not quoted and text in (">", ">>", "<") and i + 1 < len(tokens):
            nxt, _ = tokens[i + 1]
            joined.append((text + nxt, False))
            i += 2
            continue
        joined.append((text, quoted))
        i += 1
    for text, quoted in joined:
        if not quoted and text.startswith(">>") and len(text) > 2:
            cl.stdout, cl.append = _unquote(text[2:]), True
        elif not quoted and text.startswith(">") and len(text) > 1:
            cl.stdout, cl.append = _unquote(text[1:]), False
        elif not quoted and text.startswith("<") and len(text) > 1:
            cl.stdin = _unquote(text[1:])
        else:
            words.append(text if quoted else re.sub(r'=\"(.*)\"$', r"=\1", text))
    if not words:
        return None
    cl.command, cl.args = words[0], words[1:]
    return cl


# ------------------------------------------------------------ $VER parsing

_VER = re.compile(rb"\$VER:\s*(?:\S+\s+)??\D*?(\d+)\.(\d+)")
_IDSTR = re.compile(rb"[\w.\-]+\.(?:library|device|resource|datatype|class|gadget|image)\s+(\d+)\.(\d+)\s*\(")


def _hunks(data: bytes):
    """(hunk type, contents) of a load file's hunks, or nothing if it isn't one."""
    import struct

    if len(data) < 24 or struct.unpack_from(">I", data, 0)[0] != 0x3F3:
        return
    pos = 4
    try:
        while struct.unpack_from(">I", data, pos)[0]:  # resident library names (none)
            pos += 4 + 4 * struct.unpack_from(">I", data, pos)[0]
        pos += 4
        _, first, last = struct.unpack_from(">III", data, pos)
        pos += 12 + 4 * (last - first + 1)
        while pos + 8 <= len(data):
            kind = struct.unpack_from(">I", data, pos)[0] & 0x3FFFFFFF
            if kind in (0x3E9, 0x3EA):  # HUNK_CODE, HUNK_DATA
                n = struct.unpack_from(">I", data, pos + 4)[0] * 4
                yield kind, data[pos + 8:pos + 8 + n]
                pos += 8 + n
            elif kind == 0x3EB:  # HUNK_BSS
                pos += 8
            elif kind == 0x3EC:  # HUNK_RELOC32: count, hunk, offsets... 0
                pos += 4
                while (n := struct.unpack_from(">I", data, pos)[0]):
                    pos += 8 + 4 * n
                pos += 4
            elif kind == 0x3F7:  # HUNK_RELOC32SHORT (DROPHUNKS): word counts
                pos += 4
                while (n := struct.unpack_from(">H", data, pos)[0]):
                    pos += 4 + 2 * n
                pos += 2
                pos += pos % 4
            elif kind in (0x3F2, 0x3F1):  # HUNK_END, HUNK_DEBUG
                pos += 4 if kind == 0x3F2 else 8 + 4 * struct.unpack_from(">I", data, pos + 4)[0]
            elif kind == 0x3F0:  # HUNK_SYMBOL: name/value pairs, 0
                pos += 4
                while (n := struct.unpack_from(">I", data, pos)[0]):
                    pos += 4 + 4 * (n & 0xFFFFFF) + 4
                pos += 4
            else:
                return
    except struct.error:
        return


def romtag_version(data: bytes) -> tuple[int, int] | None:
    """Version from a RomTag (resident structure) in a library/device, as the
    Installer's (getversion file) reads it; the revision comes from its ID string.
    A RomTag is 0x4AFC followed by a pointer to itself (stored as its offset in
    the hunk before relocation)."""
    import struct

    for kind, hunk in _hunks(data):
        if kind != 0x3E9:
            continue
        pos = hunk.find(b"\x4a\xfc")
        while 0 <= pos <= len(hunk) - 26:
            if pos % 2 == 0 and struct.unpack_from(">I", hunk, pos + 2)[0] == pos:
                version = hunk[pos + 11]
                idptr = struct.unpack_from(">I", hunk, pos + 18)[0]
                revision = 0
                if idptr < len(hunk):
                    ident = hunk[idptr:hunk.find(b"\0", idptr)]
                    m = re.search(rb"\b%d\.(\d+)" % version, ident)
                    if m:
                        revision = int(m.group(1))
                return version, revision
            pos = hunk.find(b"\x4a\xfc", pos + 1)
    return None


def file_version(data: bytes) -> tuple[int, int] | None:
    """Version and revision from a RomTag, a $VER: string or a library ID string."""
    rt = romtag_version(data)
    if rt and rt[1] == 0:  # ID string in another hunk: the $VER revision, if it agrees
        m = _VER.search(data) or _IDSTR.search(data)
        if m and int(m.group(1)) == rt[0]:
            return rt[0], int(m.group(2))
    if rt:
        return rt
    m = _VER.search(data)
    if m:
        return int(m.group(1)), int(m.group(2))
    m = _IDSTR.search(data)
    if m:
        return int(m.group(1)), int(m.group(2))
    return None


# ------------------------------------------------------- internal commands


class CommandContext:
    """What an internal command can use: the interpreter's VFS, cwd and settings."""

    def __init__(self, it):
        self.it = it
        self.vfs = it.vfs
        self.cwd = it.cwd
        self.out: list[str] = []

    def print(self, text: str):
        self.out.append(text)


def _keywords(args, switches=(), keys=()):
    """Tiny ReadArgs: returns (positional, set_of_switches, dict_of_keys)."""
    pos, sw, kv = [], set(), {}
    i = 0
    while i < len(args):
        a = args[i]
        up = a.upper()
        if "=" in a and up.split("=", 1)[0] in keys:
            k, v = a.split("=", 1)
            kv[k.upper()] = v
        elif up in keys and i + 1 < len(args):
            kv[up] = args[i + 1]
            i += 1
        elif up in switches:
            sw.add(up)
        else:
            pos.append(a)
        i += 1
    return pos, sw, kv


def cmd_noop(ctx, cl):
    return RETURN_OK


def cmd_reboot(ctx, cl):
    ctx.it.emit("action", "reboot requested (ignored)")
    return RETURN_OK


def _output(ctx, cl, text: str):
    """Print, or write to the file named by a TO keyword (AmigaModel TO ENV:x)."""
    up = [a.upper() for a in cl.args]
    for i, a in enumerate(up):
        if a == "TO" and i + 1 < len(cl.args):
            ctx.it.fs_write(cl.args[i + 1], text.encode("latin-1"))
            return
        if a.startswith("TO="):
            ctx.it.fs_write(cl.args[i][3:], text.encode("latin-1"))
            return
    ctx.print(text)


def cmd_guessbootdev(ctx, cl):
    boot = str(ctx.it.settings.get("boot-dev", ""))
    _output(ctx, cl, boot + "\n" if boot else "")
    return RETURN_OK


# What C:AmigaModel (3.2) prints: A500 A600 A1000 A1200 A2000A A2000B A3000 A4000D
# A4000T CD32 CDTV. Hyperion's scripts compare with these ("A4000D" picks
# ModulesA4000D), so the plain names map to them.
_MODEL_NAMES = {"A4000": "A4000D", "A2000": "A2000B", "A3000T": "A3000"}


def cmd_amigamodel(ctx, cl):
    model = str(ctx.it.system.get("model", "A1200"))
    _output(ctx, cl, _MODEL_NAMES.get(model.upper(), model) + "\n")
    return RETURN_OK


def cmd_cpu(ctx, cl):
    """Only the query form is supported (CPU CPUTYPE): it reports system: cpu.
    Cache and MMU settings only matter on a real machine."""
    if any(a.upper() == "CPUTYPE" for a in cl.args):
        _output(ctx, cl, str(ctx.it.system.get("cpu", "68020")) + "\n")
    return RETURN_OK


_CPU_RANK = {"68000": 0, "68010": 1, "68020": 2, "68030": 3, "68040": 4, "68060": 6}


def cmd_testcpu(ctx, cl):
    """MMULib's TestCPU 680x0: 0 if the target's CPU (system: cpu) is at least that."""
    want = next((a for a in cl.args if a in _CPU_RANK), None)
    have = str(ctx.it.system.get("cpu", "68020"))
    if want is None:
        return RETURN_ERROR
    return RETURN_OK if _CPU_RANK.get(have, 0) >= _CPU_RANK[want] else RETURN_WARN


def _make_find(kind):
    """FindResident/FindPort/FindDevice NAME: 0 if the target has it, from the
    system: lists resident (a table, as for getversion), ports and devices."""

    def find(ctx, cl):
        if not cl.args:
            return RETURN_ERROR
        name = cl.args[0].lower()
        table = ctx.it.system.get(kind, {} if kind == "resident" else [])
        names = {str(n).lower() for n in (table.keys() if isinstance(table, dict) else table)}
        return RETURN_OK if name in names else RETURN_WARN

    return find


def cmd_findboard(ctx, cl):
    """Picasso96's FindBoard MANUFACTURER PRODUCT: the return code is the number of
    matching expansion boards. Answered from system: boards, a list of
    "manufacturer/product" strings (repeat an entry for several boards), e.g.
    boards = ["2011/96"] for UAE's uaegfx RTG board."""
    if len(cl.args) < 2:
        return 0
    want = f"{cl.args[0].strip()}/{cl.args[1].strip()}"
    boards = [str(b).replace(" ", "") for b in ctx.it.system.get("boards", [])]
    return sum(1 for b in boards if b == want)


def cmd_version(ctx, cl):
    """Version NAME RES [VERSION n [REVISION n]]: a module in the Kickstart ROM,
    from system: (kickstart.py), as "strap 45.1". The 3.2.2 update reads strap's
    version this way. Files and libraries on disk go to the real Version."""
    from .kickstart import resident_version

    pos, sw, kv = _keywords(cl.args, switches=("RES", "FULL", "INTERNAL", "UNIT", "FILE"),
                            keys=("NAME", "VERSION", "REVISION"))
    name = kv.get("NAME") or (pos[0] if pos else "")
    if "RES" not in sw or not name:
        return NOT_HERE
    version = resident_version(ctx.it.system, name)
    if version is None:
        ctx.print(f"Could not find version information for '{name}'\n")
        return RETURN_FAIL
    ver, _, rev = version.partition(".")
    ver, rev = int(ver), int(rev or 0)
    ctx.print(f"{name} {ver}.{rev}\n")
    try:
        want_ver, want_rev = int(kv.get("VERSION", 0)), int(kv.get("REVISION", 0))
    except ValueError:
        return RETURN_ERROR
    return RETURN_WARN if (ver, rev) < (want_ver, want_rev if "VERSION" in kv else 0) else RETURN_OK


def _dacontrol_info(ctx) -> str:
    """DAControl INFO's table, column for column as the real one prints it (the
    3.2.2 update reads the image file from column 37 to find its other ADFs)."""
    import os

    units = []
    for key, b in ctx.vfs.devices.items():
        m = re.fullmatch(r"da(\d+)", key)
        if m and getattr(b, "image", None):
            units.append((int(m[1]), ctx.vfs.device_of(b) or key.upper(), b))
    if not units:
        return "No units have been started yet.\n"
    out = "%-06s  %-7s  " % ("Device", "Type") + "%-6s  %-10s  %s\n" % ("Active", "Access", "File")
    for _, dev, b in sorted(units, key=lambda u: u[0]):
        kind = '3.5" HD' if os.path.getsize(b.image) > 901120 else '3.5" DD'
        access = "read-only" if b.read_only else "read/write"
        out += "%-06s  %-7s  " % (dev, kind) + "%-6s  %-10s  %s\n" % ("Yes", access, getattr(b, "source", b.image))
    return out


def cmd_dacontrol(ctx, cl):
    """DAControl LOAD file [DEVICE daN:|UNIT n] [WRITEPROTECTED=YES] / EJECT [DEVICE x|UNIT n]
    / INFO: mount an ADF image as a virtual floppy, unmount it, or list the units."""
    from .amigafs.adfs import AdfsBackend

    pos, sw, kv = _keywords(cl.args, switches=("EJECT", "INFO"),
                            keys=("LOAD", "DEVICE", "UNIT", "TIMEOUT", "ENABLECACHE", "CACHESIZE", "WRITEPROTECTED",
                                  "INSERT"))
    vfs = ctx.vfs
    if "INFO" in sw:
        ctx.print(_dacontrol_info(ctx))
        return RETURN_OK
    device = kv.get("DEVICE", "").rstrip(":")
    if not device and "UNIT" in kv:
        device = f"DA{kv['UNIT']}"
    if "EJECT" in sw:
        b = vfs.find_backend(device) if device else None
        if b is None:
            ctx.print(f"DAControl: {device or 'device'} not found\n")
            return RETURN_WARN
        ctx.it.emit("action", f"DAControl: ejected {b.label} from {vfs.device_of(b) or device}")
        vfs.unmount(b)
        return RETURN_OK
    image = kv.get("LOAD") or kv.get("INSERT")
    if not image:
        return RETURN_OK  # cache settings etc.
    if not device:
        device = next(f"DA{n}" for n in range(64) if f"da{n}" not in vfs.devices)
    old = vfs.find_backend(device)
    if old is not None and vfs.device_of(old) and vfs.device_of(old).lower() == device.lower():
        vfs.unmount(old)
    try:
        host = vfs.host_image(image, ctx.cwd)
        read_only = kv.get("WRITEPROTECTED", "NO").upper() in ("YES", "ON", "1")
        backend = AdfsBackend(host, read_only=read_only)
    except AmigaFSError as e:
        ctx.print(f"DAControl: {e.msg}\n")
        return RETURN_ERROR
    try:
        backend.source = vfs.expand(image, ctx.cwd)  # the file DAControl INFO shows
    except AmigaFSError:
        backend.source = image
    vfs.mount(backend, device)
    ctx.it.emit("action", f"DAControl: {image} mounted as {device}: ({backend.label})")
    return RETURN_OK


def cmd_copytooltypes(ctx, cl):
    """CopyToolTypes FROM/A,TO/A,STACK/S,DEFAULTTOOL/S,QUIET/S (AmigaOS 3.2)."""
    from .icons import Icon

    pos, sw, kv = _keywords(cl.args, switches=("STACK", "QUIET", "DEFAULTTOOL"), keys=("FROM", "TO"))
    src = kv.get("FROM") or (pos.pop(0) if pos else None)
    dst = kv.get("TO") or (pos.pop(0) if pos else None)
    if not src or not dst:
        ctx.print("CopyToolTypes: required argument missing\n")
        return RETURN_FAIL
    try:
        s = Icon.parse(ctx.vfs.read(src, ctx.cwd))
        e = ctx.vfs.stat(dst, ctx.cwd)
        d = Icon.parse(ctx.vfs.read(dst, ctx.cwd))
    except (AmigaFSError, ValueError) as err:
        ctx.print(f"CopyToolTypes: {getattr(err, 'msg', err)}\n")
        return RETURN_ERROR
    d.tooltypes = list(s.tooltypes) if s.tooltypes is not None else None
    if "STACK" in sw:
        d.stack = s.stack
    if "DEFAULTTOOL" in sw:
        d.default_tool = s.default_tool
    ctx.vfs.write(dst, d.serialize(), ctx.cwd, protect=e.protect, date=e.date, comment=e.comment)
    return RETURN_OK


def cmd_delete(ctx, cl):
    pos, sw, _ = _keywords(cl.args, switches=("ALL", "QUIET", "FORCE"))
    rc = RETURN_OK
    for target in pos:
        names = _expand_wild(ctx, target)
        if not names:
            if "QUIET" not in sw:
                ctx.print(f"{target}: object not found\n")
            rc = max(rc, RETURN_WARN)
            continue
        for path in names:
            try:
                ctx.it.fs_delete(path, recursive="ALL" in sw, force="FORCE" in sw)
            except AmigaFSError as e:
                ctx.print(f"{path}: {e.msg}\n")
                rc = RETURN_ERROR
    return rc


def _expand_wild(ctx, path) -> list[str]:
    from .builtins_core import fileonly, pathonly, tackon

    name = fileonly(path)
    if not patterns.is_wild(name):
        return [path] if ctx.vfs.exists(path, ctx.cwd) else []
    d = pathonly(path)
    try:
        entries = ctx.vfs.listdir(d, ctx.cwd) if d else ctx.vfs.listdir(ctx.cwd)
    except AmigaFSError:
        return []
    return [tackon(d, e.name) for e in entries if patterns.match(name, e.name)]


_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def protection_string(bits: int) -> str:
    """HSPARWED as List shows it ("----rwed"): RWED are allowed when their bit is clear."""
    hspa = "".join(c if bits & (1 << b) else "-" for c, b in (("h", 7), ("s", 6), ("p", 5), ("a", 4)))
    rwed = "".join("-" if bits & (1 << b) else c for c, b in (("r", 3), ("w", 2), ("e", 1), ("d", 0)))
    return hspa + rwed


def cmd_list(ctx, cl):
    """List DIR/M with PAT, SUB, ALL, FILES, DIRS, TO and LFORMAT; the switches that
    only change the columns (NOHEAD, NODATES, ...) are accepted.

    A pattern in a path's last part filters that directory ("SYS:System/#?.info"),
    and a file is listed by itself. LFORMAT: %N name, %P the path as given, %F the
    full path (with the volume name), %S the name (of two, the first is the path),
    %L size, %B blocks, %A protection, %C comment, %E extension, %M the name
    without it, %D date, %T time, %K key (0), %% a percent sign."""
    import time

    from .builtins_core import fileonly, pathonly, tackon

    pos, sw, kv = _keywords(
        cl.args,
        switches=("ALL", "FILES", "DIRS", "QUICK", "NOHEAD", "NODATES", "DATES", "NOPROT", "BLOCK", "SHORT", "KEYS"),
        keys=("PAT", "SUB", "LFORMAT", "TO"),
    )
    lformat = kv.get("LFORMAT")
    two_s = lformat is not None and lformat.lower().count("%s") >= 2
    sub = kv.get("SUB", "").lower()

    def fmt(prefix, full, e):
        if lformat is None:
            return f"{e.name:<24} {'Dir' if e.is_dir else e.size}\n"
        t = time.localtime(e.date)
        stem, dot, ext = e.name.rpartition(".")
        if not dot:
            stem, ext = e.name, ""
        subs = {
            "n": e.name, "p": prefix, "f": full, "l": str(e.size), "b": str((e.size + 511) // 512),
            "a": protection_string(e.protect), "c": e.comment, "e": ext, "m": stem, "k": "0", "%": "%",
            "d": f"{t.tm_mday:02d}-{_MONTHS[t.tm_mon - 1]}-{t.tm_year % 100:02d}",
            "t": f"{t.tm_hour:02d}:{t.tm_min:02d}:{t.tm_sec:02d}",
        }
        out, i, seen_s = [], 0, 0
        while i < len(lformat):
            c = lformat[i]
            if c == "%" and i + 1 < len(lformat):
                k = lformat[i + 1].lower()
                if k == "s":
                    out.append(prefix if two_s and seen_s == 0 else e.name)
                    seen_s += 1
                else:
                    out.append(subs.get(k, "%" + lformat[i + 1]))
                i += 2
            else:
                out.append(c)
                i += 1
        return "".join(out) + "\n"

    def prefixes(d):
        """The directory as given and in full, each ending in ':' or '/' ("" for the
        current directory when no path was given)."""
        prefix = d if not d or d.endswith((":", "/")) else d + "/"
        try:
            full = ctx.vfs.expand(d or ctx.cwd, ctx.cwd)
        except AmigaFSError:
            full = prefix
        return prefix, full if full.endswith((":", "/")) else full + "/"

    def wanted(pat, e):
        return (
            patterns.match(pat, e.name)
            and sub in e.name.lower()
            and not ("FILES" in sw and e.is_dir)
            and not ("DIRS" in sw and not e.is_dir)
        )

    def walk(d, pat):
        try:
            entries = ctx.vfs.listdir(d, ctx.cwd) if d else ctx.vfs.listdir(ctx.cwd)
        except AmigaFSError:
            return False
        prefix, full = prefixes(d)
        for e in entries:
            if wanted(pat, e):
                ctx.print(fmt(prefix, full, e))
            if e.is_dir and "ALL" in sw:
                walk(tackon(d, e.name), pat)
        return True

    rc = RETURN_OK
    for r in pos or [ctx.cwd]:
        name = fileonly(r)
        if patterns.is_wild(name):
            ok = walk(pathonly(r), name)
        else:
            e = ctx.vfs.stat(r, ctx.cwd)
            if e is not None and not e.is_dir:
                ctx.print(fmt(*prefixes(pathonly(r)), e))
                continue
            ok = walk(r, kv.get("PAT", "#?"))
        if not ok:
            ctx.print(f"{r}: object not found\n")
            rc = RETURN_WARN
    if "TO" in kv:
        ctx.it.fs_write(kv["TO"], "".join(ctx.out).encode("latin-1", "replace"))
        ctx.out.clear()
    return rc


def cmd_assign(ctx, cl):
    """Assign NAME: [TARGET ...] with ADD, REMOVE, DEFER, PATH, EXISTS. Done here
    because an Assign run under vamos ends with that process: here later commands,
    vamos ones included, see it. "" is the current directory. Listing the assigns
    is left to the real command (vamos is given buildhdf's)."""
    pos, sw, _ = _keywords(
        cl.args, switches=("LIST", "EXISTS", "DISMOUNT", "DEFER", "PATH", "ADD", "REMOVE", "VOLS", "DIRS", "DEVICES")
    )
    if not pos or not pos[0].endswith(":") or sw & {"LIST", "VOLS", "DIRS", "DEVICES"}:
        return NOT_HERE
    vfs, name, targets = ctx.vfs, pos[0][:-1], pos[1:]
    if "EXISTS" in sw:
        return RETURN_OK if vfs.exists(pos[0], ctx.cwd) else RETURN_WARN
    if "DISMOUNT" in sw:
        ctx.it.emit("action", f"assign {name}: DISMOUNT (ignored)")
        return RETURN_OK
    resolved = []
    for t in targets:
        path = t or ctx.cwd
        if not sw & {"DEFER", "PATH", "REMOVE"} and vfs.exists(path, ctx.cwd) != 2:
            ctx.print(f"Can't find {t}\n" if not vfs.exists(path, ctx.cwd) else f"{t} is not a directory\n")
            return RETURN_ERROR
        try:
            resolved.append(vfs.expand(path, ctx.cwd))
        except AmigaFSError:
            if "REMOVE" not in sw:
                ctx.print(f"Can't find {t}\n")
                return RETURN_ERROR
    key = name.lower()
    if "REMOVE" in sw or not targets:
        drop = {r.lower() for r in resolved}
        left = [t for t in vfs.assigns.get(key, []) if t.lower() not in drop] if drop else []
        vfs.assign(name, left or None)
        ctx.it.emit("action", f"assign {name}: {' '.join(left) if left else 'removed'}")
        return RETURN_OK
    vfs.assign(name, resolved, add="ADD" in sw)
    ctx.it.emit("action", f"assign {name}: {' '.join(vfs.assigns[key])}")
    return RETURN_OK


def cmd_makedir(ctx, cl):
    rc = RETURN_OK
    for p in cl.args:
        try:
            ctx.it.fs_mkdir(p)
        except AmigaFSError as e:
            ctx.print(f"{p}: {e.msg}\n")
            rc = RETURN_ERROR
    return rc


def cmd_echo(ctx, cl):
    pos, sw, _ = _keywords(cl.args, switches=("NOLINE",))
    ctx.print(" ".join(pos) + ("" if "NOLINE" in sw else "\n"))
    return RETURN_OK


def cmd_setenv(ctx, cl):
    if not cl.args:
        return RETURN_OK
    name, value = cl.args[0], " ".join(cl.args[1:])
    ctx.it.fs_write(f"ENV:{name}", value.encode("latin-1"))
    return RETURN_OK


def cmd_unsetenv(ctx, cl):
    """UnSetEnv NAME: a Shell built-in, so not in C: for vamos to run."""
    if not cl.args:
        return RETURN_OK
    try:
        ctx.it.need_vfs().delete(f"ENV:{cl.args[0]}", ctx.it.cwd)
    except AmigaFSError:
        pass  # not set: nothing to do, as on the Amiga
    return RETURN_OK


def cmd_resident(ctx, cl):
    """Resident [NAME] FILE [PURE|ADD|REPLACE|SYSTEM|REMOVE]: remembered so that
    a later bare command name finds the file (external runner)."""
    pos, sw, _ = _keywords(cl.args, switches=("PURE", "ADD", "REPLACE", "SYSTEM", "REMOVE", "FORCE"))
    from .builtins_core import fileonly

    if not pos:
        return RETURN_OK
    if len(pos) == 1:
        name, file = fileonly(pos[0]), pos[0]
    else:
        name, file = pos[0], pos[1]
    if "REMOVE" in sw:
        ctx.it.residents.pop(name.lower(), None)
    else:
        ctx.it.residents[name.lower()] = file
    return RETURN_OK


def cmd_iconpos(ctx, cl):
    """IconPos FILE/A,XPOS/N,YPOS/N,DXPOS/K/N,DYPOS/K/N,DWIDTH/K/N,DHEIGHT/K/N.
    -1 for XPOS/YPOS means "no position" (unsnapshot)."""
    from . import icons

    pos, _, kv = _keywords(cl.args, keys=("XPOS", "YPOS", "DXPOS", "DYPOS", "DWIDTH", "DHEIGHT", "TYPE"))
    if not pos:
        ctx.print("IconPos: required argument missing\n")
        return RETURN_ERROR
    target = pos[0] + ".info"
    nums = {}
    for i, key in enumerate(("XPOS", "YPOS")):
        if key in kv:
            nums[key] = kv[key]
        elif len(pos) > i + 1:
            nums[key] = pos[i + 1]
    for key in ("DXPOS", "DYPOS", "DWIDTH", "DHEIGHT"):
        if key in kv:
            nums[key] = kv[key]
    try:
        values = {k: int(v) for k, v in nums.items()}
    except ValueError:
        ctx.print("IconPos: bad number\n")
        return RETURN_ERROR
    try:
        data = ctx.vfs.read(target, ctx.cwd)
    except AmigaFSError:
        ctx.print(f"{pos[0]}: icon not found\n")
        return RETURN_WARN
    try:
        new = icons.set_positions(data, x=values.get("XPOS"), y=values.get("YPOS"),
                                  dx=values.get("DXPOS"), dy=values.get("DYPOS"),
                                  dw=values.get("DWIDTH"), dh=values.get("DHEIGHT"))
    except ValueError as e:
        ctx.print(f"{target}: {e}\n")
        return RETURN_ERROR
    e = ctx.vfs.stat(target, ctx.cwd)
    ctx.vfs.write(target, new, ctx.cwd, protect=e.protect, date=e.date, comment=e.comment)
    return RETURN_OK


def cmd_copy(ctx, cl):
    """Copy FROM/M,TO/A,ALL/S,QUIET/S,BUF=BUFFER/K/N,CLONE/S,DATES/S,NOPRO/S,COM/S,NOREQ/S
    done natively (vamos 0.10.0's dos.library breaks recursive Copy)."""
    import time

    from .builtins_core import fileonly, tackon

    pos, sw, kv = _keywords(cl.args, switches=("ALL", "QUIET", "CLONE", "DATES", "NOPRO", "COM", "NOREQ"),
                            keys=("FROM", "TO", "BUF", "BUFFER"))
    sources = ([kv["FROM"]] if "FROM" in kv else [])
    if "TO" in kv:
        sources += pos
        dest = kv["TO"]
    else:
        if len(pos) + len(sources) < 2:
            ctx.print("Copy: required argument missing\n")
            return RETURN_FAIL
        sources += pos[:-1]
        dest = pos[-1]
    clone = "CLONE" in sw
    keep_date = clone or "DATES" in sw
    keep_prot = clone or "NOPRO" not in sw
    keep_com = clone or "COM" in sw
    vfs, cwd = ctx.vfs, ctx.cwd

    def meta(e):
        return dict(protect=e.protect if keep_prot else 0, date=e.date if keep_date else time.time(),
                    comment=e.comment if keep_com else "")

    def copy_file(src, dst):
        e = vfs.stat(src, cwd)
        vfs.write(dst, vfs.read(src, cwd), cwd, **meta(e))
        if "QUIET" not in sw:
            ctx.print(f"  {fileonly(src)}..copied.\n")

    def copy_dir(src, dst, recursive):
        if vfs.exists(dst, cwd) == 0:
            vfs.mkdir(dst, cwd, **meta(vfs.stat(src, cwd)))
        for e in vfs.listdir(src, cwd):
            s, d = tackon(src, e.name), tackon(dst, e.name)
            if e.is_dir:
                if recursive:
                    copy_dir(s, d, True)
            else:
                copy_file(s, d)

    expanded = []
    for s in sources:
        names = _expand_wild(ctx, s)
        if not names:
            ctx.print(f"{s}: object not found\n")
            return RETURN_ERROR
        expanded += names
    dest_is_dir = vfs.exists(dest, cwd) == 2
    multiple = len(expanded) > 1 or any(patterns.is_wild(fileonly(s)) for s in sources)
    try:
        for s in expanded:
            e = vfs.stat(s, cwd)
            if e.is_dir:
                target = dest if not (dest_is_dir and multiple) else tackon(dest, e.name)
                copy_dir(s, target, "ALL" in sw)
            else:
                target = tackon(dest, e.name) if (dest_is_dir or multiple) else dest
                if multiple and not dest_is_dir:
                    vfs.mkdir(dest, cwd)
                    dest_is_dir = True
                    target = tackon(dest, e.name)
                copy_file(s, target)
    except AmigaFSError as e:
        ctx.print(f"Copy: {e.msg}\n")
        return RETURN_ERROR
    return RETURN_OK


def cmd_filenote(ctx, cl):
    """Filenote FILE/A,COMMENT,ALL/S,QUIET/S done natively (vamos crashes on it):
    sets the comment of a file, or of each that a pattern matches (no COMMENT
    clears it). ALL: a drawer's contents too, all the way down."""
    from .builtins_core import tackon

    pos, sw, kv = _keywords(cl.args, switches=("ALL", "QUIET"), keys=("FILE", "COMMENT"))
    target = kv.get("FILE") or (pos.pop(0) if pos else None)
    if target is None:
        ctx.print("Filenote: required argument missing\n")
        return RETURN_FAIL
    comment = kv.get("COMMENT", pos[0] if pos else "")
    if len(comment) > 79:
        ctx.print("Filenote: comment too long\n")
        return RETURN_ERROR
    names = _expand_wild(ctx, target)
    if not names:
        ctx.print(f"{target}: object not found\nNote failed\n")
        return RETURN_ERROR

    def note(path):
        ctx.vfs.set_meta(path, ctx.cwd, comment=comment)
        if "ALL" in sw and ctx.vfs.exists(path, ctx.cwd) == 2:
            for e in ctx.vfs.listdir(path, ctx.cwd):
                note(tackon(path, e.name))

    try:
        for path in names:
            note(path)
    except AmigaFSError as e:
        ctx.print(f"{target}: {e.msg}\nNote failed\n")
        return RETURN_ERROR
    return RETURN_OK


def cmd_execute(ctx, cl):
    if not cl.args:
        ctx.print("Execute: required argument missing\n")
        return RETURN_FAIL
    try:
        return execute_script(ctx.it, cl.args[0], cl.args[1:], nested=True)
    except AmigaFSError as e:
        ctx.print(f"Execute: {e.msg}\n")
        return RETURN_FAIL


INTERNAL = {
    # Shell built-ins and things that only matter on a real machine
    "execute": cmd_execute,
    "resident": cmd_resident,
    "iconpos": cmd_iconpos,
    "copy": cmd_copy,
    "filenote": cmd_filenote,
    "stack": cmd_noop,
    "failat": cmd_noop,
    "wait": cmd_noop,
    "reboot": cmd_reboot,
    "check2090": cmd_noop,  # no A2090 controller
    "guessbootdev": cmd_guessbootdev,
    "amigamodel": cmd_amigamodel,
    "cpu": cmd_cpu,
    "dacontrol": cmd_dacontrol,
    "version": cmd_version,
    "copytooltypes": cmd_copytooltypes,
    "addbuffers": cmd_noop,  # buffers of a real floppy drive
    "loadmodule": cmd_noop,  # ROM modules of the running machine
    "fixromlibs": cmd_noop,
    "setpatch": cmd_noop,
    "wbpattern": cmd_noop,  # Prefs/WBPattern USE: only affects the running Workbench
    # hardware probes (MMULib installer helpers): answered from system:
    "testcpu": cmd_testcpu,
    "findresident": _make_find("resident"),
    "findport": _make_find("ports"),
    "finddevice": _make_find("devices"),
    "findboard": cmd_findboard,  # Picasso96 installer helper
    # file commands done natively (faster, and avoids vamos 0.10.0 bugs)
    "delete": cmd_delete,
    "list": cmd_list,
    "assign": cmd_assign,  # an Assign run under vamos would end with that process
    "makedir": cmd_makedir,
    "echo": cmd_echo,
    "setenv": cmd_setenv,
    "unsetenv": cmd_unsetenv,
}


# Interactive programs that make no sense unattended. Job command: rules come first.
DEFAULT_COMMAND_RULES = [
    # whole command names only ("Sed" must not match "ed")
    {"match": r'^"?(\S*[/:])?(multiview|amigaguide|more|ed|iconedit)"?(\s|$)', "rc": 0, "why": "interactive viewer/editor"},
]


def command_rule(it, line: str, cl: CommandLine):
    """Job file rules, command:: match = regex on the command line
    (case-insensitive). Without run = true the command is not run: rc = return
    code, output = text (written to the redirection or TO file). env = {NAME =
    "value"} sets ENV: variables afterwards; with run = true the real command runs
    first (e.g. to correct one variable a detection tool reports)."""
    rules = list(it.settings.get("_command_rules", [])) + DEFAULT_COMMAND_RULES
    stripped = line.strip()
    for rule in rules:
        pat = rule.get("match")
        if not pat:
            continue
        if re.search(pat, stripped, re.IGNORECASE) or re.search(pat, cl.command, re.IGNORECASE):
            return rule
    return None


def run_command_line(it, line: str) -> int:
    """Run one command line: an internal command or the external runner."""
    line = line.strip()
    cl = parse_command_line(line)
    if cl is None:
        return RETURN_OK
    rule = command_rule(it, line, cl)
    if rule is not None and not rule.get("run", False):
        rc, text = int(rule.get("rc", 0)), str(rule.get("output", ""))
        it.emit("command-override", f"{line} -> {rc}")
        _deliver_output(it, cl, text.encode("latin-1"))
        _set_rule_env(it, rule)
        return rc
    rc = _run_command(it, line, cl)
    if rule is not None:
        _set_rule_env(it, rule)
    return rc


def _set_rule_env(it, rule):
    """command: env = { NAME = "value" }: set ENV: variables after the command."""
    for name, value in (rule.get("env") or {}).items():
        it.fs_write(f"ENV:{name}", str(value).encode("latin-1"))
        it.emit("command-override", f"ENV:{name} = {value!r}")


def _run_command(it, line: str, cl: CommandLine) -> int:
    ctx = CommandContext(it)
    data_in = None
    if cl.stdin and cl.stdin.upper() not in ("NIL:", "*"):
        try:
            data_in = it.vfs.read(cl.stdin, it.cwd)
        except AmigaFSError:
            data_in = b""
    fn = INTERNAL.get(cl.name)
    rc = fn(ctx, cl) if fn is not None else NOT_HERE
    if rc is not NOT_HERE:
        output = "".join(ctx.out).encode("latin-1", "replace")
    elif it.external_runner is not None:
        rc, output = it.external_runner(it, cl, line, data_in)
    else:
        it.emit("skipped", f"external command not run (no runner): {line}")
        rc, output = (RETURN_FAIL if it.strict else RETURN_OK), b""
    _deliver_output(it, cl, output)
    return rc


def _deliver_output(it, cl: CommandLine, output: bytes):
    if cl.stdout is None:
        if output:
            it.emit("output", output.decode("latin-1").rstrip("\n"))
        return
    target = cl.stdout
    if target.upper() == "NIL:":
        return
    if cl.append:
        try:
            output = it.vfs.read(target, it.cwd) + output
        except AmigaFSError as e:
            if e.code != ERROR_OBJECT_NOT_FOUND:
                raise
    it.fs_write(target, output)


# ------------------------------------------------------- AmigaDOS scripts


class ScriptQuit(Exception):
    def __init__(self, rc):
        self.rc = rc


def _parse_template(template: str):
    """'.KEY FILE/A,TO/K,ALL/S' -> [(name, flags)]"""
    out = []
    for item in template.split(","):
        item = item.strip()
        if not item:
            continue
        name, *flags = item.split("/")
        out.append((name.split("=")[0].strip(), {f.upper() for f in flags}))
    return out


def _bind_args(template, args: list[str]) -> dict[str, str]:
    """Assign execute arguments to .KEY template items (simplified ReadArgs)."""
    values: dict[str, str] = {}
    names = {n.upper(): (n, f) for n, f in template}
    rest = []
    i = 0
    while i < len(args):
        a = args[i]
        up = a.upper()
        key, _, val = a.partition("=")
        if "=" in a and key.upper() in names:
            values[names[key.upper()][0].lower()] = val
        elif up in names and "S" in names[up][1]:
            values[names[up][0].lower()] = names[up][0]
        elif up in names and i + 1 < len(args):
            values[names[up][0].lower()] = args[i + 1]
            i += 1
        else:
            rest.append(a)
        i += 1
    for name, flags in template:
        if name.lower() in values or "S" in flags or "K" in flags:
            continue
        if not rest:
            break
        if "M" in flags:
            values[name.lower()] = " ".join(rest)
            rest = []
        else:
            values[name.lower()] = rest.pop(0)
    return values


class ScriptRunner:
    """Executes an AmigaDOS script: .KEY/.BRA/.KET/.DOL/.DEF, <arg> substitution,
    $var expansion, FailAt, Quit, If/Else/EndIf, Skip/Lab, Set/Unset/Get; every
    other line is run as a command (internal, or the external runner)."""

    def __init__(self, it, text: str, args: list[str], name: str = "script"):
        self.it = it
        self.name = name
        self.lines = text.splitlines()
        self.failat = 10
        self.rc = 0
        self.bra, self.ket, self.dol = "<", ">", "$"
        self.defaults: dict[str, str] = {}
        self.template = []
        self.args = args
        self.values: dict[str, str] = {}

    # ---------------------------------------------------------- substitution

    def _substitute_args(self, line: str) -> str:
        if not self.template and "<" not in line:
            return line
        out, i = [], 0
        b, k = self.bra, self.ket
        while i < len(line):
            j = line.find(b, i)
            if j < 0:
                out.append(line[i:])
                break
            end = line.find(k, j + 1)
            if end < 0:
                out.append(line[i:])
                break
            inner = line[j + 1 : end]
            name, has_def, default = inner.partition(self.dol)
            key = name.strip().lower()
            if self.template and (key in {n.lower() for n, _ in self.template}):
                val = self.values.get(key)
                if val is None:
                    val = default if has_def else self.defaults.get(key, "")
                out.append(line[i:j] + val)
                i = end + 1
            else:
                out.append(line[i : end + 1])
                i = end + 1
        return "".join(out)

    def _expand_vars(self, line: str) -> str:
        if "$" not in line:
            return line

        def repl(m):
            name = m.group(1)
            if name.lower() in self.it.local_vars:
                return self.it.local_vars[name.lower()]
            try:
                return self.it.vfs.read(f"ENV:{name}", self.it.cwd).decode("latin-1").rstrip("\n")
            except AmigaFSError:
                return m.group(0)

        return re.sub(r"\$([A-Za-z_][\w.-]*)", repl, line)

    # -------------------------------------------------------------- control

    def _condition(self, args: list[str]) -> bool:
        up = [a.upper() for a in args]
        neg = False
        if up and up[0] == "NOT":
            neg, args, up = True, args[1:], up[1:]
        result = False
        if up[:1] == ["WARN"]:
            result = self.rc >= RETURN_WARN
        elif up[:1] == ["ERROR"]:
            result = self.rc >= RETURN_ERROR
        elif up[:1] == ["FAIL"]:
            result = self.rc >= RETURN_FAIL
        elif up[:1] == ["EXISTS"] and len(args) > 1:
            result = self.it.vfs.exists(args[1], self.it.cwd) != 0
        else:
            val = "VAL" in up
            words = [a for a in args if a.upper() != "VAL"]
            ups = [w.upper() for w in words]
            for op in ("EQ", "GT", "GE"):
                if op in ups and 0 < ups.index(op) < len(words) - 1:
                    i = ups.index(op)
                    a, b = words[i - 1], words[i + 1]
                    if val:
                        try:
                            a, b = int(a), int(b)
                        except ValueError:
                            pass
                    else:
                        a, b = a.upper(), b.upper()
                    result = {"EQ": a == b, "GT": a > b, "GE": a >= b}[op]
                    break
        return result != neg

    def _skip_to_else_or_endif(self, i: int, stop_at_else: bool) -> int:
        depth = 0
        while i < len(self.lines):
            cl = parse_command_line(self.lines[i].strip())
            name = cl.name if cl else ""
            if name == "if":
                depth += 1
            elif name == "endif":
                if depth == 0:
                    return i + 1
                depth -= 1
            elif name == "else" and depth == 0 and stop_at_else:
                return i + 1
            i += 1
        return i

    def _find_label(self, label: str, start: int, back: bool) -> int | None:
        rng = range(0, len(self.lines)) if back else range(start, len(self.lines))
        for i in rng:
            cl = parse_command_line(self.lines[i].strip())
            if cl and cl.name == "lab" and cl.args and cl.args[0].lower() == label.lower():
                return i + 1
        return None

    # ------------------------------------------------------------------ run

    def run(self) -> int:
        it = self.it
        i = 0
        while i < len(self.lines):
            raw = self.lines[i].strip()
            i += 1
            if not raw or raw.startswith(";"):
                continue
            if raw.startswith("."):
                self._directive(raw)
                continue
            line = self._expand_vars(self._substitute_args(raw))
            cl = parse_command_line(line)
            if cl is None:
                continue
            name = cl.name
            if name == "failat":
                self.failat = int(cl.args[0]) if cl.args and cl.args[0].isdigit() else self.failat
                continue
            if name == "quit":
                self.rc = int(cl.args[0]) if cl.args and cl.args[0].lstrip("-").isdigit() else 0
                return self.rc
            if name == "if":
                if not self._condition(cl.args):
                    i = self._skip_to_else_or_endif(i, stop_at_else=True)
                continue
            if name == "else":
                i = self._skip_to_else_or_endif(i, stop_at_else=False)
                continue
            if name in ("endif", "endskip", "lab"):
                continue
            if name == "skip":
                back = any(a.upper() == "BACK" for a in cl.args)
                labels = [a for a in cl.args if a.upper() != "BACK"]
                if labels:
                    target = self._find_label(labels[0], i, back)
                    if target is None:
                        it.emit("warning", f"{self.name}: label {labels[0]} not found")
                        self.rc = RETURN_ERROR
                        return self.rc
                    i = target
                else:
                    # Skip without label: to the next EndSkip
                    while i < len(self.lines) and (parse_command_line(self.lines[i].strip()) or CommandLine("")).name != "endskip":
                        i += 1
                    i += 1
                continue
            if name == "set" and cl.args:
                it.local_vars[cl.args[0].lower()] = " ".join(cl.args[1:])
                continue
            if name == "unset" and cl.args:
                it.local_vars.pop(cl.args[0].lower(), None)
                continue
            if name == "ask":
                it.emit("warning", f"{self.name}: Ask {' '.join(cl.args)!r} answered 'no' (unattended)")
                self.rc = RETURN_OK
                continue
            self.rc = run_command_line(it, line)
            if self.rc >= self.failat:
                it.emit("warning", f"{self.name}: '{line}' failed returncode {self.rc}")
                return self.rc
        return self.rc

    def _directive(self, raw: str):
        word, _, rest = raw.partition(" ")
        w = word.lower()
        rest = rest.strip()
        if w in (".key", ".k"):
            self.template = _parse_template(rest)
            self.values = _bind_args(self.template, self.args)
        elif w == ".bra" and rest:
            self.bra = rest[0]
        elif w == ".ket" and rest:
            self.ket = rest[0]
        elif w in (".dol", ".dollar") and rest:
            self.dol = rest[0]
        elif w in (".def", ".default"):
            name, _, val = rest.partition(" ")
            self.defaults[name.lower()] = val.strip().strip('"')
        # anything else starting with "." is a comment


def execute_script(it, path: str, args: list[str], nested: bool = False) -> int:
    """Run an AmigaDOS script. nested: by the Execute command. From a running
    script, AmigaDOS joins the new script and the rest of the running one into
    one command sequence, so its FailAt level carries in and back out (MagicWB
    sets "FailAt 21" before "Execute ram:MWB" so that one icon can fail)."""
    text = it.vfs.read(path, it.cwd).decode("latin-1")
    stack = it.dos_scripts
    parent = stack[-1] if nested and stack else None
    runner = ScriptRunner(it, text, args, path)
    if parent is not None:
        runner.failat = parent.failat
    stack.append(runner)
    try:
        return runner.run()
    finally:
        stack.pop()
        if parent is not None:
            parent.failat = runner.failat
