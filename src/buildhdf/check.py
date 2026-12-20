"""``buildhdf check``: what a build would do, without writing anything.

``check`` loads the build with its includes and reports, before a long build finds
them halfway through:

* option values an include doesn't allow (its declared ``choices:``),
* options no step uses (a typo),
* the step plan: each step, run or skipped, and the ``when:`` that skips it,
* ``fail:`` steps that would stop the build,
* media (``{media}/...``) and host files that aren't there,
* URLs that don't answer (with ``--offline``: the ones not in the download cache).
"""

from __future__ import annotations

import concurrent.futures
import os
import urllib.error
import urllib.request

import yaml

from . import machine
from .build import STEP_DIR, STEP_WHEN, Build
from .config import ConfigError
from .search import MediaError

URL_TIMEOUT = 10


def _flow(value) -> str:
    return yaml.safe_dump(value, default_flow_style=True, width=1000, sort_keys=False).strip().removesuffix("...").strip()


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
