"""Filesystem and system statements, on the VFS.

Pretend mode: actions without (safe) are logged as "pretend" and report
success. Confirmations are approved automatically and logged, because runs
are unattended. Failures follow the (optional)/(delopts) policy: "fail"
aborts with a DOS error (code 4), "nofail" logs and continues, and
"oknodelete" continues only for delete-protection errors.
"""

from __future__ import annotations

import re

from . import amigados, patterns
from .amigafs import AmigaFSError
from .amigafs.backend import (
    ERROR_DELETE_PROTECTED,
    ERROR_OBJECT_NOT_FOUND,
    FIBF_DELETE,
    FIBF_WRITE,
)
from .answers import Question
from .builtins_ask import yes_no
from .builtins_core import fileonly, tackon
from .errors import ERR_BADPARM, ERR_SCRIPT, ScriptAbort, ScriptError
from .interp import PENDING, builtin
from .values import to_int, to_str, wrap32

PENDING.difference_update({
    "copyfiles", "copylib", "makedir", "delete", "rename", "protect", "textfile",
    "startup", "makeassign", "run", "execute", "exists", "getsize", "getdiskspace",
    "getdevice", "getassign", "getenv", "earlier", "getsum", "foreach",
    "expandpath", "askdisk", "rexx",
})


# ---------------------------------------------------------------- helpers


def _acting(it, a, what: str) -> bool:
    """False (and log) when pretending without (safe)."""
    if it.pretend and not a.has("safe"):
        it.emit("pretend", what)
        return False
    lvl = it.confirm_level(a)
    if lvl is not None and it.user_level >= lvl:
        it.emit("confirm", f"{what} (confirmed automatically)")
    return True


def _fail(it, policy: set, e: AmigaFSError, what: str) -> int:
    if "nofail" in policy or ("oknodelete" in policy and e.code == ERROR_DELETE_PROTECTED):
        it.vars["@ioerr"] = e.code
        it.emit("warning", f"{what}: {e.msg} (continuing)")
        return 0
    raise it.dos_error(e)


def _p(it, v) -> str:
    return to_str(v)


def _protected_check(it, policy: set):
    """on_file callback for copies: handle delete-protected destinations."""

    def check(src, dst, entry):
        de = dst.backend.stat(dst.parts)
        if de is None or not de.protect & (FIBF_DELETE | FIBF_WRITE):
            return True
        if "force" in policy:
            dst.backend.set_meta(dst.parts, protect=de.protect & ~(FIBF_DELETE | FIBF_WRITE))
            return True
        raise AmigaFSError(ERROR_DELETE_PROTECTED, f"{dst.text} is delete-protected")

    return check


# ------------------------------------------------------------- queries


@builtin("exists")
def _exists(it, nodes):
    a = it.args(nodes)
    it.need(a, 1, "exists")
    return it.need_vfs().exists(_p(it, a.pos[0]), it.cwd)


@builtin("getsize")
def _getsize(it, nodes):
    a = it.args(nodes)
    it.need(a, 1, "getsize")
    e = it.need_vfs().stat(_p(it, a.pos[0]), it.cwd)
    return 0 if e is None or e.is_dir else wrap32(e.size)


@builtin("getdiskspace")
def _getdiskspace(it, nodes):
    a = it.args(nodes)
    it.need(a, 1, "getdiskspace")
    try:
        return min(it.need_vfs().free_bytes(_p(it, a.pos[0]), it.cwd), 0x7FFFFFFF)
    except AmigaFSError:
        return -1


@builtin("getdevice")
def _getdevice(it, nodes):
    a = it.args(nodes)
    it.need(a, 1, "getdevice")
    vfs = it.need_vfs()
    try:
        loc = vfs.resolve(_p(it, a.pos[0]), it.cwd)
    except AmigaFSError:
        return ""
    if loc.backend.stat(loc.parts) is None:
        return ""
    # The device name, as InstallerLG does (scripts pass it to e.g. DAControl
    # EJECT DEVICE); volumes without a device report their volume name.
    return vfs.device_of(loc.backend) or loc.backend.label


@builtin("getassign")
def _getassign(it, nodes):
    a = it.args(nodes)
    it.need(a, 1, "getassign")
    vfs = it.need_vfs()
    name = _p(it, a.pos[0]).rstrip(":").lower()
    opts = _p(it, a.pos[1]).lower() if len(a.pos) > 1 else "a"
    if "a" in opts and name in vfs.assigns:
        return vfs.assigns[name][0]
    if "v" in opts and name in vfs.volumes:
        return vfs.volumes[name].label + ":"
    if "d" in opts and name in vfs.devices:
        return vfs.devices[name].label + ":"
    return ""


@builtin("getenv")
def _getenv(it, nodes):
    a = it.args(nodes)
    it.need(a, 1, "getenv")
    try:
        return it.need_vfs().read(f"ENV:{_p(it, a.pos[0])}", it.cwd).decode("latin-1")
    except AmigaFSError:
        return ""


@builtin("earlier")
def _earlier(it, nodes):
    a = it.args(nodes)
    it.need(a, 2, "earlier")
    vfs = it.need_vfs()
    e1, e2 = vfs.stat(_p(it, a.pos[0]), it.cwd), vfs.stat(_p(it, a.pos[1]), it.cwd)
    if e1 is None or e2 is None:
        return 0
    return 1 if e1.date < e2.date else 0


@builtin("expandpath")
def _expandpath(it, nodes):
    a = it.args(nodes)
    it.need(a, 1, "expandpath")
    path = _p(it, a.pos[0])
    vfs = it.need_vfs()
    try:
        loc = vfs.resolve(path, it.cwd)
        if loc.backend.stat(loc.parts) is None:
            return ""
        return vfs.expand(path, it.cwd)
    except AmigaFSError:
        return ""


@builtin("getversion")
def _getversion(it, nodes):
    from .builtins_core import _getversion as core_getversion

    a = it.args(nodes)
    if not a.pos or a.has("resident"):
        return core_getversion(it, nodes)
    try:
        data = it.need_vfs().read(_p(it, a.pos[0]), it.cwd)
    except AmigaFSError:
        return 0
    v = amigados.file_version(data)
    return wrap32((v[0] << 16) | v[1]) if v else 0


def file_sum(data: bytes) -> int:
    """Installer's (getsum): the file's big-endian longwords added up, modulo 2^32,
    the last one padded with zeroes, as a signed number. ShowConfigEnh's installer
    expects 1381896957 for the 3.1 Extras disk's Tools/ShowConfig 40.2, and
    InstallerLG computes it the same way."""
    total = 0
    for i in range(0, len(data), 4):
        total += int.from_bytes(data[i:i + 4].ljust(4, b"\0"), "big")
    return wrap32(total)


@builtin("getsum")
def _getsum(it, nodes):
    a = it.args(nodes)
    it.need(a, 1, "getsum")
    try:
        return file_sum(it.need_vfs().read(_p(it, a.pos[0]), it.cwd))
    except AmigaFSError as e:  # a wrong sum would only send the script the wrong way
        raise it.dos_error(e)


@builtin("foreach")
def _foreach(it, nodes):
    if len(nodes) < 2:
        return 0
    d = to_str(it.ev(nodes[0]))
    pat = to_str(it.ev(nodes[1]))
    try:
        entries = it.need_vfs().listdir(d, it.cwd)
    except AmigaFSError as e:
        if it.strict:
            raise it.dos_error(e)
        return 0
    count = 0
    for e in entries:  # a snapshot: the body may delete or rename entries
        if patterns.match(pat, e.name):
            it.vars["@each-name"] = e.name
            it.vars["@each-type"] = e.entry_type
            it.run_block(nodes[2:])
            count += 1
    return count


# ------------------------------------------------------------- actions


@builtin("makedir")
def _makedir(it, nodes):
    a = it.args(nodes)
    it.need(a, 1, "makedir")
    path = _p(it, a.pos[0])
    if not _acting(it, a, f"makedir {path}"):
        return 1
    try:
        if it.fs_mkdir(path):
            it.emit("action", f"makedir {path}")
        if a.has("infos"):
            from . import icons

            icons.ensure_drawer_icon(it, path)
    except AmigaFSError as e:
        raise it.dos_error(e)
    return 1


def _select_entries(it, a, entries):
    if a.has("choices"):
        wanted = {to_str(v).lower() for v in a.tag("choices").values}
        sel = [e for e in entries if e.name.lower() in wanted]
    elif a.has("pattern"):
        pat = to_str(a.value("pattern"))
        sel = [e for e in entries if patterns.match(pat, e.name)]
    else:
        if not a.has("all"):
            it.emit("warning", "copyfiles from a directory without (all), (pattern) or (choices): copying all")
        sel = list(entries)
    if a.has("files"):
        sel = [e for e in sel if not e.is_dir]
    if a.has("infos"):
        names = {e.name.lower() for e in sel}
        for e in entries:
            if e.name.lower().endswith(".info") and e.name[:-5].lower() in names and e.name.lower() not in names:
                sel.append(e)
    return sel


@builtin("copyfiles")
def _copyfiles(it, nodes):
    a = it.args(nodes)
    src, dest = _p(it, a.value("source")), _p(it, a.value("dest"))
    if not a.has("source") or not a.has("dest"):
        raise ScriptError(ERR_BADPARM, "copyfiles needs (source) and (dest)")
    # (source "") is the current directory (xSysInfo's installer uses it)
    if src == "":
        src = it.cwd
    if dest == "":
        dest = it.cwd
    policy = it.policy(a)
    if not _acting(it, a, f"copyfiles {src} -> {dest}"):
        return 1
    vfs = it.need_vfs()
    se = vfs.stat(src, it.cwd)
    if se is None:
        return _fail(it, policy, AmigaFSError(ERROR_OBJECT_NOT_FOUND, f"{src} not found"), "copyfiles")
    try:
        if vfs.mkdir(dest, it.cwd, parents=True):
            it.emit("action", f"makedir {dest}")
            if a.has("infos"):
                from . import icons

                icons.ensure_drawer_icon(it, dest)
        dloc = vfs.resolve(dest, it.cwd)
        sloc = vfs.resolve(src, it.cwd)
    except AmigaFSError as e:
        return _fail(it, policy, e, "copyfiles")
    check = _protected_check(it, policy)

    if not se.is_dir:
        name = _p(it, a.value("newname")) or se.name
        jobs = [(sloc, dloc.child(name))]
        if a.has("infos"):
            info = vfs.stat(src + ".info", it.cwd)
            if info is not None:
                # keep the icon's own spelling ("SnoopDos.info" for "snoopdos") unless renamed
                icon_name = name + ".info" if a.value("newname") else info.name
                jobs.append((vfs.resolve(src + ".info", it.cwd), dloc.child(icon_name)))
    else:
        entries = _select_entries(it, a, sloc.backend.listdir(sloc.parts))
        jobs = [(sloc.child(e.name), dloc.child(e.name)) for e in entries]

    transform = None
    if a.has("compression"):
        # V44+: unpack compress(1) .Z data while copying (AmigaOS 3.2 Locale disks)
        from .unixcompress import decompress, is_compressed

        transform = lambda data: decompress(data) if is_compressed(data) else data  # noqa: E731
    ok = 1
    for s, d in jobs:
        try:
            vfs.copy_entry(s, d, recursive=not a.has("files"), on_file=check, transform=transform)
            it.emit("action", f"copy {s.text} -> {d.text}")
        except AmigaFSError as e:
            ok = _fail(it, policy, e, f"copy {s.text}")
    return ok


@builtin("copylib")
def _copylib(it, nodes):
    a = it.args(nodes)
    src, dest = _p(it, a.value("source")), _p(it, a.value("dest"))
    if not src or not dest:
        raise ScriptError(ERR_BADPARM, "copylib needs (source) and (dest)")
    policy = it.policy(a)
    if not _acting(it, a, f"copylib {src} -> {dest}"):
        return 1
    vfs = it.need_vfs()
    try:
        new_data = vfs.read(src, it.cwd)
        se = vfs.stat(src, it.cwd)
        vfs.mkdir(dest, it.cwd, parents=False)  # only one missing level is created
        name = _p(it, a.value("newname")) or se.name
        target = tackon(dest, name)
        old = vfs.stat(target, it.cwd)
        if old is not None:
            nv = amigados.file_version(new_data)
            ov = amigados.file_version(vfs.read(target, it.cwd))
            if nv and ov and ov >= nv:
                it.emit("action", f"copylib {src}: installed {target} is {ov[0]}.{ov[1]}, not older than {nv[0]}.{nv[1]}; kept")
                return 1
        dloc = vfs.resolve_create(target, it.cwd)
        _protected_check(it, policy)(None, dloc, se)
        vfs.write(target, new_data, it.cwd, protect=se.protect, date=se.date, comment=se.comment)
        it.emit("action", f"copylib {src} -> {target}")
        if a.has("infos") and vfs.stat(src + ".info", it.cwd):
            vfs.copy_entry(vfs.resolve(src + ".info", it.cwd), vfs.resolve_create(target + ".info", it.cwd))
    except AmigaFSError as e:
        return _fail(it, policy, e, f"copylib {src}")
    return 1


@builtin("delete")
def _delete(it, nodes):
    a = it.args(nodes)
    it.need(a, 1, "delete")
    path = _p(it, a.pos[0])
    policy = it.policy(a)
    vfs = it.need_vfs()
    if path.strip() == "":
        # "" is the current directory, which DOS won't delete (it is in use);
        # MUI 3.8's installer does (delete unarced) with unarced never set
        it.emit("warning", "delete: empty path (an unset variable?): nothing deleted")
        return 0
    # (infos): the icon goes too (the ZZ9000 installer's Devs:Monitors/Altais)
    icon = path + ".info" if a.has("infos") and not path.lower().endswith(".info") else None
    if icon and vfs.stat(icon, it.cwd) is None:
        icon = None
    if vfs.stat(path, it.cwd) is None and not icon:
        return 0  # nothing to delete is not an error
    if not _acting(it, a, f"delete {path}" + (" (and its icon)" if icon else "")):
        return 1
    for p in (path, icon):
        if p is None or vfs.stat(p, it.cwd) is None:
            continue
        try:
            it.fs_delete(p, force="force" in policy)
        except AmigaFSError as e:
            return _fail(it, policy, e, f"delete {p}")
    return 1


@builtin("rename")
def _rename(it, nodes):
    a = it.args(nodes)
    it.need(a, 2, "rename")
    old, new = _p(it, a.pos[0]), _p(it, a.pos[1])
    if not _acting(it, a, f"rename {old} -> {new}"):
        return 1
    vfs = it.need_vfs()
    try:
        if a.has("disk"):
            loc = vfs.resolve(old, it.cwd)
            vfs.relabel(loc.backend, new.rstrip(":"))
        else:
            vfs.rename(old, new, it.cwd)
        it.emit("action", f"rename {old} -> {new}")
        return 1
    except AmigaFSError as e:
        if it.strict:
            raise it.dos_error(e)
        it.vars["@ioerr"] = e.code
        return 0


_HSPA = {"h": 7, "s": 6, "p": 5, "a": 4}
_RWED = {"r": 3, "w": 2, "e": 1, "d": 0}


def protect_on_flags(mask: int) -> set[str]:
    on = {f for f, b in _HSPA.items() if mask & (1 << b)}
    on |= {f for f, b in _RWED.items() if not mask & (1 << b)}
    return on


def protect_mask(on: set[str], base: int = 0) -> int:
    m = base & ~0xFF
    for f, b in _HSPA.items():
        if f in on:
            m |= 1 << b
    for f, b in _RWED.items():
        if f not in on:
            m |= 1 << b
    return m


def apply_protect_string(mask: int, spec: str) -> int:
    spec = spec.lower().replace(" ", "")
    if "+" not in spec and "-" not in spec:
        return protect_mask(set(spec) & (set(_HSPA) | set(_RWED)), mask)
    on = protect_on_flags(mask)
    mode = "+"
    for c in spec:
        if c in "+-":
            mode = c
        elif c in _HSPA or c in _RWED:
            (on.add if mode == "+" else on.discard)(c)
    return protect_mask(on, mask)


@builtin("protect")
def _protect(it, nodes):
    a = it.args(nodes)
    it.need(a, 1, "protect")
    path = _p(it, a.pos[0])
    vfs = it.need_vfs()
    e = vfs.stat(path, it.cwd)
    if len(a.pos) < 2:
        return -1 if e is None else wrap32(e.protect)
    base = to_int(a.value("override")) if a.has("override") else (e.protect if e else 0)
    spec = a.pos[1]
    new = apply_protect_string(base, spec) if isinstance(spec, str) and not spec.strip().lstrip("-").isdigit() else to_int(spec)
    if not _acting(it, a, f"protect {path} {spec}"):
        return 1
    try:
        vfs.set_meta(path, it.cwd, protect=new & 0xFFFFFFFF)
        it.emit("action", f"protect {path} -> {new:#x}")
        return 1
    except AmigaFSError as e:
        if it.strict:
            raise it.dos_error(e)
        return 0


@builtin("textfile")
def _textfile(it, nodes):
    a = it.args(nodes)
    dest = _p(it, a.value("dest"))
    if not dest:
        raise ScriptError(ERR_BADPARM, "textfile needs (dest)")
    if not _acting(it, a, f"textfile {dest}"):
        return 1
    vfs = it.need_vfs()
    out = bytearray()
    try:
        for tag in a.order:
            if tag.name == "append":
                out += "".join(to_str(v) for v in tag.values).encode("latin-1", "replace")
            elif tag.name == "include":
                out += vfs.read(to_str(tag.values[0]), it.cwd)
        vfs.write(dest, bytes(out), it.cwd)
    except AmigaFSError as e:
        raise it.dos_error(e)
    it.emit("action", f"textfile {dest} ({len(out)} bytes)")
    return 1


@builtin("makeassign")
def _makeassign(it, nodes):
    # Assigns only change buildhdf's name space, never a disk, so they are
    # made in pretend mode too; later statements depend on them.
    a = it.args(nodes)
    it.need(a, 1, "makeassign")
    name = _p(it, a.pos[0]).rstrip(":")
    vfs = it.need_vfs()
    if len(a.pos) < 2:
        vfs.assign(name, None)
        it.emit("action", f"assign {name}: removed")
        return 1
    target = _p(it, a.pos[1])
    try:
        if vfs.exists(target, it.cwd) == 0:
            raise AmigaFSError(ERROR_OBJECT_NOT_FOUND, f"{target} not found")
        vfs.assign(name, vfs.expand(target, it.cwd))
        it.emit("action", f"assign {name}: {target}")
        return 1
    except AmigaFSError as e:
        if it.strict:
            raise it.dos_error(e)
        return 0


@builtin("askdisk")
def _askdisk(it, nodes):
    a = it.args(nodes)
    dest = _p(it, a.value("dest")).rstrip(":")
    if not dest:
        raise ScriptError(ERR_BADPARM, "askdisk needs (dest)")
    vfs = it.need_vfs()
    if not vfs.is_mounted(dest):
        raise ScriptAbort(f"askdisk: volume {dest}: is not configured (add it to the job's volume: list)")
    if a.has("newname"):
        name = _p(it, a.value("newname")).rstrip(":")
        vfs.assign(name, vfs.expand(f"{dest}:"))
        it.emit("action", f"assign {name}: {dest}:")
    it.emit("askdisk", f"{dest}: available")
    return 1


# ----------------------------------------------------- S:User-Startup


def update_user_startup(text: str, app: str, commands: str) -> str:
    begin = re.compile(rf"^;BEGIN {re.escape(app)}[ \t]*$", re.IGNORECASE | re.MULTILINE)
    end = re.compile(rf"^;END {re.escape(app)}[ \t]*$\n?", re.IGNORECASE | re.MULTILINE)
    commands = commands.rstrip("\n") + "\n" if commands else ""
    section = f";BEGIN {app}\n{commands};END {app}\n"
    mb = begin.search(text)
    if mb:
        me = end.search(text, mb.end())
        if me:
            return text[: mb.start()] + section + text[me.end() :]
    if text and not text.endswith("\n"):
        text += "\n"
    return text + section


def insert_lines(text: str, lines: list[str], where: str = "end", pattern: str = "") -> tuple[str, str]:
    """``lines`` into ``text`` before or after the first line matching ``pattern``
    (a case-insensitive regex), or at the end. Returns (new text, what happened):
    "inserted", "present" (every line is already there: nothing changes, so a
    rebuild doesn't add them twice) or "no match"."""
    have = {l.rstrip() for l in text.splitlines()}
    if all(l.rstrip() in have for l in lines):
        return text, "present"
    old = text.splitlines(keepends=True)
    if old and not old[-1].endswith("\n"):
        old[-1] += "\n"
    block = [l.rstrip("\n") + "\n" for l in lines]
    if where == "end":
        return "".join(old + block), "inserted"
    rx = re.compile(pattern, re.IGNORECASE)
    for i, line in enumerate(old):
        if rx.search(line):
            at = i if where == "before" else i + 1
            return "".join(old[:at] + block + old[at:]), "inserted"
    return text, "no match"


@builtin("buildhdf-writefile")
def _writefile(it, nodes):
    """buildhdf's own, for the iff: action (no Installer has it):
    (buildhdf-writefile FILE HEX) writes FILE with the bytes HEX spells."""
    a = it.args(nodes)
    it.need(a, 2, "buildhdf-writefile")
    path = _p(it, a.pos[0])
    try:
        data = bytes.fromhex(to_str(a.pos[1]))
    except ValueError:
        raise ScriptError(ERR_BADPARM, f"buildhdf-writefile {path}: not hex digits") from None
    if not _acting(it, a, f"write {path}"):
        return 1
    try:
        it.need_vfs().write(path, data, it.cwd)
    except AmigaFSError as e:
        raise it.dos_error(e)
    it.emit("action", f"write {path} ({len(data)} bytes)")
    return 1


@builtin("buildhdf-screenmode")
def _screenmode(it, nodes):
    """buildhdf's own, for the screenmode: action (no Installer has it):
    (buildhdf-screenmode MODE DEPTH CHIPREV FORMATS AUTOSCROLL) writes
    ENVARC:Sys/screenmode.prefs, a Picasso96 mode's ID worked out from
    DEVS:Picasso96Settings (see screenmode.py)."""
    from .screenmode import ScreenModeError, parse_formats, prefs_bytes, resolve

    a = it.args(nodes)
    mode, depth, chiprev, formats, autoscroll = (list(a.pos) + ["", "auto", "", "", 1])[:5]
    mode, path = to_str(mode), "ENVARC:Sys/screenmode.prefs"
    if not _acting(it, a, f"screenmode {mode}"):
        return 1
    vfs = it.need_vfs()
    try:
        settings = vfs.read("DEVS:Picasso96Settings", it.cwd) if vfs.exists("DEVS:Picasso96Settings", it.cwd) else None
        display_id, bits = resolve(mode, to_str(depth), to_str(chiprev), settings, parse_formats(to_str(formats)))
        vfs.write(path, prefs_bytes(display_id, bits, bool(to_int(autoscroll))), it.cwd)
    except ScreenModeError as e:
        raise ScriptAbort(str(e)) from None
    except AmigaFSError as e:
        raise it.dos_error(e)
    it.emit("action", f"screenmode {mode}: display ID 0x{display_id:08x}, depth {bits}, into {path}")
    return 1


@builtin("buildhdf-insertlines")
def _insertlines(it, nodes):
    """buildhdf's own, for the insert: action (no Installer has it):
    (buildhdf-insertlines FILE LINES WHERE PATTERN OPTIONAL), WHERE being
    "before", "after" or "end". With OPTIONAL, no matching line appends them."""
    a = it.args(nodes)
    path, text, where, pattern, optional = (list(a.pos) + ["", "", "end", "", 0])[:5]
    path, where, pattern = _p(it, path), _p(it, where), _p(it, pattern)
    lines = to_str(text).splitlines()
    what = f"insert {len(lines)} line(s) into {path}" + (f" {where} /{pattern}/" if where != "end" else "")
    if not _acting(it, a, what):
        return 1
    vfs = it.need_vfs()
    try:
        old = vfs.read(path, it.cwd).decode("latin-1")
        new, done = insert_lines(old, lines, where, pattern)
        if done == "no match":
            if not to_int(optional):
                raise ScriptAbort(f"{path}: no line matches {pattern!r}, so the lines can't go {where} it "
                                  f"(optional: true appends them instead)")
            new, done = insert_lines(old, lines)
            done = "appended (no line matches)"
        if done == "present":
            it.emit("action", f"{path}: the lines are already there")
            return 1
        vfs.write(path, new.encode("latin-1"), it.cwd)
    except AmigaFSError as e:
        raise it.dos_error(e)
    it.emit("action", f"{what}: {done}")
    return 1


def replace_lines(text: str, pattern: str, lines: list[str]) -> tuple[str, str]:
    """Every line of ``text`` matching ``pattern`` (a case-insensitive regex)
    swapped for ``lines`` (none: the matching lines go). Returns (new text, what
    happened): "replaced N line(s)", "present" (nothing changes: the matching
    lines already read so, or none match and the new lines are already there,
    so a rebuild finds the file done) or "no match"."""
    rx = re.compile(pattern, re.IGNORECASE)
    block = [l.rstrip("\n") + "\n" for l in lines]
    out, n = [], 0
    for line in text.splitlines(keepends=True):
        if rx.search(line):
            out += block
            n += 1
        else:
            out.append(line)
    new = "".join(out)
    if n:
        return (text, "present") if new == text else (new, f"replaced {n} line(s)")
    have = {l.rstrip() for l in text.splitlines()}
    return text, "present" if all(l.rstrip() in have for l in lines) else "no match"


@builtin("buildhdf-replacelines")
def _replacelines(it, nodes):
    """buildhdf's own, for the replace: action (no Installer has it):
    (buildhdf-replacelines FILE PATTERN LINES OPTIONAL). With OPTIONAL, no
    matching line leaves the file as it is."""
    a = it.args(nodes)
    path, pattern, text, optional = (list(a.pos) + ["", "", "", 0])[:4]
    path, pattern = _p(it, path), _p(it, pattern)
    lines = to_str(text).splitlines()
    what = f"replace lines matching /{pattern}/ in {path}"
    if not _acting(it, a, what):
        return 1
    vfs = it.need_vfs()
    try:
        old = vfs.read(path, it.cwd).decode("latin-1")
        new, done = replace_lines(old, pattern, lines)
        if done == "no match":
            if not to_int(optional):
                raise ScriptAbort(f"{path}: no line matches {pattern!r}, so there is nothing to replace "
                                  f"(optional: true allows that)")
            it.emit("action", f"{path}: no line matches {pattern!r}, nothing replaced")
            return 1
        if done == "present":
            it.emit("action", f"{path}: the lines are already there")
            return 1
        vfs.write(path, new.encode("latin-1"), it.cwd)
    except AmigaFSError as e:
        raise it.dos_error(e)
    it.emit("action", f"{what}: {done}")
    return 1


@builtin("startup")
def _startup(it, nodes):
    a = it.args(nodes)
    app = _p(it, a.pos[0]) if a.pos else to_str(it.vars.get("@app-name"))
    commands = "".join(to_str(v) for t in a.all("command") for v in t.values)
    if a.has("prompt"):
        # startup is a statement, not an ask function: its prompt and help are for
        # the display where the user confirms the User-Startup change, which the
        # Installer shows only in expert mode. Unattended it's a yes/no question
        # like askbool, named "startup", so an answer can decline the change.
        q = Question(function="startup", prompt=a.text("prompt"), help=a.text("help"), default=1,
                     shown=it.user_level >= 2)
        if not yes_no("startup", it.ask(q)):
            it.emit("action", f"startup section {app} not written (answered no)")
            return 0
    if not _acting(it, a, f"startup {app}"):
        return 1
    vfs = it.need_vfs()
    try:
        try:
            old = vfs.read("S:User-Startup", it.cwd).decode("latin-1")
        except AmigaFSError:
            old = ""
        vfs.write("S:User-Startup", update_user_startup(old, app, commands).encode("latin-1"), it.cwd)
        try:
            seq = vfs.read("S:Startup-Sequence", it.cwd).decode("latin-1")
            if "user-startup" not in seq.lower():
                seq = seq.rstrip("\n") + "\n\nif exists S:User-Startup\n    execute S:User-Startup\nendif\n"
                vfs.write("S:Startup-Sequence", seq.encode("latin-1"), it.cwd)
                it.emit("action", "S:Startup-Sequence now executes S:User-Startup")
        except AmigaFSError:
            pass
    except AmigaFSError as e:
        raise it.dos_error(e)
    it.emit("action", f"startup section {app} written to S:User-Startup")
    return 1


# --------------------------------------------------------- run / execute


def _with_execute_dir(it, fn):
    exec_dir = to_str(it.vars.get("@execute-dir"))
    if not exec_dir:
        return fn()
    saved, it.cwd = it.cwd, exec_dir
    try:
        return fn()
    finally:
        it.cwd = saved


@builtin("run")
def _run(it, nodes):
    a = it.args(nodes)
    return _run_line(it, a, "".join(to_str(v) for v in a.pos))


def _run_line(it, a, line: str) -> int:
    if not _acting(it, a, f"run {line.strip()}"):
        return 0
    it.need_vfs()
    it.emit("run", line.strip())
    try:
        rc = _with_execute_dir(it, lambda: amigados.run_command_line(it, line))
    except AmigaFSError as e:
        raise it.dos_error(e)
    it.vars["@ioerr"] = 0
    return rc


_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


@builtin("buildhdf-run")
def _buildhdf_run(it, nodes):
    """buildhdf's own, for the run: action (no Installer has it):
    (buildhdf-run LINE FAILAT) runs LINE as (run) does; a return code of FAILAT
    or more aborts, with the last lines the command (or a script it executed)
    printed, which are otherwise only in the verbose log."""
    a = it.args(nodes)
    line = to_str(a.pos[0]) if a.pos else ""
    failat = to_int(a.pos[1]) if len(a.pos) > 1 else 10
    start = len(it.events)
    rc = _run_line(it, a, line)
    if rc < failat:
        return rc
    said = [s.strip() for k, t in it.events[start:] if k in ("output", "warning")
            for s in _ANSI.sub("", t).splitlines() if s.strip()]
    why = "; ".join(s[:200] for s in said[-2:])
    raise ScriptAbort(f"{line.strip()}: failed, return code {rc}" + (f" ({why})" if why else ""))


@builtin("execute")
def _execute(it, nodes):
    a = it.args(nodes)
    it.need(a, 1, "execute")
    path = _p(it, a.pos[0])
    script_args = [w for v in a.pos[1:] for w, _ in amigados.tokenize(to_str(v))]
    if not _acting(it, a, f"execute {path}"):
        return 0
    it.emit("execute", path)
    try:
        return _with_execute_dir(it, lambda: amigados.execute_script(it, path, script_args))
    except AmigaFSError as e:
        raise it.dos_error(e)


@builtin("rexx")
def _rexx(it, nodes):
    """(rexx SCRIPT ARGS...) runs "rx SCRIPT ARGS" (the arguments joined with
    spaces, as InstallerLG does). buildhdf has no ARexx (vamos has no
    RexxMast), so a job's command: rule matching that line decides the result,
    as for a command it should not run; without one the step stops."""
    a = it.args(nodes)
    it.need(a, 1, "rexx")
    line = " ".join(["rx"] + [to_str(v) for v in a.pos])
    if not _acting(it, a, line):
        return 0
    it.need_vfs()
    cl = amigados.parse_command_line(line)
    rule = amigados.command_rule(it, line, cl) if cl is not None else None
    if rule is None or rule.get("run", False):
        raise ScriptError(ERR_SCRIPT, f"{line}: buildhdf can't run ARexx scripts; give the job a command: rule "
                                      f"that matches this line (match: '^rx ', rc: 0) to decide its result")
    it.emit("rexx", line)
    rc = amigados.run_command_line(it, line)
    it.vars["@ioerr"] = 0
    return rc


# ------------------------------------------------------------------ icons

PENDING.difference_update({"tooltype", "iconinfo"})


def _icon_path(name: str) -> str:
    return name if name.lower().endswith(".info") else name + ".info"


@builtin("tooltype")
def _tooltype(it, nodes):
    from .icons import NO_ICON_POSITION, Icon

    a = it.args(nodes)
    dest = _p(it, a.value("dest"))
    if not dest:
        # e.g. Janus 2.1: (foreach "SYS:PC" "#?.info" (tooltype (swapcolors))).
        # Installer 1.12, which Janus ships and runs, does no dest check here:
        # GetDiskObject fails and the statement does nothing. Installer 47.19
        # (OS 3.2) rejects it ("Icon name string argument expected").
        it.emit("warning", "tooltype without (dest): ignored")
        return 0
    path = _icon_path(dest)
    vfs = it.need_vfs()
    e = vfs.stat(path, it.cwd)
    if e is None:
        it.emit("warning", f"tooltype: {path} not found")  # ignored, as InstallerLG does
        return 0
    if not _acting(it, a, f"tooltype {path}"):
        return 1
    try:
        icon = Icon.parse(vfs.read(path, it.cwd))
    except ValueError as err:
        raise ScriptError(ERR_BADPARM, f"tooltype: {path}: {err}")
    for t in a.all("settooltype"):
        if not t.values:
            continue
        icon.set_tooltype(to_str(t.values[0]), to_str(t.values[1]) if len(t.values) > 1 else None)
    if a.has("setdefaulttool"):
        icon.default_tool = _p(it, a.value("setdefaulttool"))
    if a.has("setstack"):
        icon.stack = to_int(a.value("setstack"))
    if a.has("noposition"):
        icon.position = (NO_ICON_POSITION, NO_ICON_POSITION)
    if a.has("setposition"):
        icon.position = (to_int(a.value("setposition", 0)), to_int(a.value("setposition", 1)))
    try:
        vfs.write(path, icon.serialize(), it.cwd, protect=e.protect, date=e.date, comment=e.comment)
    except AmigaFSError as err:
        raise it.dos_error(err)
    it.emit("action", f"tooltype {path}")
    return 1


@builtin("iconinfo")
def _iconinfo(it, nodes):
    from .icons import Icon

    a = it.args(nodes)
    path = _icon_path(_p(it, a.value("dest")))
    try:
        icon = Icon.parse(it.need_vfs().read(path, it.cwd))
    except (AmigaFSError, ValueError) as err:
        it.vars["@ioerr"] = getattr(err, "code", 0)
        return 0
    for t in a.all("gettooltype"):
        if len(t.values) >= 2:
            it.vars[to_str(t.values[1]).lower()] = icon.get_tooltype(to_str(t.values[0])) or ""
    if a.has("getdefaulttool"):
        it.vars[to_str(a.value("getdefaulttool")).lower()] = icon.default_tool or ""
    if a.has("getstack"):
        it.vars[to_str(a.value("getstack")).lower()] = icon.stack
    if a.has("getposition"):
        x, y = icon.position
        it.vars[to_str(a.value("getposition", 0)).lower()] = x
        it.vars[to_str(a.value("getposition", 1)).lower()] = y
    return 1
