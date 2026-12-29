"""Install packages that have no Installer script.

A job (or build step) can say ``to:`` and/or ``actions:``; buildhdf then writes an
Installer script for it and runs that, so logging, ``--pretend``, protection bits
and icons behave exactly as for scripted installs. Paths are inside the package
(the job's downloaded ``url:`` archive, or ``from:`` a volume name) unless they are
Amiga paths (``Work:x``, ``LIBS:``).

``to: "Work:"`` is the drawer shortcut: an archive of drawers has them copied there
with their icons, as when they are dragged on Workbench. A flat archive (files at the
top level, perhaps next to drawers) has everything copied, so it wants a drawer:
``to: "Work:AmiPart"``. Any ``actions:`` run after it.

Missing drawers in a ``to:`` path are created one level at a time, each with a
drawer icon so Workbench shows it (not below system assigns such as ``LIBS:``).

``actions:`` is a list; each item is one mapping, named by its first key::

    - copy: SomeTool              # a drawer: lands as Work:SomeTool, with SomeTool.info
      to: "Work:"
      contents: false             # true: the drawer's contents go into to: instead
      icons: true                 # false: no icons for the drawer (one is made when the
                                  # package has none) or for new drawers along to:
    - copy: Libs/some.library     # a file; version-check: true = copylib (keep newer)
      to: "LIBS:"
      newname: other.library
    - copy: "DEVS:DataTypes/PNG"  # optional: true skips a source that isn't there
      to: "SYS:Storage/DataTypes"
      optional: true
    - copy: "Fonts/#?"            # a pattern in the last component
      to: "FONTS:"
    - copy: "devtest_#?/devtest"  # wildcards in drawer names must match one drawer
      to: "SYS:C"
    - makedir: "Work:Data"        # icon: true makes a drawer icon
    - delete: "Work:Old"          # all: true deletes a drawer with its contents
    - protect: "C:Tool"
      flags: "+e"
    - startup: SomeTool           # a ;BEGIN SomeTool section in S:User-Startup
      lines: ['Assign SomeTool: "Work:SomeTool"']
    - assign: SomeTool            # shorthand for the startup section above
      path: "Work:SomeTool"
    - tooltype: "Work:SomeTool/SomeTool.info"
      set: {PUBSCREEN: Workbench, OLD: null}   # null removes a tooltype
      default-tool: "SYS:Utilities/MultiView"
      stack: 16384
    - textfile: "ENVARC:SomeTool.prefs"
      text: "MODE=1\\n"
    - iff: "ENVARC:Sys/ahi.prefs"   # a binary IFF file, such as a prefs editor saves:
      form: PREF                    # FORM PREF, then its chunks in order; each
      chunks:                       # field is "TYPE VALUE", big-endian:
        - PRHD: ["u8 0", "u8 0", "u32 0"]
        - AHIU: ["u8 0", "u8 0", "u16 4", "u32 {ahi-mode}", "fixed 0.9", "hex 00ff"]
    - insert: "Run <>NIL: SYS:C/TitleShadow"   # lines into a text file: before or after
      into: "S:Startup-Sequence"              # the first line matching a regex (any
      before: VisualPrefs                     # case), or at the end without either;
      optional: false                         # true: no match appends them. Lines
                                              # already there aren't added again.
    - replace: "^C:SetPatch"                  # every line matching a regex (any case)
      in: "S:Startup-Sequence"                # becomes the with: line, or lines ([]
      with: "C:SetPatch QUIET SKIPROMUPDATES" # removes it). No match fails, unless
      optional: false                         # true or the with: lines are there.
    - run: 'C:Protect "Work:SomeTool/SomeTool" +e'   # an AmigaDOS command line; a return
      failat: 10                  # code of failat (default 10, an error) or more fails the step
    - unsnapshot: "Work:"         # clear the icon positions in a drawer, so Workbench
      all: true                   # places them (no overlaps); all: also in its drawers.
                                  # A file ("Work:SnoopDos", or SnoopDos.info) does its icon.
"""

from __future__ import annotations

import os
import re

ACTION_KEYS = ("copy", "makedir", "delete", "protect", "startup", "assign", "tooltype", "textfile", "iff",
               "insert", "replace", "run", "unsnapshot", "screenmode")


class ActionError(ValueError):
    pass


def q(text) -> str:
    """An Installer string literal."""
    s = str(text).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n").replace("\t", "\\t")
    return f'"{s}"'


def _is_amiga(path: str) -> bool:
    return ":" in path


def _join(base: str, name: str) -> str:
    if not base:
        return name
    return base + name if base.endswith((":", "/")) else base + "/" + name


def _fileonly(path: str) -> str:
    return path[max(path.rfind("/"), path.rfind(":")) + 1:]


def _pathonly(path: str) -> str:
    i = max(path.rfind("/"), path.rfind(":"))
    if i < 0:
        return ""
    return path[: i + 1] if path[i] == ":" else path[:i]


# drawers below these normally have no icons (system directories)
SYSTEM_ASSIGNS = {"c", "l", "libs", "devs", "s", "fonts", "locale", "env", "envarc", "t", "keymaps",
                  "printers", "rexx", "help", "classes"}


# iff: field types: (bytes, signed); bool is the Amiga's BOOL, a 16-bit word
_IFF_INTS = {"u8": (1, False), "u16": (2, False), "u32": (4, False),
             "i8": (1, True), "i16": (2, True), "i32": (4, True), "bool": (2, False)}
IFF_TYPES = tuple(_IFF_INTS) + ("fixed", "text", "hex")


def _iff_id(name, what: str) -> bytes:
    raw = str(name).encode("latin-1", "replace")
    if len(raw) != 4 or not all(0x20 <= c <= 0x7E for c in raw):
        raise ActionError(f"{what}: {name!r} is not an IFF ID (four printable characters, such as PREF)")
    return raw


def iff_field(field, what: str) -> bytes:
    """One "TYPE VALUE" field of an iff: chunk as big-endian bytes."""
    kind, _, value = str(field).strip().partition(" ")
    kind, value = kind.lower(), value.strip()
    try:
        if kind in _IFF_INTS:
            size, signed = _IFF_INTS[kind]
            if kind == "bool":
                n = {"true": 1, "false": 0}.get(value.lower(), None)
                n = int(value, 0) if n is None else n
            else:
                n = int(value, 0)
            return n.to_bytes(size, "big", signed=signed)
        if kind == "fixed":  # 16.16, as Fixed in the includes: 0.9 is 0xE666
            return round(float(value) * 0x10000).to_bytes(4, "big", signed=True)
        if kind == "text":
            return value.encode("latin-1")
        if kind == "hex":
            return bytes.fromhex(value)
    except (ValueError, OverflowError, UnicodeEncodeError) as e:
        raise ActionError(f"{what}: {field!r}: {e}") from None
    raise ActionError(f"{what}: {field!r}: the type is one of {', '.join(IFF_TYPES)}, then the value")


def iff_bytes(form, chunks, what: str = "iff") -> bytes:
    """FORM ``form`` with ``chunks`` ([{ID: [fields]}], in order), padded as IFF
    wants: a chunk of odd size gets a pad byte that its size doesn't count."""
    body = _iff_id(form, f"{what}: form")
    if not isinstance(chunks, list) or not chunks:
        raise ActionError(f"{what}: chunks: a list of {{ID: [fields]}}, such as {{PRHD: [\"u8 0\", \"u8 0\", "
                          f"\"u32 0\"]}}")
    for i, chunk in enumerate(chunks, 1):
        if not isinstance(chunk, dict) or len(chunk) != 1:
            raise ActionError(f"{what}: chunk {i}: one ID with its fields, such as {{AHIG: [...]}}")
        (cid, fields), = chunk.items()
        where = f"{what}: {cid}"
        fields = fields if isinstance(fields, list) else [] if fields is None else [fields]
        data = b"".join(iff_field(f, where) for f in fields)
        body += _iff_id(cid, f"{what}: chunk {i}") + len(data).to_bytes(4, "big") + data + b"\0" * (len(data) & 1)
    return b"FORM" + len(body).to_bytes(4, "big") + body


def _wild(name: str) -> bool:
    return any(c in name for c in "#?*()|~[]%")


class ScriptWriter:
    def __init__(self, package: str | None, package_root: str | None = None):
        self.package = package  # volume name of the package ("MMULib"), or None
        self.root = package_root  # host directory of the package, for the drawer shortcut
        self.lines: list[str] = []
        self.warnings: list[str] = []
        self.has_unsnapshot_proc = False

    def src(self, path: str) -> str:
        path = str(path)
        if _is_amiga(path):
            return path
        if not self.package:
            raise ActionError(f"{path!r} is a path inside the package, but the job has no url: archive "
                              f"(or from: volume); use an Amiga path")
        return f"{self.package}:{self.resolve_drawers(path.strip('/'))}"

    def resolve_drawers(self, path: str) -> str:
        """Wildcards in drawer names ("devtest_#?/devtest") are matched against the
        package now, so a version in a drawer name doesn't break the job; each one
        must match exactly one drawer. The last component may stay a pattern."""
        comps = path.split("/")
        if not self.root or not any(_wild(c) for c in comps[:-1]):
            return path
        from . import patterns

        cur, out = self.root, []
        for comp in comps[:-1]:
            if _wild(comp):
                hits = sorted(e for e in os.listdir(cur)
                              if os.path.isdir(os.path.join(cur, e)) and patterns.match(comp, e))
                if len(hits) != 1:
                    raise ActionError(f"{path!r}: {comp!r} matches {len(hits)} drawers in the package"
                                      + (f" ({', '.join(hits)})" if hits else "") + "; it must match one")
                comp = hits[0]
            out.append(comp)
            cur = os.path.join(cur, comp)
        return "/".join(out + [comps[-1]])

    def emit(self, line: str):
        self.lines.append(line)

    def ensure_drawers(self, path: str, icons: bool = True):
        """Create each missing drawer of ``path`` (an Amiga path), one level at a
        time, with a drawer icon so Workbench shows it: a drawer without an icon is
        hidden. Not under system assigns (LIBS:, C:…), whose drawers have none."""
        vol, sep, rest = path.partition(":")
        if not sep or not rest.strip("/"):
            return
        icons = icons and vol.lower() not in SYSTEM_ASSIGNS
        cur = vol + ":"
        for comp in rest.strip("/").split("/"):
            cur = _join(cur, comp)
            self.emit(f"(if (= (exists {q(cur)}) 0) (makedir {q(cur)}{' (infos)' if icons else ''}))")

    # --------------------------------------------------------------- actions

    def copy(self, a: dict):
        src = self.src(a["copy"])
        if "to" not in a:
            raise ActionError(f"copy {a['copy']!r}: needs to:")
        dest = str(a["to"])
        self.ensure_drawers(dest, a.get("icons", True))
        name, parent = _fileonly(src), _pathonly(src)
        if _wild(name):
            # icons: false copies what the pattern matches, icons only when it matches them
            infos = " (infos)" if a.get("icons", True) else ""
            self.emit(f"(copyfiles (source {q(parent)}) (dest {q(dest)}) (pattern {q(name)}){infos} (nogauge))")
            return
        newname = a.get("newname")
        infos = a.get("icons", True)
        # a drawer: dragged into dest (with its icon), or its contents copied into dest
        drawer_dest = dest if a.get("contents") else _join(dest, newname or name)
        file_args = f"(source {q(src)}) (dest {q(dest)})" + (f" (newname {q(newname)})" if newname else "")
        if a.get("version-check"):
            file_stmt = f"(copylib {file_args}{' (infos)' if infos else ''})"
        else:
            file_stmt = f"(copyfiles {file_args}{' (infos)' if infos else ''} (nogauge))"
        dir_stmts = f"(copyfiles (source {q(src)}) (dest {q(drawer_dest)}) (all) (nogauge))"
        if infos and not a.get("contents"):
            icon_name = (newname or name) + ".info"
            # an archive without an icon for the drawer (HDPart-0.17.lha): give it a
            # default drawer icon, or Workbench hides the drawer
            dir_stmts += (f" (if (exists {q(src + '.info')}) (copyfiles (source {q(src + '.info')}) "
                          f"(dest {q(dest)}) (newname {q(icon_name)}) (nogauge))"
                          + (f" (makedir {q(drawer_dest)} (infos))" if a.get("_make_icon", True) else "") + ")")
        # optional: true skips a source that isn't there (an OS's own file a package
        # replaces, on the OS versions that have it)
        missing = "" if a.get("optional") else f" (abort {q('copy: ' + src + ' not found')})"
        self.emit(f"(if (= (exists {q(src)}) 2) ({dir_stmts}) (if (= (exists {q(src)}) 1) {file_stmt}{missing}))")

    def makedir(self, a: dict):
        parent = _pathonly(str(a["makedir"]))
        if parent and not parent.endswith(":"):
            self.ensure_drawers(parent, a.get("icon", False))
        self.emit(f"(makedir {q(a['makedir'])}{' (infos)' if a.get('icon') else ''})")

    def delete(self, a: dict):
        if a.get("all"):
            self.emit(f"(run {q('Delete ' + q(a['delete']) + ' ALL QUIET FORCE')})")
        else:
            self.emit(f"(delete {q(a['delete'])} (optional \"force\"))")

    def protect(self, a: dict):
        if "flags" not in a:
            raise ActionError(f"protect {a['protect']!r}: needs flags:")
        self.emit(f"(protect {q(a['protect'])} {q(a['flags'])})")

    def startup(self, a: dict):
        lines = a.get("lines")
        if lines is None:
            lines = [a["command"]] if "command" in a else []
        if isinstance(lines, str):
            lines = [lines]
        text = "".join(str(l).rstrip("\n") + "\n" for l in lines)
        self.emit(f"(startup {q(a['startup'])} (command {q(text)}))")

    def assign(self, a: dict):
        if "path" not in a:
            raise ActionError(f"assign {a['assign']!r}: needs path:")
        name = str(a["assign"]).rstrip(":")
        self.startup({"startup": a.get("section", name), "lines": [f'Assign {name}: "{a["path"]}"']})
        self.emit(f"(makeassign {q(name)} {q(a['path'])})")  # for later actions in this job

    def tooltype(self, a: dict):
        parts = [f"(dest {q(a['tooltype'])})"]
        for key, value in (a.get("set") or {}).items():
            parts.append(f"(settooltype {q(key)})" if value is None else f"(settooltype {q(key)} {q(value)})")
        if "default-tool" in a:
            parts.append(f"(setdefaulttool {q(a['default-tool'])})")
        if "stack" in a:
            parts.append(f"(setstack {int(a['stack'])})")
        self.emit("(tooltype " + " ".join(parts) + ")")

    def textfile(self, a: dict):
        text = a.get("text", "")
        self.emit(f"(textfile (dest {q(a['textfile'])}) (append {q(text)}))")

    def iff(self, a: dict):
        """A binary IFF file, such as a prefs editor saves (ENVARC:Sys/ahi.prefs)."""
        path = str(a["iff"] or "")
        if not _is_amiga(path):
            raise ActionError("iff: needs an Amiga path, such as ENVARC:Sys/ahi.prefs")
        if "form" not in a:
            raise ActionError(f"iff {path}: needs form: its FORM type, such as PREF")
        data = iff_bytes(a["form"], a.get("chunks"), f"iff {path}")
        self.emit(f"(buildhdf-writefile {q(path)} {q(data.hex())})")

    def screenmode(self, a: dict):
        """The Workbench's screen mode, in ENVARC:Sys/screenmode.prefs: a native mode
        by name, a Picasso96 one as [BOARD:]WIDTHxHEIGHTxBITS (its ID from the image's
        DEVS:Picasso96Settings when the action runs), or a hex display ID."""
        from .screenmode import ScreenModeError, parse_formats

        mode = str(a["screenmode"] or "").strip()
        if not mode:
            raise ActionError("screenmode: needs a mode, such as PAL:High Res Laced or 1280x720x16")
        formats = a.get("formats") or ""
        if isinstance(formats, dict):
            formats = ",".join(f"{k}={v}" for k, v in formats.items())
        try:
            parse_formats(formats)
        except ScreenModeError as e:
            raise ActionError(f"screenmode {mode}: {e}") from None
        self.emit(f"(buildhdf-screenmode {q(mode)} {q(str(a.get('depth', 'auto')))} {q(str(a.get('chiprev', '')))} "
                  f"{q(str(formats))} {0 if a.get('autoscroll') is False else 1})")

    def insert(self, a: dict):
        """Lines into an existing text file, before or after the first line matching
        a regex: what startup: can't do when the order matters (TitleShadow before
        VisualPrefs in S:Startup-Sequence)."""
        into = str(a.get("into") or "")
        if not _is_amiga(into):
            raise ActionError("insert: needs into: an Amiga path, such as S:Startup-Sequence")
        lines = a["insert"]
        lines = [lines] if isinstance(lines, str) else list(lines or [])
        if not lines:
            raise ActionError(f"insert into {into}: no lines")
        if "before" in a and "after" in a:
            raise ActionError(f"insert into {into}: before: or after:, not both")
        where = "before" if "before" in a else "after" if "after" in a else "end"
        pattern = str(a.get(where, ""))
        try:
            re.compile(pattern)
        except re.error as e:
            raise ActionError(f"insert into {into}: {where}: {pattern!r} is not a valid regex ({e})") from None
        text = "".join(str(l).rstrip("\n") + "\n" for l in lines)
        self.emit(f"(buildhdf-insertlines {q(into)} {q(text)} {q(where)} {q(pattern)} "
                  f"{1 if a.get('optional') else 0})")

    def replace(self, a: dict):
        """Every line of an existing text file matching a regex swapped for other
        lines, as sed's c command does: a line changed in place (SetPatch's options
        in S:Startup-Sequence)."""
        file = str(a.get("in") or "")
        if not _is_amiga(file):
            raise ActionError("replace: needs in: an Amiga path, such as S:Startup-Sequence")
        pattern = str(a["replace"] or "")
        if not pattern:
            raise ActionError(f"replace in {file}: no regex (it would match every line)")
        try:
            re.compile(pattern)
        except re.error as e:
            raise ActionError(f"replace in {file}: {pattern!r} is not a valid regex ({e})") from None
        if "with" not in a:
            raise ActionError(f"replace {pattern!r} in {file}: needs with: a line, a list of lines, "
                              f"or [] to remove the line")
        lines = a["with"]
        lines = list(lines) if isinstance(lines, list) else [] if lines is None else [lines]
        text = "".join(str(l).rstrip("\n") + "\n" for l in lines)
        self.emit(f"(buildhdf-replacelines {q(file)} {q(pattern)} {q(text)} {1 if a.get('optional') else 0})")

    def run(self, a: dict):
        """An AmigaDOS command line. A return code of failat or more fails the step:
        10 (ERROR) by default, as in an AmigaDOS script, so warnings (5) don't."""
        line = str(a["run"])
        failat = a.get("failat", 10)
        if isinstance(failat, bool) or not isinstance(failat, int) or failat < 1:
            raise ActionError(f"run {line!r}: failat must be a whole number, 1 or more (got {failat!r})")
        self.emit(f"(buildhdf-run {q(line)} {failat})")

    def unsnapshot(self, a: dict):
        """Workbench's Unsnapshot: the icons get no saved position, so Workbench
        lays them out itself when the drawer opens. disk.info (the volume's icon on
        the Workbench screen) is left alone."""
        path = str(a["unsnapshot"])
        if not _is_amiga(path):
            raise ActionError(f"unsnapshot {path!r}: needs an Amiga path (a drawer or an icon)")
        if path.lower().endswith(".info"):
            self.emit(f"(tooltype (dest {q(path)}) (noposition))")
            return
        if not self.has_unsnapshot_proc:
            self.has_unsnapshot_proc = True
            self.emit('(procedure P_UNSNAPSHOT #dir #all ('
                      '(foreach #dir "#?" '
                      '(if (and (patmatch "#?.info" @each-name) (not (patmatch "disk.info" @each-name)) '
                      '(<> @each-type 2)) '
                      '(tooltype (dest (tackon #dir @each-name)) (noposition))) '
                      # Installer arguments are global variables: after the call #dir
                      # is the subdrawer, so put the parent back
                      '(if (and #all (= @each-type 2)) ((P_UNSNAPSHOT (tackon #dir @each-name) #all) '
                      '(set #dir (pathonly #dir)))))))')
        # not a drawer (a program, a prefs editor): its own icon
        self.emit(f"(if (= (exists {q(path)}) 2) (P_UNSNAPSHOT {q(path)} {1 if a.get('all') else 0}) "
                  f"(if (exists {q(path + '.info')}) (tooltype (dest {q(path)}) (noposition)) "
                  f"(abort {q('unsnapshot: ' + path + ' is not a drawer, and has no icon')})))")

    # ------------------------------------------------------------- drawers

    def drawers_to(self, dest: str):
        """The drawer shortcut. An archive of drawers (each with or without its
        icon) has its drawers copied into ``dest``, as when they are dragged there.
        Anything else at the top level (a program, docs) means a flat archive: all
        of it is copied, files with their icons; into a volume root that scatters
        it, so there is a warning."""
        if not self.root:
            raise ActionError("to: needs a package: a url: archive (or from: volume)")
        entries = sorted(os.listdir(self.root))
        dirs = [e for e in entries if os.path.isdir(os.path.join(self.root, e))]
        dir_icons = {d.lower() + ".info" for d in dirs}
        files = [e for e in entries if e not in dirs and e.lower() not in dir_icons]
        # icons are copied with their files; a lone icon (disk.info) is skipped
        loose = [f for f in files if not f.lower().endswith(".info")]
        for d in dirs:  # a flat archive's drawers (Catalogs) get no made-up icons
            self.copy({"copy": d, "to": dest, "_make_icon": not loose})
        for f in loose:
            self.copy({"copy": f, "to": dest})
        if loose and not dest.rstrip("/").partition(":")[2]:
            name = self.package or "the package"
            self.warnings.append(
                f"{name} is a flat archive ({', '.join(loose[:3])}{', ...' if len(loose) > 3 else ''} at its top "
                f"level): its files were copied into {dest} itself; to put them in a drawer, use "
                f'to: "{dest.rstrip("/")}{"" if dest.endswith(":") else "/"}<Drawer>"')
        self.emit(f"(set @default-dest {q(_join(dest, dirs[0]) if len(dirs) == 1 and not loose else dest)})")


def build_script(config: dict, package: str | None, package_root: str | None, warnings: list | None = None) -> str:
    """The Installer script for a job's to: / actions:; warnings are appended to ``warnings``."""
    w = ScriptWriter(package, package_root)
    w.emit(f"; written by buildhdf for {package or 'a package'} (to:/actions:)")
    if config.get("to"):  # the drawer shortcut, then any actions
        w.drawers_to(str(config["to"]))
    for i, action in enumerate(config.get("actions") or [], 1):
        if not isinstance(action, dict) or not action:
            raise ActionError(f"action {i}: expected a mapping like {{copy: x, to: y}}")
        kind = next(iter(action))
        if kind not in ACTION_KEYS:
            raise ActionError(f"action {i}: unknown action {kind!r} (one of {', '.join(ACTION_KEYS)})")
        try:
            getattr(w, kind)(action)
        except KeyError as e:
            raise ActionError(f"action {i} ({kind}): missing {e}") from None
    if warnings is not None:
        warnings.extend(w.warnings)
    return "\n".join(w.lines) + "\n"
