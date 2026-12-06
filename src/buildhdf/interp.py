"""The Installer script interpreter.

Built-in statements are registered with :func:`builtin` and receive the
interpreter and the *unevaluated* argument nodes, so control forms and tags
decide for themselves what to evaluate.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Callable

from . import parser as P
from .answers import Answers, Question
from .errors import (
    ERR_BADPARM,
    ERR_DOS,
    ERR_SCRIPT,
    ParseError,
    ScriptAbort,
    ScriptError,
    ScriptExit,
)
from .rawdofmt import FormatArgsMissing, rawdofmt
from .values import Tag, show, to_int, to_str, truth

log = logging.getLogger("buildhdf")

INSTALLER_VERSION = (44 << 16) | 10

BUILTINS: dict[str, Callable] = {}

# Statements known to the language but not implemented in this stage.
PENDING: set[str] = set()


def builtin(*names):
    def deco(fn):
        for n in names:
            BUILTINS[n] = fn
        return fn

    return deco


@dataclass
class Procedure:
    name: str
    params: list[str]
    body: list

    @classmethod
    def from_node(cls, node: P.List) -> "Procedure":
        items = node.items[2:]
        params = []
        while items and isinstance(items[0], P.Sym):
            params.append(items[0].key)
            items = items[1:]
        return cls(node.items[1].key, params, items)


@dataclass
class Args:
    """Evaluated arguments of a statement, split into positional values and tags."""

    pos: list
    tags: dict[str, list[Tag]] = field(default_factory=dict)
    order: list[Tag] = field(default_factory=list)  # all tags in script order

    def has(self, name: str) -> bool:
        return name in self.tags

    def tag(self, name: str) -> Tag | None:
        lst = self.tags.get(name)
        return lst[-1] if lst else None

    def all(self, name: str) -> list[Tag]:
        return self.tags.get(name, [])

    def text(self, name: str, default: str = "") -> str:
        t = self.tag(name)
        if t is None:
            return default
        return "".join(to_str(v) for v in t.values)

    def value(self, name: str, index: int = 0, default=None):
        t = self.tag(name)
        if t is None or len(t.values) <= index:
            return default
        return t.values[index]


@dataclass
class Result:
    status: str  # "ok", "exit", "abort", "error"
    message: str = ""
    code: int = 0


class Interpreter:
    def __init__(
        self,
        nodes: list,
        *,
        answers: Answers | None = None,
        app_name: str = "",
        user_level: int | None = None,
        pretend: bool | None = None,
        language: str | None = None,
        strict: bool = False,
        icon: str = "",
        script_name: str = "",
        vfs=None,
        cwd: str | None = None,
        external_runner=None,
    ):
        self.nodes = nodes
        self.answers = answers or Answers()
        settings = self.answers.settings
        self.settings = settings
        self.system = dict(self.answers.system)
        self.vfs = vfs
        self.external_runner = external_runner
        icon = icon or str(settings.get("icon", ""))
        app_name = app_name or str(settings.get("app-name", ""))
        if cwd is None:
            cwd = str(settings.get("cwd", ""))
            if not cwd and ":" in icon:
                from .builtins_core import pathonly

                cwd = pathonly(icon)  # the script's drawer, as InstallerLG does
        self.cwd = cwd
        self.script_name = script_name
        self.vars: dict[str, object] = {}
        self.procs = {k: Procedure.from_node(n) for k, n in P.find_procedures(nodes).items()}
        self.has_welcome = P.contains_call(nodes, "welcome")
        self.onerror: list | None = None
        self.global_opts: set[str] = {"fail"}
        self.questions: list[Question] = []
        self.events: list[tuple[str, str]] = []
        self.call_depth = 0
        self.line = 0
        self._asked: dict[tuple, int] = {}  # repeated identical questions (loop guard)
        self.residents: dict[str, str] = {}  # Resident command name -> file
        self.local_vars: dict[str, str] = {}  # Shell local variables (Set/Get)
        self.dos_scripts: list = []  # AmigaDOS scripts running, outermost first (Execute nests)

        if user_level is None:
            user_level = int(settings.get("user-level", 0))
        if pretend is None:
            pretend = bool(settings.get("pretend", False))
        if language is None:
            language = str(settings.get("language", "english"))
        self._init_vars(app_name, user_level, pretend, language, strict, icon)

    # ------------------------------------------------------------------ setup

    def _init_vars(self, app_name, user_level, pretend, language, strict, icon):
        v = self.vars
        v["true"] = 1
        v["false"] = 0
        v["@app-name"] = app_name or "DemoApp"
        v["@default-dest"] = "Work:"
        v["@language"] = language
        v["@pretend"] = 1 if pretend else 0
        v["@user-level"] = user_level
        v["@icon"] = icon
        v["@execute-dir"] = ""
        v["@ioerr"] = 0
        v["@error-msg"] = ""
        v["@special-msg"] = ""
        v["@each-name"] = ""
        v["@each-type"] = 0
        v["@abort-button"] = "Abort Install"
        v["@installer-version"] = INSTALLER_VERSION
        v["@strict"] = 1 if strict else 0
        for name, text in HELP_TEXTS.items():
            v[f"@{name}-help"] = text

    @property
    def strict(self) -> bool:
        return truth(self.vars.get("@strict"))

    @property
    def user_level(self) -> int:
        return to_int(self.vars.get("@user-level"))

    @property
    def pretend(self) -> bool:
        return truth(self.vars.get("@pretend"))

    # ---------------------------------------------------------------- running

    def run(self) -> Result:
        try:
            if not self.has_welcome:
                self.emit("welcome", "")
            self.run_block(self.nodes)
            self.emit("exit", f"installed to {to_str(self.vars.get('@default-dest'))}")
            return Result("ok")
        except ScriptExit as e:
            if not e.quiet:
                self.emit("exit", e.msg)
            return Result("exit", e.msg)
        except ScriptError as e:
            msg = e.msg
            special = to_str(self.vars.get("@special-msg"))
            if special:
                msg = f"{special} ({msg})"
            self.emit("error", f"line {e.line}: {msg}" if e.line else msg)
            self._run_onerror()
            status = "abort" if isinstance(e, ScriptAbort) else "error"
            return Result(status, msg, e.code)

    def _run_onerror(self):
        handler, self.onerror = self.onerror, None  # never re-enter
        if handler:
            try:
                self.run_block(handler)
            except (ScriptError, ScriptExit) as e:
                self.emit("error", f"error in onerror handler: {e}")

    def run_block(self, nodes) -> object:
        """Run statements in order and return the value of the last one."""
        result = 0
        for node in nodes:
            result = self.ev(node)
            if isinstance(result, Tag) and result.name in ("optional", "delopts"):
                self.global_opts = self.apply_opts(self.global_opts, [result])
        return result

    # ------------------------------------------------------------- evaluation

    def ev(self, node):
        if isinstance(node, P.Int):
            return node.value
        if isinstance(node, P.Str):
            return node.value
        if isinstance(node, P.Sym):
            return self.lookup(node)
        if isinstance(node, P.List):
            return self.ev_form(node)
        raise TypeError(node)

    def lookup(self, sym: P.Sym):
        key = sym.key
        if key in self.vars:
            return self.vars[key]
        if self.strict:
            raise ScriptError(ERR_SCRIPT, f"undefined variable '{sym.name}'", sym.line)
        return None

    def ev_form(self, node: P.List):
        items = node.items
        if not items:
            return 0
        if node.line:
            self.line = node.line
        head = items[0]
        if isinstance(head, P.List):
            return self.run_block(items)
        if isinstance(head, P.Str):
            return self.format(head.value, items[1:], node.line)
        if isinstance(head, P.Sym):
            key = head.key
            fn = BUILTINS.get(key)
            if fn is not None:
                try:
                    return fn(self, items[1:])
                except ScriptError as e:
                    if e.line is None:
                        e.line = node.line
                    raise
            proc = self.procs.get(key)
            if proc is not None:
                return self.call_procedure(proc, items[1:])
            value = self.vars.get(key)
            if isinstance(value, str):
                return self.format(value, items[1:], node.line)
            if key in PENDING:
                raise ScriptError(ERR_SCRIPT, f"'{head.name}' is not implemented yet", node.line)
            raise ScriptError(ERR_SCRIPT, f"unknown function '{head.name}'", node.line)
        raise ScriptError(ERR_SCRIPT, f"cannot call {show(self.ev(head))}", node.line)

    def format(self, fmt: str, arg_nodes, line=None) -> str:
        values = [v for v in (self.ev(n) for n in arg_nodes) if not isinstance(v, Tag)]
        try:
            return rawdofmt(fmt, values, strict=self.strict)
        except FormatArgsMissing:
            raise ScriptError(ERR_SCRIPT, f"too few arguments for format string {fmt!r}", line)

    def call_procedure(self, proc: Procedure, arg_nodes):
        values = [self.ev(n) for n in arg_nodes]
        for name, value in zip(proc.params, values):
            self.vars[name] = value
        self.call_depth += 1
        if self.call_depth > 500:
            raise ScriptError(ERR_SCRIPT, f"procedure recursion too deep in {proc.name}")
        try:
            return self.run_block(proc.body)
        finally:
            self.call_depth -= 1

    def args(self, nodes) -> Args:
        """Evaluate argument nodes and split tags from positional values."""
        out = Args([])
        for node in nodes:
            v = self.ev(node)
            if isinstance(v, Tag):
                out.tags.setdefault(v.name, []).append(v)
                out.order.append(v)
            else:
                out.pos.append(v)
        return out

    # ---------------------------------------------------------------- helpers

    def emit(self, kind: str, text: str):
        """Record a user-visible event (message, working, transcript, ...)."""
        self.events.append((kind, text))
        log.info("%s: %s", kind, text)

    def need(self, args: Args, n: int, name: str):
        if len(args.pos) < n:
            if self.strict:
                raise ScriptError(ERR_BADPARM, f"{name}: expected {n} argument(s)")
            args.pos.extend([None] * (n - len(args.pos)))

    @staticmethod
    def apply_opts(current: set[str], tags: list[Tag]) -> set[str]:
        """Apply (optional ...) / (delopts ...) tags to a copy/delete policy."""
        opts = set(current)
        exclusive = {"fail", "nofail", "oknodelete"}
        for tag in tags:
            names = {to_str(v).lower() for v in tag.values}
            if tag.name == "optional":
                if names & exclusive:
                    opts -= exclusive
                opts |= names
            else:
                opts -= names
        if not opts & exclusive:
            opts.add("fail")
        return opts

    def policy(self, args: Args) -> set[str]:
        tags = [t for t in args.all("optional") + args.all("delopts")]
        return self.apply_opts(self.global_opts, tags)

    def confirm_level(self, args: Args) -> int | None:
        """None if there is no (confirm); otherwise the user level that sees it."""
        t = args.tag("confirm")
        if t is None:
            return None
        if not t.values:
            return 2
        v = t.values[0]
        if isinstance(v, str):
            return {"novice": 0, "average": 1, "expert": 2}.get(v.lower(), 2)
        return to_int(v)

    # ------------------------------------------------------- filesystem

    def need_vfs(self):
        if self.vfs is None:
            raise ScriptError(ERR_SCRIPT, "no volumes configured (filesystem statements need a job file)")
        return self.vfs

    def dos_error(self, e) -> ScriptError:
        """Turn an AmigaFSError into a DOS script error (code 4) and set @ioerr."""
        self.vars["@ioerr"] = e.code
        return ScriptError(ERR_DOS, e.msg)

    def fs_write(self, path: str, data: bytes, **meta):
        self.need_vfs().write(path, data, self.cwd, **meta)

    def fs_mkdir(self, path: str, parents: bool = True) -> bool:
        return self.need_vfs().mkdir(path, self.cwd, parents=parents)

    def fs_unprotect_if_needed(self, path: str, force: bool) -> None:
        """Raise ERROR_DELETE_PROTECTED unless force, or clear the protection."""
        from .amigafs import AmigaFSError
        from .amigafs.backend import ERROR_DELETE_PROTECTED, FIBF_DELETE, FIBF_WRITE

        e = self.vfs.stat(path, self.cwd)
        if e is None or not e.protect & (FIBF_DELETE | FIBF_WRITE):
            return
        if not force:
            raise AmigaFSError(ERROR_DELETE_PROTECTED, f"{path} is delete-protected")
        self.vfs.set_meta(path, self.cwd, protect=e.protect & ~(FIBF_DELETE | FIBF_WRITE))

    def fs_delete(self, path: str, recursive: bool = False, force: bool = False):
        vfs = self.need_vfs()
        self.fs_unprotect_if_needed(path, force)
        vfs.delete(path, self.cwd, recursive=recursive)
        self.emit("action", f"delete {path}")

    def ask(self, q: Question):
        """Resolve a question from the answers file or its default."""
        q.line = self.line
        q.answer = q.default
        found = self.answers.find(q)
        if found is not None:
            q.answer, q.source = found, "answers"
        self.questions.append(q)
        # Unattended, a script that re-asks until it gets a different answer
        # ("Are all these settings correct?" defaulting to no) would loop forever.
        key = (q.function, q.prompt, repr(q.answer))
        self._asked[key] = self._asked.get(key, 0) + 1
        limit = int(self.settings.get("max-repeats", 100))
        if self._asked[key] > limit:
            raise ScriptAbort(
                f"{q.function} at line {q.line} was asked {limit} times with the same answer "
                f"{q.answer!r}; the script is probably waiting for a different one. "
                f"Add an answer: rule for: {q.prompt.strip()[:120]!r}"
            )
        log.info("%s%s: %s -> %r (%s)", q.function, "" if q.shown else " [not shown]", q.prompt.strip()[:70], q.answer, q.source)
        return q.answer


HELP_TEXTS = {
    "askoptions": "Select any number of the options shown.",
    "askchoice": "Select one of the options shown.",
    "asknumber": "Enter a number within the range shown.",
    "askstring": "Enter the text requested.",
    "askdisk": "Insert the requested disk.",
    "askfile": "Select a file.",
    "askdir": "Select a drawer.",
    "copylib": "A newer version of the file is installed only if it is newer than the current one.",
    "copyfiles": "The files shown are copied to the destination.",
    "makedir": "A new drawer is created.",
    "startup": "Commands are added to S:User-Startup.",
}


def load_script(path) -> list:
    with open(path, "rb") as f:
        return P.parse_bytes(f.read())


__all__ = [
    "Interpreter",
    "Result",
    "Args",
    "builtin",
    "BUILTINS",
    "PENDING",
    "ParseError",
    "load_script",
]

# register the built-in statements
from . import builtins_core as _core  # noqa: E402,F401
from . import builtins_ask as _ask  # noqa: E402,F401
from . import builtins_fs as _fs  # noqa: E402,F401
