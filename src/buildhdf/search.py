"""Where include files and media are found.

An ``include:`` names a file relative to the file it is written in, as a path
(``include: boards/tf1260.yaml``) or a bare name (``include: os323``; ``.yaml`` may
be left out). A name that isn't there is looked for, in order, in:

1. the folder of the file that includes it,
2. the build file's folder,
3. each folder of ``BUILDHDF_INCLUDE_PATH`` (separated by ``:``, or ``;`` on Windows),
4. ``$XDG_CONFIG_HOME/buildhdf/include`` (``~/.config/buildhdf/include``),
5. the includes that come with buildhdf (``buildhdf includes`` lists them).

So a file of your own named ``os323.yaml`` beside the build replaces the built-in one.
A build or job file of the same name (one with more than step:, system: and options:)
is passed over while an include of that name is found further on.

Media (the OS CD, floppy images, archives you bought) are named in include and
build files as ``{media}/AmigaOS3.2CD.iso``, as the whole of a ``url:``, ``host:``,
``iso:``, ``image:``, ``file:`` or ``rom:`` value, or of a path option the build sets.
The rest of the path is looked for in, in order:

1. the build's ``media:`` folder (or list of folders), relative to the build file,
2. each folder of ``BUILDHDF_MEDIA``,
3. ``media/`` beside the build file,
4. ``$XDG_DATA_HOME/buildhdf/media`` (``~/.local/share/buildhdf/media``).
"""

from __future__ import annotations

import os
import re

from .config import ConfigError

BUILTIN_INCLUDES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "includes")
MEDIA = re.compile(r"^\{media\}[/\\](.+)$")


class MediaError(ConfigError):
    """A ``{media}/...`` file that is in none of the media folders."""


def _env_dirs(name: str) -> list[str]:
    return [os.path.expanduser(d) for d in os.environ.get(name, "").split(os.pathsep) if d]


def config_home() -> str:
    return os.environ.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")


def data_home() -> str:
    return os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")


def _unique(dirs) -> list[str]:
    out, seen = [], set()
    for d in dirs:
        key = os.path.normcase(os.path.abspath(d))
        if key not in seen:
            seen.add(key)
            out.append(os.path.abspath(d))
    return out


# ------------------------------------------------------------- includes


def include_dirs(including_dir: str, build_dir: str | None = None) -> list[str]:
    """The folders an include: is looked for in, in order."""
    return _unique([including_dir] + ([build_dir] if build_dir else []) + _env_dirs("BUILDHDF_INCLUDE_PATH")
                   + [os.path.join(config_home(), "buildhdf", "include"), BUILTIN_INCLUDES])


def _candidates(name: str) -> list[str]:
    return [name] if name.lower().endswith((".yaml", ".yml", ".toml")) else [name + ".yaml", name]


def find_include(name: str, including_dir: str, build_dir: str | None = None) -> str:
    """The include file ``name`` stands for, as an absolute path."""
    name = os.path.expanduser(str(name))
    if os.path.isabs(name):
        for cand in _candidates(name):
            if os.path.isfile(cand):
                return cand
        raise ConfigError(f"include: {name} not found")
    dirs = include_dirs(including_dir, build_dir)
    others = []
    for d in dirs:
        for cand in _candidates(name):
            path = os.path.normpath(os.path.join(d, cand))
            if os.path.isfile(path):
                if _is_include(path, broken=True):
                    return path
                others.append(path)  # a build or job file of the same name: not this
    if others:
        return others[0]  # expand_includes says what is wrong with it
    hint = ""
    stem = os.path.splitext(os.path.basename(name))[0]
    if os.sep in name or "/" in name:
        for d in dirs:
            if os.path.isfile(os.path.join(d, stem + ".yaml")):
                hint = f" (did you mean include: {stem}?)"
                break
    raise ConfigError(f"include: {name} not found{hint}; looked in: " + ", ".join(dirs))


def list_includes(build_dir: str | None = None) -> list[tuple[str, str, str]]:
    """Every include file the search path offers, as (name, path, the first line
    of its header comment); a name found twice is the first one's."""
    out, seen = [], set()
    dirs = _unique(([build_dir] if build_dir else []) + _env_dirs("BUILDHDF_INCLUDE_PATH")
                   + [os.path.join(config_home(), "buildhdf", "include"), BUILTIN_INCLUDES])
    for d in dirs:
        if not os.path.isdir(d):
            continue
        for root, subdirs, files in os.walk(d):
            if build_dir and d == os.path.abspath(build_dir):
                subdirs.clear()  # the build's own folder: its files, not every folder below it
            subdirs.sort()
            for f in sorted(files):
                if not f.endswith(".yaml"):
                    continue
                path = os.path.join(root, f)
                name = os.path.relpath(path, d)[:-5].replace(os.sep, "/")
                if name in seen or not _is_include(path):
                    continue
                seen.add(name)
                out.append((name, path, _summary(path)))
    return out


def _is_include(path: str, broken: bool = False) -> bool:
    """An include has only step:, system: and options: (a build has a target:, a
    job file settings:). A file that doesn't load counts as one when ``broken``,
    so that its error is the one shown."""
    from . import config

    try:
        data = config.load(path)
    except Exception:  # noqa: BLE001 - expand_includes reports it
        return broken
    return isinstance(data, dict) and set(data) <= {"step", "system", "options"}


def _summary(path: str) -> str:
    """The first sentence of a file's header comment, without links: up to a
    full stop or a colon."""
    lines = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            line = line.strip()
            if not line.startswith("#") or line == "#":
                break
            lines.append(line.lstrip("#").strip())
    text = re.sub(r"\s*\(https?://[^)]*\)", "", " ".join(lines))
    m = re.search(r"[.:](\s|$)", text)
    text = text[:m.start()] if m else text
    return text if len(text) <= 76 else text[:75].rsplit(" ", 1)[0] + " ..."


# ------------------------------------------------------------- media


def media_dirs(build_dir: str, media=None) -> list[str]:
    """The folders ``{media}/...`` is looked for in, in order."""
    own = media if isinstance(media, list) else [media] if media else []
    return _unique([os.path.join(build_dir, os.path.expanduser(str(m))) for m in own] + _env_dirs("BUILDHDF_MEDIA")
                   + [os.path.join(build_dir, "media"), os.path.join(data_home(), "buildhdf", "media")])


def is_media(value) -> bool:
    return isinstance(value, str) and MEDIA.match(value.strip()) is not None


def find_media(value: str, dirs: list[str]) -> str:
    """The host file a ``{media}/rest`` value names: the first media folder that
    holds ``rest``."""
    rest = MEDIA.match(value.strip()).group(1)
    for d in dirs:
        path = os.path.join(d, rest)
        if os.path.exists(path):
            return path
    raise MediaError(f"{value}: not found in the media folders: {', '.join(dirs)} "
                     "(set media: in the build, or BUILDHDF_MEDIA)")
