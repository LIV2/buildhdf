"""The step cache: the target image after each step of a build, so a rebuild
starts from the last step that is unchanged.

Each entry is the image (``<key>.hdf``) and what the next step needs from the
earlier ones (``<key>.json``: the assigns they made), in
``~/.cache/buildhdf/steps``. A step's key is a hash of the previous step's key
and of everything the step depends on (``step_key``); the first key covers the
target's layout and buildhdf's own code (``layout_key``). So a change to a step,
an option, the machine, a file it reads or a newer download changes its key and
every key after it.

Images are copied as clones where the file system can (APFS: ``cp -c``; Btrfs,
XFS: ``cp --reflink``), else sparsely. The cache keeps, for each build file, the
chain of its last run, and drops the chains of the builds used longest ago while
it is bigger than ``BUILDHDF_STEP_CACHE_MAX`` (default 20Gi).
"""

from __future__ import annotations

import functools
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time

DEFAULT_MAX = "20Gi"


def cache_root() -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "buildhdf", "steps")


def parse_size(text: str) -> int:
    text = str(text).strip()
    units = {"Ki": 1 << 10, "Mi": 1 << 20, "Gi": 1 << 30, "Ti": 1 << 40}
    for unit, mult in units.items():
        if text.endswith(unit):
            return int(float(text[:-2]) * mult)
    return int(text)


def max_size() -> int:
    return parse_size(os.environ.get("BUILDHDF_STEP_CACHE_MAX") or DEFAULT_MAX)


@functools.lru_cache(maxsize=1)
def code_hash() -> str:
    """buildhdf's own code, and the amitools it uses: a new version invalidates the cache."""
    h = hashlib.sha256()
    root = os.path.dirname(os.path.abspath(__file__))
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
        for name in sorted(filenames):
            if name.endswith(".py"):
                path = os.path.join(dirpath, name)
                h.update(os.path.relpath(path, root).encode() + b"\0")
                with open(path, "rb") as f:
                    h.update(f.read())
    try:
        from importlib.metadata import version

        h.update(version("amitools").encode())
    except Exception:
        pass
    return h.hexdigest()


def _hash(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()


def _file_id(path: str) -> list:
    st = os.stat(path)
    return [path, st.st_size, st.st_mtime_ns]


def _dir_id(path: str) -> list:
    h = hashlib.sha256()
    for dirpath, dirnames, filenames in os.walk(path):
        dirnames.sort()
        for name in sorted(filenames):
            p = os.path.join(dirpath, name)
            try:
                st = os.stat(p)
            except OSError:
                continue
            h.update(f"{os.path.relpath(p, path)}\0{st.st_size}\0{st.st_mtime_ns}\n".encode())
    return [path, "dir", h.hexdigest()]


def _strings(value, key=None, cache_urls: bool = True):
    """The one-line strings in a step's settings: (the string, the key it is
    under, whether a download it names may come from the cache: not beside a
    ``cache: false``)."""
    if isinstance(value, dict):
        cache = value.get("cache", True) if cache_urls else False
        for k in sorted(value, key=str):
            yield from _strings(value[k], k, cache)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v, key, cache_urls)
    elif isinstance(value, str) and value.strip() and "\n" not in value and len(value) <= 4096:
        yield value, key, cache_urls


def downloads(value) -> list[str]:
    """The URLs ``inputs`` checks with their servers (fetch.check_all checks them
    all at once). A ``cache: false`` one is left out: it is downloaded again anyway."""
    from . import fetch

    return [s for s, key, cache in _strings(value) if key == "url" and cache and fetch.is_url(s)]


def inputs(value, base_dir: str, skip: set, log=None) -> list:
    """What the host files and downloads a step reads look like now: a downloaded
    archive by its content (checked for a newer file, fetch.download), a local file
    by its path, size and time (an ISO is too big to hash every time), a host:
    directory by its files' sizes and times. Strings that name no host file
    (answers, Amiga paths) add nothing."""
    from . import fetch

    out = []
    for value, key, cache in _strings(value):
        if fetch.is_url(value):
            if key == "url":
                path = fetch.archive(value, base_dir, use_cache=cache, log=log)
                with open(path, "rb") as f:
                    out.append([value, hashlib.sha256(f.read()).hexdigest()])
            continue
        path = os.path.abspath(os.path.join(base_dir, os.path.expanduser(value)))
        if path in skip or path in (os.path.abspath(os.sep), os.path.expanduser("~")):
            continue
        if os.path.isfile(path):
            out.append(_file_id(path))
        elif key == "host" and os.path.isdir(path):
            out.append(_dir_id(path))
    return out


def layout_key(target: dict, base_dir: str, log=None) -> str:
    """The first key: the empty target as create_target makes it."""
    layout = {k: v for k, v in target.items() if k not in ("image", "overwrite", "disk")}
    return _hash({"code": code_hash(), "layout": layout,
                  "inputs": inputs(target.get("filesystem") or [], base_dir, set(), log)})


def step_key(prev: str, payload: dict, base_dir: str, image: str, log=None) -> str:
    """A step's key: the previous key and the step as it runs (its job settings,
    the machine and options, where its relative paths start), with the target
    image's path left out, and the inputs it reads."""
    names = {image, os.path.abspath(image)}

    def scrub(v):
        if isinstance(v, dict):
            return {str(k): scrub(x) for k, x in v.items()}
        if isinstance(v, list):
            return [scrub(x) for x in v]
        return "<target>" if isinstance(v, str) and v in names else v

    payload = scrub(payload)
    return _hash({"prev": prev, "step": payload, "dir": base_dir,
                  "inputs": inputs(payload, base_dir, {os.path.abspath(image)}, log)})


def clone(src: str, dst: str):
    """Copy an image as cheaply as the file system allows."""
    tmp = dst + ".part"
    if os.path.exists(tmp):
        os.remove(tmp)
    cmds = []
    if sys.platform == "darwin":
        cmds.append(["cp", "-c", src, tmp])
    elif sys.platform.startswith("linux"):
        cmds.append(["cp", "--reflink=auto", "--sparse=always", src, tmp])
    for cmd in cmds:
        try:
            if subprocess.run(cmd, capture_output=True).returncode == 0:
                os.replace(tmp, dst)
                return
        except OSError:
            pass
        if os.path.exists(tmp):
            os.remove(tmp)
    sparse_copy(src, tmp)
    os.replace(tmp, dst)


def sparse_copy(src: str, dst: str, chunk: int = 1 << 20):
    """Copy a file, leaving holes where it is all zeros."""
    zero = bytes(chunk)
    with open(src, "rb") as fi, open(dst, "wb") as fo:
        while True:
            data = fi.read(chunk)
            if not data:
                break
            if data == zero[:len(data)]:
                fo.seek(len(data), os.SEEK_CUR)
            else:
                fo.write(data)
        fo.truncate()


def _used(path: str) -> int:
    st = os.stat(path)
    return getattr(st, "st_blocks", 0) * 512 or st.st_size


class StepCache:
    def __init__(self, build_id: str, root: str | None = None):
        self.root = root or cache_root()
        self.build_id = build_id

    def _image(self, key: str) -> str:
        return os.path.join(self.root, key + ".hdf")

    def _state(self, key: str) -> str:
        return os.path.join(self.root, key + ".json")

    def has(self, key: str) -> bool:
        return os.path.isfile(self._image(key)) and os.path.isfile(self._state(key))

    def store(self, key: str, image: str, state: dict, name: str = ""):
        os.makedirs(self.root, exist_ok=True)
        clone(image, self._image(key))
        with open(self._state(key) + ".part", "w", encoding="utf-8") as f:
            json.dump({"name": name, "time": time.time(), "state": state}, f)
        os.replace(self._state(key) + ".part", self._state(key))

    def state(self, key: str) -> dict:
        with open(self._state(key), encoding="utf-8") as f:
            return json.load(f).get("state") or {}

    def restore(self, key: str, image: str):
        clone(self._image(key), image)

    # ---------------------------------------------------------- the chains

    def _chains_dir(self) -> str:
        return os.path.join(self.root, "builds")

    def record(self, chain: list[str]):
        """Remember this build's chain of keys (its last run) and prune the cache."""
        os.makedirs(self._chains_dir(), exist_ok=True)
        name = hashlib.sha1(self.build_id.encode()).hexdigest()[:16] + ".json"
        path = os.path.join(self._chains_dir(), name)
        with open(path + ".part", "w", encoding="utf-8") as f:
            json.dump({"build": self.build_id, "chain": chain, "time": time.time()}, f)
        os.replace(path + ".part", path)
        self.prune(keep=path)

    def builds(self) -> list[tuple[str, list]]:
        """(build file, its chain of keys) for each build in the cache, the latest first."""
        out = []
        for _, path, chain in reversed(self._chains()):
            try:
                with open(path, encoding="utf-8") as f:
                    out.append((json.load(f).get("build", "?"), chain))
            except (OSError, ValueError):
                pass
        return out

    def _chains(self) -> list[tuple[float, str, list]]:
        out = []
        d = self._chains_dir()
        for name in os.listdir(d) if os.path.isdir(d) else []:
            path = os.path.join(d, name)
            try:
                with open(path, encoding="utf-8") as f:
                    data = json.load(f)
                out.append((data.get("time", 0), path, list(data.get("chain") or [])))
            except (OSError, ValueError):
                os.remove(path)
        return sorted(out)

    def entries(self) -> dict[str, int]:
        """key: bytes used, for every entry."""
        out = {}
        for name in os.listdir(self.root) if os.path.isdir(self.root) else []:
            if name.endswith(".hdf"):
                key = name[:-4]
                out[key] = _used(os.path.join(self.root, name))
                if os.path.isfile(self._state(key)):
                    out[key] += _used(self._state(key))
        return out

    def _drop(self, key: str):
        for path in (self._image(key), self._state(key)):
            if os.path.exists(path):
                os.remove(path)

    def prune(self, keep: str | None = None, limit: int | None = None):
        """Drop entries no build's last chain uses, then the chains of the builds
        used longest ago while the cache is bigger than the limit (never the one
        just recorded)."""
        limit = max_size() if limit is None else limit
        chains = self._chains()
        entries = self.entries()
        used = {k for _, _, chain in chains for k in chain}
        for key in list(entries):
            if key not in used:
                self._drop(key)
                del entries[key]
        for _, path, chain in chains:
            if sum(entries.values()) <= limit:
                break
            if path == keep:
                continue
            os.remove(path)
            others = {k for _, p, c in self._chains() for k in c}
            for key in chain:
                if key not in others and key in entries:
                    self._drop(key)
                    del entries[key]

    def size(self) -> int:
        return sum(self.entries().values())


def clean(root: str | None = None):
    shutil.rmtree(root or cache_root(), ignore_errors=True)
