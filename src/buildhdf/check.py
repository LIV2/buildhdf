"""``buildhdf check`` and ``buildhdf options``: what a build would do, without
writing anything.

``check`` loads the build with its includes and reports, before a long build finds
them halfway through:

* option values an include doesn't allow (its declared ``choices:``),
* options no step uses (a typo),
* the step plan: each step, run or skipped, and the ``when:`` that skips it,
* ``fail:`` steps that would stop the build,
* media (``{media}/...``) and host files that aren't there,
* URLs that don't answer (with ``--offline``: the ones not in the download cache).

``options`` lists the options a build's includes offer, with their defaults,
choices and help; ``--yaml`` prints them as the commented ``options:`` block of a
build file.
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import re
import textwrap
import urllib.error
import urllib.request

import yaml

from . import machine
from .build import STEP_DIR, STEP_WHEN, Build
from .config import ConfigError
from .search import MediaError, include_label

URL_TIMEOUT = 10


def _flow(value) -> str:
    return yaml.safe_dump(value, default_flow_style=True, width=1000, sort_keys=False).strip().removesuffix("...").strip()


def scalar(value) -> str:
    """A value as YAML writes it in a build file: plain when that reads back the
    same, else in double quotes ("C:", "")."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, list):
        return "[" + ", ".join(scalar(v) for v in value) + "]"
    text = str(value)
    try:
        plain = text and yaml.safe_load(f"k: {text}") == {"k": text} and not text.startswith(tuple("\"'{[*&!%@`|>#"))
    except yaml.YAMLError:
        plain = False
    return text if plain and ":" not in text else json.dumps(text)  # Amiga paths quoted, as people write them


# ------------------------------------------------------------------ check


class Report:
    def __init__(self):
        self.lines: list[str] = []
        self.problems: list[str] = []
        self.warnings: list[str] = []


def _local(path: str) -> bool:
    """A host path, not an Amiga one (Vol:file) or a URL."""
    from .fetch import is_url

    return not is_url(path) and not (":" in path and not os.path.isabs(path))


def _step_files(cfg: dict, base: str, step: dict, urls: dict, missing: list):
    """The host files and URLs a step's volumes and packages use."""
    from .fetch import is_url

    vols = [v for v in cfg.get("volume", []) if isinstance(v, dict) and not v.get("write")]
    bases = step.get("base")
    vols += bases if isinstance(bases, list) else [bases] if isinstance(bases, dict) else []
    for vol in vols:
        for key in ("host", "iso", "image", "url"):
            value = vol.get(key)
            if not isinstance(value, str) or not value:
                continue
            if key == "url" and is_url(value):
                urls.setdefault(value, [])
            elif _local(value):
                path = os.path.join(base, os.path.expanduser(value))
                if not os.path.exists(path):
                    missing.append(path)


def _url_status(url: str) -> str | None:
    """None if ``url`` answers, else why not."""
    headers = {"User-Agent": "buildhdf/0.1"}
    last = None
    for method, extra in (("HEAD", {}), ("GET", {"Range": "bytes=0-0"})):
        req = urllib.request.Request(url, method=method, headers={**headers, **extra})
        try:
            with urllib.request.urlopen(req, timeout=URL_TIMEOUT):
                return None
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code}"
            if e.code not in (400, 403, 405, 501):  # a server that refuses HEAD: try a GET
                return last
        except (urllib.error.URLError, OSError, ValueError) as e:
            return str(getattr(e, "reason", e))
    return last


def check_build(path: str, offline: bool = False, extra_steps=()) -> Report:
    """Everything ``buildhdf check`` reports about the build file ``path``."""
    from .fetch import cached_path

    rep = Report()
    b = Build.load(path, validate=False)
    m = b.machine()
    rep.lines.append(f"{path}: {m['model']} ({m['chiprev']}), {m['cpu']}"
                     + (f" with FPU {m['fpu']}" if m["fpu"].lower() not in machine.NO_FPU else "")
                     + (", MMU" if m["mmu"] == "true" else "") + f", Kickstart {m['kickstart']}")
    rep.problems += b.option_problems()
    rep.warnings += [f"options: {n} is not used by any step (a typo?)" for n in b.unused_options()]

    steps = b.config.get("step") or []
    total = len(steps)
    width = max((len(b.step_name(s, i)) for i, s in enumerate(steps, 1)), default=0)
    urls: dict = {}
    stopped = False
    rep.lines.append("steps:")
    for i, step in enumerate(steps, 1):
        name = b.step_name(step, i)
        label = f"  [{i}/{total}] {name:<{width}}  "
        try:
            sm = b.machine(step)
            name = machine.substitute(name, sm)
            whens = list(step.get(STEP_WHEN, [])) + ([step["when"]] if "when" in step else [])
            failing = [w for w in whens if not machine.check(w, sm, f"step {i}: when")]
            if failing:
                rep.lines.append(label + f"skipped: when {_flow(failing[0])}")
                continue
            if "fail" in step:
                msg = machine.substitute(str(step["fail"]), sm)
                rep.lines.append(label + "stops the build")
                if not stopped:
                    rep.lines.append("    (the build stops here; the steps below are checked all the same)")
                    stopped = True
                rep.problems.append(f"step {i} ({name}): {msg}")
                continue
            run = b._option_paths({k: v for k, v in step.items() if k not in ("when", STEP_WHEN)})
            run = machine.apply(run, sm, f"step {i}", skip=("system", "options", STEP_DIR))
            missing: list = []
            if "base" in run:
                _step_files({}, run.get(STEP_DIR, b.base_dir), run, urls, missing)
            else:
                cfg, base = b._step_config(run)
                _step_files(cfg, base, run, urls, missing)
            for f in missing:
                rep.problems.append(f"step {i} ({name}): {f}: not found")
            rep.lines.append(label + "runs")
        except MediaError as e:
            rep.lines.append(label + "runs")
            rep.problems.append(f"step {i} ({name}): {e}")
        except (ConfigError, ValueError, OSError) as e:
            rep.lines.append(label + "can't start")
            rep.problems.append(f"step {i} ({name}): {e}")
        for url in urls:
            urls[url] = urls[url] or [i]  # the first step that downloads it

    for vol in b.config.get("volume") or []:
        missing = []
        try:
            _step_files({"volume": [b._absolute(vol)]}, b.base_dir, {}, urls, missing)
        except MediaError as e:
            missing = [str(e)]
        rep.problems += [f"volume: {f}" + ("" if f.startswith("{media}") else ": not found") for f in missing]

    if urls:
        if offline:
            uncached = [u for u in urls if not os.path.isfile(cached_path(u))]
            rep.lines.append(f"downloads: {len(urls)}, {len(urls) - len(uncached)} in the cache (not checked: --offline)")
            rep.warnings += [f"{u}: not in the download cache, so the build needs the network" for u in uncached]
        else:
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                status = dict(zip(urls, pool.map(_url_status, urls)))
            bad = {u: s for u, s in status.items() if s}
            rep.lines.append(f"downloads: {len(urls)}, " + (f"{len(bad)} not answering" if bad else "all answer"))
            for u, s in bad.items():
                cached = " (a copy is in the download cache)" if os.path.isfile(cached_path(u)) else ""
                where = f"step {urls[u][0]}: " if urls[u] else ""
                rep.problems.append(f"{where}{u}: {s}{cached}")
    return rep


# ------------------------------------------------------------------ options


def load_for_options(args: list[str]) -> Build:
    """The build a list of arguments names: a build file and/or include names,
    which are added to its steps (or make up a build of their own)."""
    from . import config

    build_file = None
    names = []
    for a in args:
        if os.path.isfile(a):
            data = config.load(a)
            if isinstance(data, dict) and not set(data) <= {"step", "system", "options"}:  # not an include
                if build_file:
                    raise ConfigError(f"{a}: give one build file")
                build_file = a
                continue
            a = os.path.abspath(a)
        names.append(a)
    if build_file:
        cfg = config.load(build_file)
        base = os.path.dirname(os.path.abspath(build_file))
    else:
        cfg, base = {}, os.getcwd()
    cfg["step"] = list(cfg.get("step") or []) + [{"include": n} for n in names]
    return Build(cfg, base, validate=False)


def options_text(b: Build) -> str:
    decls = b.option_declarations()
    options = b.config.get("options") or {}
    out = []
    for name, d in decls.items():
        value = options.get(name, d["default"])
        own = name in b.build_options
        head = f"{name}: {scalar(value)}"
        if own and not machine.option_allows([d["default"]], value):
            head += f"   (the build's; default {scalar(d['default'])})"
        elif own:
            head += "   (the build's)"
        out.append(head + "   [" + ", ".join(include_label(f) for f in d["files"]) + "]")
        if d["help"]:
            out.append(f"    {d['help']}")
        if d["choices"] is not None and not _bool_choices(d["choices"]):
            out.append("    choices: " + ", ".join(scalar(c) for c in d["choices"]))
    for name in b.build_options:
        if name not in decls:
            out.append(f"{name}: {scalar(b.build_options[name])}   (the build's own; no include offers it)")
    return "\n".join(out) + ("\n" if out else "")


def _bool_choices(choices) -> bool:
    return {machine._text(c).lower() for c in choices} == {"true", "false"}


def _choices_text(choices) -> str:
    words = [scalar(c) for c in choices]
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " or " + words[-1]


def _comment(d) -> str:
    """An option's help, with its choices when the help doesn't name them all."""
    text = d["help"]
    if d["choices"] is not None and not _bool_choices(d["choices"]):
        if not all(re.search(rf"(?<![\w-]){re.escape(scalar(c))}(?![\w-])", text) for c in d["choices"]):
            text = (text + " " if text else "") + f"({_choices_text(d['choices'])})"
    return text


def options_yaml(b: Build, column: int = 34, width: int = 100) -> str:
    """The options: block of a build file: the build's own values, and every other
    option its includes offer commented out with its default, each with its help,
    wrapped at ``width``."""
    decls = b.option_declarations()
    out = ["options:".ljust(column) + "# choices the includes offer"]

    def lines(text, comment):
        start = text.ljust(column) if len(text) < column else text + "  "
        if not comment:
            return [text]
        wrap = dict(break_on_hyphens=False, break_long_words=False)
        first, *rest = textwrap.wrap(comment, max(width - len(start) - 2, 30), **wrap) or [""]
        wrapped = [f"{start}# {first}"]
        wrapped += [" " * column + f"# {line}" for line in textwrap.wrap(" ".join(rest), width - column - 2, **wrap)]
        return wrapped

    for name, d in decls.items():
        if name in b.build_options:
            out += lines(f"  {name}: {scalar(b.build_options[name])}", _comment(d))
        else:
            out += lines(f"  # {name}: {scalar(d['default'])}", _comment(d))
    for name, value in b.build_options.items():
        if name not in decls:
            out.append(f"  {name}: {scalar(value)}")
    return "\n".join(out) + "\n"
