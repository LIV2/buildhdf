"""List the questions an Installer script can ask, without running it.

A static read of the parse tree:

1. Constant ``(set …)`` statements are evaluated in script order: strings, numbers,
   ``cat``, ``tackon``, format strings, ``if`` with a known condition. Only the
   branches whose condition can be decided are followed, typically
   ``(if (= @language "deutsch") …)``, so the strings of the chosen language win.
   Variables that only get a value at runtime stay unknown.
2. Every ask function (askbool, askchoice, askoptions, askstring, asknumber,
   askdir, askfile, askdisk) is reported with its line, the procedure it is in, and
   its prompt, help, choices and default, evaluated as far as possible. Unknown
   parts are shown as ``<name>``.

Nothing is executed, so no volumes or system are needed. Which questions a real run
asks, and how often, depends on the answers and the machine: this is the list
of everything the script *can* ask.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from . import parser as P
from .interp import HELP_TEXTS, INSTALLER_VERSION
from .rawdofmt import rawdofmt

ASK_FUNCTIONS = ("askbool", "askchoice", "askoptions", "askstring", "asknumber", "askdir", "askfile", "askdisk")
TYPE_DEFAULTS = {"askbool": 0, "askchoice": 0, "askoptions": -1, "askstring": "", "asknumber": 0,
                 "askdir": "", "askfile": "", "askdisk": None, "startup": 1}
# yes/no questions; startup's prompt is the confirmation of its S:User-Startup change (expert mode)
BOOL_FUNCTIONS = ("askbool", "startup")


class Unknown:
    """A value only known at runtime; ``text`` is how it is shown."""

    def __init__(self, text: str):
        self.text = text

    def __repr__(self):
        return f"<{self.text}>"


def unparse(node) -> str:
    if isinstance(node, P.Int):
        return str(node.value)
    if isinstance(node, P.Str):
        return '"' + node.value.replace("\n", "\\n") + '"'
    if isinstance(node, P.Sym):
        return node.name
    return "(" + " ".join(unparse(i) for i in node.items) + ")"


def show(v) -> str:
    if isinstance(v, Unknown):
        return f"<{v.text}>"
    return str(v)


@dataclass
class FoundQuestion:
    function: str
    line: int
    procedure: str | None
    prompt: str
    help: str
    choices: list
    default: object
    default_source: str  # "script" or "type default"
    extra: dict = field(default_factory=dict)

    @property
    def default_text(self) -> str:
        d = self.default
        if self.function == "askoptions" and isinstance(d, int) and self.choices:
            if d == -1:
                return "-1 (all)"
            on = [c for i, c in enumerate(self.choices) if c and d & (1 << i)]
            return f"{d} ({', '.join(on) if on else 'none'})"
        if self.function == "askchoice" and isinstance(d, int) and 0 <= d < len(self.choices):
            return f"{d} ({self.choices[d]})"
        if self.function in BOOL_FUNCTIONS and isinstance(d, int):
            labels = self.choices or ["Yes", "No"]
            return f"{d} ({labels[0] if d else labels[1] if len(labels) > 1 else 'No'})"
        return show(d)


class Scanner:
    def __init__(self, nodes, language: str = "english", user_level: int = 2):
        self.nodes = nodes
        self.vars: dict[str, object] = {
            "@language": language,
            "@user-level": user_level,
            "@default-dest": "Work:",
            "@pretend": 0,
            "@installer-version": INSTALLER_VERSION,
            "true": 1,
            "false": 0,
        }
        for name, text in HELP_TEXTS.items():
            self.vars[f"@{name}-help"] = text
        self.questions: list[FoundQuestion] = []
        self.assigned: dict[str, set] = {}
        self.runtime: set[str] = set()
        self.language_vars = {"@language"}  # and variables set from it or from $Language

    # --------------------------------------------------------- evaluation

    def ev(self, node):
        if isinstance(node, (P.Int, P.Str)):
            return node.value
        if isinstance(node, P.Sym):
            if node.key in self.runtime:
                return Unknown(node.name)
            return self.vars.get(node.key, Unknown(node.name))
        if not node.items:
            return 0
        head = node.items[0]
        args = node.items[1:]
        if isinstance(head, P.List):
            v = 0
            for item in node.items:
                v = self.ev(item)
            return v
        if isinstance(head, P.Str):
            return self.fmt(head.value, args)
        if not isinstance(head, P.Sym):
            return Unknown(unparse(node))
        key = head.key
        held = self.vars.get(key)
        if isinstance(held, str) and key not in ASK_FUNCTIONS:
            return self.fmt(held, args)  # a variable holding a format string
        if key == "cat":
            parts = [self.ev(a) for a in args if not self._is_tag(a)]
            return "".join(show(p) for p in parts)
        if key == "tackon" and len(args) >= 2:
            a, b = self.ev(args[0]), self.ev(args[1])
            if isinstance(a, Unknown) or isinstance(b, Unknown):
                return Unknown(unparse(node))
            from .builtins_core import tackon

            return tackon(str(a), str(b))
        if key == "if" and args:
            cond = self.cond(args[0])
            if cond is None:
                return Unknown(unparse(node))
            if cond:
                return self.ev(args[1]) if len(args) > 1 else 0
            return self.ev(args[2]) if len(args) > 2 else 0
        if key == "select" and args:
            n = self.ev(args[0])
            if isinstance(n, int) and 0 <= n < len(args) - 1:
                return self.ev(args[n + 1])
            return Unknown(unparse(node))
        if key in ("+", "-", "*", "/", "bitor", "bitand") and args:
            vals = [self.ev(a) for a in args]
            if all(isinstance(v, int) for v in vals):
                import functools
                import operator

                op = {"+": operator.add, "-": operator.sub, "*": operator.mul, "/": lambda a, b: int(a / b) if b else 0,
                      "bitor": operator.or_, "bitand": operator.and_}[key]
                return functools.reduce(op, vals) if len(vals) > 1 else (-vals[0] if key == "-" else vals[0])
        return Unknown(unparse(node))

    def fmt(self, fmt: str, args) -> str:
        vals = [self.ev(a) for a in args if not self._is_tag(a)]
        shown = [f"<{v.text}>" if isinstance(v, Unknown) else v for v in vals]
        # unknown numbers: format them as strings so the placeholder shows
        fmt2 = re.sub(r"%(-?\d*)l?[dux]", lambda m: f"%{m.group(1)}s", fmt) if any(
            isinstance(v, Unknown) for v in vals) else fmt
        try:
            return rawdofmt(fmt2, shown)
        except Exception:
            return fmt

    def cond(self, node):
        """True/False if decidable, else None."""
        v = self.ev(node)
        if isinstance(node, P.List) and node.items and isinstance(node.items[0], P.Sym):
            k = node.items[0].key
            if k in ("=", "<>") and len(node.items) == 3:
                a, b = self.ev(node.items[1]), self.ev(node.items[2])
                if isinstance(a, Unknown) or isinstance(b, Unknown):
                    return None
                same = str(a).lower() == str(b).lower() if isinstance(a, str) or isinstance(b, str) else a == b
                return same if k == "=" else not same
            if k in ("and", "or", "not"):
                sub = [self.cond(x) for x in node.items[1:]]
                if k == "not":
                    return None if sub[0] is None else not sub[0]
                if k == "and":
                    if any(s is False for s in sub):
                        return False
                    return None if any(s is None for s in sub) else True
                if any(s is True for s in sub):
                    return True
                return None if any(s is None for s in sub) else False
        if isinstance(v, Unknown):
            return None
        if isinstance(v, str):
            return v != ""
        return bool(v)

    @staticmethod
    def _is_tag(node) -> bool:
        return isinstance(node, P.List) and node.items and isinstance(node.items[0], P.Sym) and node.items[0].key in (
            "prompt", "help", "choices", "default", "dest", "newname", "range", "all", "disk", "newpath", "assigns")

    # ----------------------------------------------- pass 0: assignment census

    def _language_only(self, node) -> bool:
        """A condition that depends on nothing but @language (and constants)."""
        if isinstance(node, P.Sym):
            return node.key in self.language_vars
        if isinstance(node, P.List):
            return any(self._language_only(i) for i in node.items) and all(
                not isinstance(i, P.Sym) or i.key in self.language_vars or i.key in ("=", "<>", "or", "and", "not")
                for i in node.items)
        return False

    @staticmethod
    def _is_language(node) -> bool:
        """@language, or (getenv "Language"): the Locale prefs' language."""
        if isinstance(node, P.Sym):
            return node.key == "@language"
        return (isinstance(node, P.List) and len(node.items) == 2 and isinstance(node.items[0], P.Sym)
                and node.items[0].key == "getenv" and isinstance(node.items[1], P.Str)
                and node.items[1].value.lower() == "language")

    def find_language_vars(self, nodes, depth=0):
        """Variables that hold the language, such as (set #language (getenv "Language")):
        their (if (= #language "deutsch") ...) blocks are language blocks too."""
        for node in nodes:
            if not isinstance(node, P.List) or not node.items or depth > 80:
                continue
            head, args = node.items[0], node.items[1:]
            if isinstance(head, P.Sym) and head.key == "set":
                for i in range(0, len(args) - 1, 2):
                    if isinstance(args[i], P.Sym) and self._is_language(args[i + 1]):
                        self.language_vars.add(args[i].key)
                        self.vars[args[i].key] = self.vars["@language"]
            self.find_language_vars(node.items, depth + 1)

    def census(self, nodes, depth=0, language=False):
        """Record every assignment, following all branches except the @language
        ones that don't match. A variable assigned different expressions (FALSE
        here, TRUE there) is a runtime value: unknown during the scan. In the
        matching language block an assignment replaces the ones before it (the
        English text set first, then (if (= #language "deutsch") (set ...))).
        The language variables are never runtime values: a script that also sets
        @language from an askchoice, for a language it has no strings for (P96),
        still has the scanned language's strings, not every block's in turn."""
        for node in nodes:
            if not isinstance(node, P.List) or not node.items or depth > 80:
                continue
            head = node.items[0]
            args = node.items[1:]
            if isinstance(head, P.Sym) and head.key == "if" and args and self._language_only(args[0]):
                c = self.cond(args[0])
                self.census(args[1:2] if c else args[2:3], depth + 1, language=True)
                continue
            if isinstance(head, P.Sym) and head.key in ("set", "symbolset"):
                for i in range(0, len(args) - 1, 2):
                    if isinstance(args[i], P.Sym):
                        expr = unparse(args[i + 1])
                        if language:
                            self.assigned[args[i].key] = {expr}
                        else:
                            self.assigned.setdefault(args[i].key, set()).add(expr)
            self.census(node.items, depth + 1, language)
        if depth == 0:
            self.runtime = {k for k, exprs in self.assigned.items()
                            if len(exprs) > 1 and k not in self.language_vars}

    # ----------------------------------------------------- pass 1: strings

    def collect_vars(self, nodes, depth=0):
        for node in nodes:
            self._collect(node, depth)

    def _collect(self, node, depth):
        if not isinstance(node, P.List) or not node.items or depth > 60:
            return
        head = node.items[0]
        if isinstance(head, P.List):
            self.collect_vars(node.items, depth + 1)
            return
        if not isinstance(head, P.Sym):
            return
        key = head.key
        args = node.items[1:]
        if key == "set":
            for i in range(0, len(args) - 1, 2):
                if isinstance(args[i], P.Sym):
                    name = args[i].key
                    value = self.ev(args[i + 1])
                    # constants win: prompt texts are set once, and a runtime value
                    # only fills a name that has no constant yet
                    if not isinstance(value, Unknown) or name not in self.vars:
                        self.vars[name] = value
                self._collect(args[i + 1], depth + 1)
            return
        if key == "if" and args:
            c = self.cond(args[0])
            branches = args[1:3]
            if c is True:
                branches = args[1:2]
            elif c is False:
                branches = args[2:3]
            for b in branches:
                self._collect(b, depth + 1)
            return
        if key == "procedure":
            body = args[1:]
            while body and isinstance(body[0], P.Sym):
                body = body[1:]
            self.collect_vars(body, depth + 1)
            return
        for a in args:
            self._collect(a, depth + 1)

    # -------------------------------------------------- pass 2: questions

    def find_questions(self, nodes, procedure=None, depth=0):
        for node in nodes:
            self._find(node, procedure, depth)

    def _find(self, node, procedure, depth):
        if not isinstance(node, P.List) or not node.items or depth > 80:
            return
        head = node.items[0]
        args = node.items[1:]
        if isinstance(head, P.Sym):
            key = head.key
            if key == "procedure" and args and isinstance(args[0], P.Sym):
                body = args[1:]
                while body and isinstance(body[0], P.Sym):
                    body = body[1:]
                self.find_questions(body, args[0].name, depth + 1)
                return
            if key == "if" and args:
                c = self.cond(args[0])
                if c is True:
                    for b in args[1:2]:
                        self._find(b, procedure, depth + 1)
                    self._find(args[0], procedure, depth + 1)
                    return
                if c is False:
                    for b in args[2:3]:
                        self._find(b, procedure, depth + 1)
                    self._find(args[0], procedure, depth + 1)
                    return
            if key in ASK_FUNCTIONS or (key == "startup" and "prompt" in self._tags(args)):
                self.questions.append(self._question(key, node, procedure))
        for item in node.items:
            self._find(item, procedure, depth + 1)

    def _tags(self, args) -> dict[str, list]:
        """Tag forms among the arguments, including dynamic ones: (if c (prompt a) (prompt b))."""
        tags: dict[str, list] = {}
        for a in args:
            if not (isinstance(a, P.List) and a.items and isinstance(a.items[0], P.Sym)):
                continue
            k = a.items[0].key
            if k == "if" and len(a.items) >= 3:
                c = self.cond(a.items[1])
                picks = a.items[2:3] if c is not False else []
                if c is not True:
                    picks += a.items[3:4]
                for sub in self._tags(picks).items():
                    tags.setdefault(sub[0], sub[1])
                continue
            tags.setdefault(k, a.items[1:])
        return tags

    def _question(self, function, node, procedure) -> FoundQuestion:
        tags = self._tags(node.items[1:])

        def text(name):
            return "".join(show(self.ev(n)) for n in tags.get(name, []))

        choices = [show(self.ev(n)) for n in tags.get("choices", [])]
        if "default" in tags and tags["default"]:
            default = self.ev(tags["default"][0])
            source = "script"
        else:
            default = TYPE_DEFAULTS.get(function)
            source = "type default"
        extra = {}
        if function == "askdisk":
            extra["volume"] = text("dest")
            if "newname" in tags:
                extra["assign"] = text("newname")
        if function == "startup":
            default, source = 1, "script"  # the Installer's Proceed
            extra["section"] = show(self.ev(node.items[1])) if len(node.items) > 1 and not self._is_tag(node.items[1]) else "<@app-name>"
            extra["command"] = text("command").strip()
        if function == "asknumber" and "range" in tags:
            extra["range"] = [show(self.ev(n)) for n in tags["range"]]
        for flag in ("newpath", "disk", "assigns"):
            if flag in tags:
                extra[flag] = True
        return FoundQuestion(function, node.line, procedure, text("prompt"), text("help"), choices,
                             default, source, extra)

    def run(self) -> list[FoundQuestion]:
        self.find_language_vars(self.nodes)
        self.census(self.nodes)
        self.collect_vars(self.nodes)
        self.find_questions(self.nodes)
        return self.questions


def scan(nodes, language: str = "english") -> list[FoundQuestion]:
    return Scanner(nodes, language).run()


# ------------------------------------------------------------- output

def _first_line(prompt: str) -> str:
    for line in prompt.splitlines():
        if line.strip():
            return line.strip()
    return ""


def prompt_regex(prompt: str, maxlen: int = 50) -> str:
    """A regex for an answer rule: the start of the prompt up to the first unknown part."""
    first = _first_line(prompt).split("<", 1)[0].strip()
    words = first[:maxlen].rsplit(" ", 1)[0] if len(first) > maxlen else first
    return re.escape(words).replace("\\ ", " ")


def format_text(questions: list[FoundQuestion]) -> str:
    out = []
    for q in questions:
        where = f"line {q.line}" + (f", in {q.procedure}" if q.procedure else "")
        out.append(f"{q.function} ({where})")
        out.append(f"  prompt : {q.prompt.strip()!r}" if q.prompt else "  prompt : (none)")
        if q.choices:
            out.append(f"  choices: {q.choices}")
        for k, v in q.extra.items():
            out.append(f"  {k:7s}: {v}")
        if q.function != "askdisk":
            out.append(f"  default: {q.default_text}" + (" [no (default) given]" if q.default_source != "script" else ""))
        out.append("")
    return "\n".join(out)


def format_yaml(questions: list[FoundQuestion]) -> str:
    """An answer: list to paste into a job file, with every default filled in."""
    import yaml

    lines = ["# Generated by: buildhdf questions --yaml",
             "# Every answer below is the script's own default; change what you need.",
             "answer:"]
    for q in questions:
        if q.function == "askdisk":
            lines.append(f"  # line {q.line}: askdisk needs volume {q.extra.get('volume')!r}"
                         " (mount it as a volume in the job)")
            continue
        value = q.default
        runtime = isinstance(value, Unknown)
        if runtime:
            value = f"<{value.text}>"
        if q.function == "askoptions" and isinstance(value, int) and q.choices:
            value = [c for i, c in enumerate(q.choices) if c and (value == -1 or value & (1 << i))]
        elif q.function == "askchoice" and isinstance(value, int) and 0 <= value < len(q.choices):
            value = q.choices[value]
        elif q.function in BOOL_FUNCTIONS and isinstance(value, int):
            value = bool(value)
        rule = {"function": q.function, "prompt": prompt_regex(q.prompt), "value": value}
        where = f"line {q.line}" + (f", {q.procedure}" if q.procedure else "")
        lines.append(f"  # {where}: {_first_line(q.prompt)[:90]}")
        if q.choices:
            lines.append(f"  # choices: {', '.join(c for c in q.choices if c)}")
        dumped = yaml.safe_dump([rule], allow_unicode=True, sort_keys=False, width=200).rstrip()
        if runtime:
            # the default is computed while the script runs: keep it unless told otherwise
            lines.append(f"  # default computed at runtime ({value}); uncomment to answer it yourself:")
            lines += ["  # " + line for line in dumped.splitlines()]
        else:
            lines += ["  " + line for line in dumped.splitlines()]
    return "\n".join(lines) + "\n"
