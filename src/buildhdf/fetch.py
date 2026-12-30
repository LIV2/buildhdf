"""Download LHA and zip archives and extract them, and find an archive's installer.
A single Amiga program (a hunk file, such as a GitHub release's bare executable)
is taken too: it becomes the only file of the volume, under its own name.

A job or build volume ``{url: https://…/Package.lha}`` is downloaded (cached in
``~/.cache/buildhdf/downloads``, and checked for a newer file once per run), extracted into a temporary directory with Lhasa
(the ``lha`` command), and mounted read-only. A zip archive (``Package.zip``; the
contents decide, not the name) is extracted with Python's ``zipfile``: see
``extract_zip``. A step without ``settings: script``
then uses the archive's installer icon: the shallowest ``.info`` whose default tool
is ``Installer``, its ``SCRIPT=`` tooltype (default: the icon's own name) and its
``APPNAME``/``MINUSER``/``DEFUSER`` tooltypes.

Its issues are handled here:

* Lhasa stops, without an error, at a header with an empty file name; Picasso96.lha
  has two, and the 18 files after them (Setup.info, Prefs/Picasso96Mode…) were lost.
* Lhasa writes the Latin-1 names as raw bytes; they are renamed to UTF-8.
* Lhasa lowercases all-uppercase names from MS-DOS style headers (mui38usr.lha's
  MUI/MUI arrives as mui/mui beside MUI/), and LHa for UNIX (macOS's ``lha``)
  lowercases every level-1 name; files and drawers get their headers' spelling back.
* On macOS, LHa for UNIX reads Latin-1 names as Shift-JIS: "español" arrives as
  "espa" and a CJK character, and "türkçe", invalid UTF-8 there, fails to extract.
  A version that knows ``--archive-kanji-code=latin1`` is told the names are Latin-1.

Every header's name is then looked for in what was extracted; when ``lha`` failed or
one is missing, the Python ``lhafile`` package (which reads names as Latin-1) is used
instead if it is installed; otherwise it is an error. lhafile rejects some entries
that ``lha`` decodes with the right CRC (Neptune-6.5-060.lha's WBStartup/USBEject,
which 7-Zip rejects too); such a file is taken from what ``lha`` extracted.
"""

from __future__ import annotations

import functools
import hashlib
import io
import json
import logging
import os
import re
import shutil
import struct
import subprocess
import tempfile
import time
import unicodedata
import urllib.error
import urllib.request
import zipfile

USER_AGENT = "buildhdf/0.1"


class FetchError(RuntimeError):
    pass


# ------------------------------------------------------------- download


def cache_dir() -> str:
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "buildhdf", "downloads")


def is_lha(data: bytes) -> bool:
    return len(data) > 7 and data[2:4] == b"-l" and data[6:7] == b"-"


def is_zip(data: bytes) -> bool:
    return data[:4] == b"PK\x03\x04"


def is_program(data: bytes) -> bool:
    """An Amiga program: a hunk file (HUNK_HEADER)."""
    return data[:4] == b"\0\0\x03\xf3"


def is_archive(data: bytes) -> bool:
    """What url: takes: an LHA or zip archive, or a single Amiga program."""
    return is_lha(data) or is_zip(data) or is_program(data)


_checked: set = set()  # cached files already revalidated in this run (new_run)
_check_cached = True  # new_run(check=False): a cached file is used without asking its server


def new_run(check: bool = True):
    """Start a new run (a build): each URL is checked with its server again, once.
    With ``check`` False, a file already in the cache is used as it is, without
    asking whether there is a newer one; only URLs not in it are downloaded."""
    global _check_cached
    _checked.clear()
    _check_cached = check


def checks_for_updates() -> bool:
    """Whether this run asks the servers about files already in the cache (new_run)."""
    return _check_cached


def is_current(url: str, use_cache: bool = True) -> bool:
    """Whether ``download`` takes ``url``'s cached file without asking its server:
    it is in the cache, and was checked in this run or isn't checked in it."""
    target = cached_path(url)
    return use_cache and os.path.isfile(target) and (target in _checked or not _check_cached)


def _read_meta(path: str) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _warn(log, text: str):
    if log:
        log(f"warning: {text}")
    else:
        logging.getLogger(__name__).warning("warning: %s", text)


def cached_path(url: str) -> str:
    """Where ``download`` keeps ``url``'s file in the cache."""
    name = os.path.basename(url.split("?", 1)[0]) or "download"
    key = hashlib.sha1(url.encode()).hexdigest()[:12]
    return os.path.join(cache_dir(), f"{key}-{name}")


def download(url: str, use_cache: bool = True, sha256: str | None = None, timeout: int = 120, log=None) -> str:
    """Download ``url`` and return the local file, kept in the cache. A cached
    file is checked with the server once per run (new_run): a conditional request
    with the ETag and Last-Modified it was sent with, so a newer file replaces it
    and an unchanged one (304) is not sent again. A server that gives neither has
    the file sent again. When the server can't be reached, the cached file is used,
    with a warning. A run that doesn't check (new_run(check=False)) uses it as it is."""
    target = cached_path(url)
    meta_path = target + ".meta"
    cached = use_cache and os.path.isfile(target)
    if is_current(url, use_cache):
        data = open(target, "rb").read()
    else:
        headers = {"User-Agent": USER_AGENT}
        meta = _read_meta(meta_path) if cached else {}
        if meta.get("etag"):
            headers["If-None-Match"] = meta["etag"]
        if meta.get("last-modified"):
            headers["If-Modified-Since"] = meta["last-modified"]
        req = urllib.request.Request(url, headers=headers)
        last = None
        data = None
        for attempt in range(1 if cached else 3):
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    expected = r.headers.get("Content-Length")
                    validators = {"etag": r.headers.get("ETag"), "last-modified": r.headers.get("Last-Modified")}
                    data = r.read()
                if expected is not None and len(data) != int(expected):
                    raise FetchError(f"{url}: got {len(data)} of {expected} bytes")
                break
            except urllib.error.HTTPError as e:
                if e.code == 304 and cached:  # not modified: the cached file is current
                    data = None
                    last = None
                    break
                last = e
            except Exception as e:  # network errors, short reads: retry
                last = e
            data = None
            if log and not cached:
                log(f"download {url} failed ({last}), retrying")
        if data is None and last is not None:
            if not cached:
                raise FetchError(f"cannot download {url}: {last}")
            _warn(log, f"cannot check {url} ({last}): using the cached copy")
        if data is None:  # not modified, or the server can't be reached
            data = open(target, "rb").read()
        else:
            if not is_archive(data):
                hint = " (the server sent a web page, perhaps an error: try a mirror)" if data[:15].lower().lstrip().startswith((b"<!doctype", b"<html")) else ""
                if cached:
                    _warn(log, f"{url} is not an LHA or zip archive, or an Amiga program{hint}: "
                               "using the cached copy")
                    data = open(target, "rb").read()
                else:
                    raise FetchError(f"{url} is not an LHA or zip archive, or an Amiga program{hint}")
            else:
                os.makedirs(cache_dir(), exist_ok=True)
                tmp = target + ".part"
                with open(tmp, "wb") as f:
                    f.write(data)
                os.replace(tmp, target)
                with open(meta_path + ".part", "w", encoding="utf-8") as f:
                    json.dump({"url": url, **{k: v for k, v in validators.items() if v}}, f)
                os.replace(meta_path + ".part", meta_path)
        _checked.add(target)
    if sha256 and hashlib.sha256(data).hexdigest().lower() != sha256.lower():
        raise FetchError(f"{url}: SHA-256 mismatch")
    return target


CHECK_WORKERS = 8  # URLs check_all asks their servers about at once


def _mtime(path: str):
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return None


def check_all(urls, log=None, workers: int = CHECK_WORKERS) -> list[str]:
    """Download, or check with its server, each of ``urls`` at once, ``workers``
    at a time, as ``download`` would one after another: a build's, before its
    steps, so its step-cache keys don't wait for one server after another (each
    check is a new connection: three round trips). ``download`` then takes them
    from the cache without asking again in this run. A URL that fails is left
    for ``download`` to report where it is used. Returns the URLs whose file was
    downloaded: new, or newer than the cached copy."""
    todo = [u for u in dict.fromkeys(urls) if not is_current(u)]
    if not todo:
        return []
    from concurrent.futures import ThreadPoolExecutor

    def one(url) -> bool:
        before = _mtime(cached_path(url))
        try:
            download(url, log=log)
        except Exception:
            return False
        return _mtime(cached_path(url)) != before

    pool = ThreadPoolExecutor(max_workers=min(workers, len(todo)), thread_name_prefix="buildhdf-check")
    try:
        got = list(pool.map(one, todo))
    except BaseException:  # Ctrl-C: start no more
        pool.shutdown(wait=False, cancel_futures=True)
        raise
    pool.shutdown()
    return [u for u, new in zip(todo, got) if new]


def is_url(value: str) -> bool:
    return re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://", value) is not None


def archive(url: str, base_dir: str = ".", use_cache: bool = True, sha256: str | None = None, log=None) -> str:
    """The archive a ``url:`` names: downloaded (http, https, ftp, file URLs), or a
    local file, relative to ``base_dir`` (``url: ../media/Update3.2.2.lha``)."""
    if is_url(url):
        return download(url, use_cache=use_cache, sha256=sha256, log=log)
    path = os.path.join(base_dir, os.path.expanduser(url))
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as e:
        raise FetchError(f"{url}: {e.strerror}") from None
    if not is_archive(data):
        raise FetchError(f"{url} is not an LHA or zip archive, or an Amiga program")
    if sha256 and hashlib.sha256(data).hexdigest().lower() != sha256.lower():
        raise FetchError(f"{url}: SHA-256 mismatch")
    return path


# --------------------------------------------------------------- headers


def _ext_headers(data: bytes, q: int, end: int):
    """(type, data) of the extended headers chained from the size field at ``q``:
    each one is type(1) data next-size(2), its size counting all three."""
    while q + 3 <= end:
        esize = struct.unpack_from("<H", data, q)[0]
        if esize < 3:
            break
        yield data[q + 2], data[q + 3:q + esize]
        q += esize


def lha_entries(data: bytes) -> list[tuple[str, bool]]:
    """(name, is_dir) for every header, by walking the archive (levels 0, 1, 2).
    Names may be "" in a broken header. Level 1 and 2 headers keep the drawer
    in an extended header (Amiga LhA writes level 1: Update3.2.2.lha)."""
    return _lha_walk(data)[0]


def lha_length(data: bytes) -> int:
    """Where the archive ends: after its end marker, or after the last entry.
    Bytes after it are not the archive's (Picasso96-3.6.2.lha ends in "1185\n")."""
    return _lha_walk(data)[1]


def _lha_walk(data: bytes) -> tuple[list[tuple[str, bool]], int]:
    out = []
    pos = 0
    n = len(data)
    while pos + 22 <= n and data[pos] != 0:
        level = data[pos + 20]
        method = data[pos + 2:pos + 7]
        packed = struct.unpack_from("<I", data, pos + 7)[0]
        drawer = ""
        if level in (0, 1):
            hsize = data[pos]
            name_len = data[pos + 21]
            name = data[pos + 22:pos + 22 + name_len].decode("latin-1").split("\0", 1)[0]  # Amiga LhA: name\0comment
            next_pos = pos + 2 + hsize + packed
            ext = _ext_headers(data, pos + hsize, min(next_pos, n)) if level == 1 else ()
        elif level == 2:
            hsize = struct.unpack_from("<H", data, pos)[0]
            name = ""
            next_pos = pos + hsize + packed
            ext = _ext_headers(data, pos + 24, pos + hsize)
        else:
            break
        for etype, edata in ext:
            if etype == 1:
                name = edata.decode("latin-1")
            elif etype == 2:
                drawer = edata.decode("latin-1").replace("\xff", "/").rstrip("/") + "/"
        is_dir = method == b"-lhd-"
        # a drawer's header has only the drawer part; a file without a name is
        # nameless (Picasso96.lha), even when it names a drawer
        out.append(((drawer + name if name or is_dir else "").replace("\\", "/"), is_dir))
        if next_pos <= pos:
            break
        pos = next_pos
    if pos < n and data[pos] == 0:
        pos += 1  # the end marker
    return out, min(pos, n)


# ------------------------------------------------------------ extraction


def _fix_names(root: str):
    """Rename Latin-1 byte names (as Lhasa writes them) to UTF-8, and decomposed
    names (as LHa for UNIX writes them on macOS: "n" and a combining tilde) to the
    composed form, which maps to Latin-1 as the Amiga's names are."""
    rootb = os.fsencode(root)
    for d, dirs, files in os.walk(rootb, topdown=False):
        for name in dirs + files:
            try:
                fixed = unicodedata.normalize("NFC", name.decode("utf-8")).encode("utf-8")
            except UnicodeDecodeError:
                fixed = name.decode("latin-1").encode("utf-8")
            if fixed != name:
                os.rename(os.path.join(d, name), os.path.join(d, fixed))


def _fix_case(root: str, entries: list[tuple[str, bool]]):
    """Give every extracted file the spelling of its archive header. Lhasa
    lowercases all-uppercase names from MS-DOS style headers: mui38usr.lha's
    MUI/MUI, MUI/PSI arrive as mui/mui, mui/psi next to MUI/, so on Linux one
    Amiga drawer becomes two (Amiga names are case-insensitive). On a
    case-insensitive file system (macOS) the drawer is one but may keep the
    lowercase spelling, so drawers are renamed too."""
    names = {}
    for n, _ in entries:
        parts = n.rstrip("/").split("/")
        for i in range(len(parts)):  # the drawers a file is in, when they have no header
            if parts[i]:
                path = "/".join(parts[:i + 1])
                names.setdefault(path.lower(), path)
    moved = False
    for d, _, files in os.walk(root):
        for f in files:
            rel = os.path.relpath(os.path.join(d, f), root).replace(os.sep, "/")
            want = names.get(rel.lower())
            if want and want != rel:
                target = os.path.join(root, *want.split("/"))
                os.makedirs(os.path.dirname(target), exist_ok=True)
                os.replace(os.path.join(d, f), target)
                moved = True
    if moved:  # remove the drawers the moves emptied (not the archive's own empty ones)
        keep = {n.rstrip("/") for n, _ in entries if n}
        for d, dirs, files in os.walk(root, topdown=False):
            rel = os.path.relpath(d, root).replace(os.sep, "/")
            if d != root and not os.listdir(d) and rel not in keep:
                os.rmdir(d)
    for d, dirs, _ in os.walk(root):  # top-down: a parent is renamed before its drawers
        for i, name in enumerate(dirs):
            rel = os.path.relpath(os.path.join(d, name), root).replace(os.sep, "/")
            want = names.get(rel.lower(), "").split("/")[-1]
            if want and want != name and want not in os.listdir(d):  # not a separate drawer
                os.rename(os.path.join(d, name), os.path.join(d, want))
                dirs[i] = want


def _missing(root: str, entries: list[tuple[str, bool]]) -> list[str]:
    """The headers' names that are not in ``root``: files Lhasa didn't extract, or
    extracted under another name. A name that is valid UTF-8 counts in that
    spelling too (an archive made on a UTF-8 system)."""
    out = []
    for name, _ in entries:
        name = name.rstrip("/")
        if not name:
            continue
        spellings = {name}
        try:
            spellings.add(name.encode("latin-1").decode("utf-8"))
        except UnicodeDecodeError:
            pass
        if not any(os.path.lexists(os.path.join(root, *s.split("/"))) for s in spellings):
            out.append(name)
    return out


def _count_files(root: str) -> int:
    return sum(len(f) for _, _, f in os.walk(root))


@functools.lru_cache(maxsize=None)
def _lha_options(lha: str) -> tuple[str, ...]:
    """Options that make ``lha`` read an archive's names as Latin-1, as Amiga archives
    have them: LHa for UNIX reads them as Shift-JIS otherwise (on macOS); one that
    lists latin1 among its kanji codes is told. Lhasa needs none."""
    try:
        r = subprocess.run([lha, "--help"], capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ()
    if re.search(rb"--archive-kanji-code=\{[^}]*\blatin1\b", r.stdout + r.stderr):
        return ("--archive-kanji-code=latin1", "--system-kanji-code=utf8")
    return ()


def _extract_lhafile(archive: str, dest: str, log=None, lha_dir: str = "") -> int:
    """Extract with the lhafile package; an entry it can't decode is taken from
    ``lha_dir``, where ``lha`` extracted the archive, if it is there."""
    import lhafile  # optional

    data = open(archive, "rb").read()
    end = lha_length(data)
    # lhafile reads bytes after the end marker as a broken header
    arc = lhafile.Lhafile(io.BytesIO(data[:end]) if end < len(data) else archive)
    n = 0
    for i, info in enumerate(arc.infolist()):
        name = info.filename.replace("\\", "/")
        if not name:
            if log:
                log(f"{display_name(archive)}: entry {i} has no file name in the archive; skipped")
            continue
        if name.startswith("/") or ".." in name.split("/"):
            raise FetchError(f"{archive}: unsafe path {name!r}")
        target = os.path.join(dest, name)
        if info.compress_type == b"-lhd-" or name.endswith("/"):
            os.makedirs(target, exist_ok=True)
            continue
        os.makedirs(os.path.dirname(target), exist_ok=True)
        try:
            content = arc.read(info.filename)
        except lhafile.BadLhafile as e:
            have = os.path.join(lha_dir, name) if lha_dir else ""
            if not have or not os.path.isfile(have):
                raise FetchError(f"{display_name(archive)}: {name}: {e}") from None
            with open(have, "rb") as f:
                content = f.read()
            if log:
                log(f"{display_name(archive)}: {name}: lhafile: {e}; lha's copy is used")
        with open(target, "wb") as f:
            f.write(content)
        n += 1
    return n


def display_name(archive: str) -> str:
    """The archive's own name (cached files carry a key prefix)."""
    return re.sub(r"^[0-9a-f]{12}-", "", os.path.basename(archive))


def extract(archive: str, dest: str, log=None) -> str:
    """Extract an LHA or zip archive into ``dest`` and return it. A single program
    is copied there under its own name, executable."""
    with open(archive, "rb") as f:
        head = f.read(4)
    if is_zip(head):
        return extract_zip(archive, dest)
    if is_program(head):
        os.makedirs(dest, exist_ok=True)
        target = os.path.join(dest, display_name(archive))
        shutil.copyfile(archive, target)
        os.chmod(target, 0o755)
        return dest
    return extract_lha(archive, dest, log)


def extract_lha(archive: str, dest: str, log=None) -> str:
    os.makedirs(dest, exist_ok=True)
    entries = lha_entries(open(archive, "rb").read())
    named_files = sum(1 for name, is_dir in entries if name and not is_dir and not name.endswith("/"))
    nameless = sum(1 for name, _ in entries if not name)
    for name, _ in entries:
        if name.startswith("/") or ".." in name.split("/"):
            raise FetchError(f"{archive}: unsafe path {name!r} in the archive")
    lha = shutil.which("lha")
    why = ""  # why lha's result can't be used
    if lha:
        r = subprocess.run([lha, "xq", *_lha_options(lha), os.path.abspath(archive)], cwd=dest,
                           capture_output=True)
        output = (r.stdout + r.stderr).decode("latin-1").strip()
        if r.returncode != 0:  # e.g. macOS's lha: Cannot make directory "Catalogs/türkçe"
            why = f"lha failed: {output.splitlines()[0] if output else f'exit status {r.returncode}'}"
        else:
            _fix_names(dest)
            _fix_case(dest, entries)
            missing = _missing(dest, entries)
            if not missing:
                if nameless and log:
                    log(f"{display_name(archive)}: {nameless} entries have no file name in the archive; skipped")
                return dest
            got = _count_files(dest)
            if got < named_files:  # Lhasa stops at a nameless header
                why = f"lha stopped after {got} of {named_files} files"
            else:  # macOS's lha reads Latin-1 names as Shift-JIS
                why = f"lha extracted {missing[0]!r} under another name"
    try:
        import lhafile  # noqa: F401
    except ImportError:
        if not lha:
            raise FetchError("no LHA extractor: install Lhasa (apt install lhasa) or the lhafile package") from None
        detail = f"lha failed: {output}" if r.returncode != 0 else why
        raise FetchError(f"{display_name(archive)}: {detail}\n"
                         "install the lhafile Python package (pip install lhafile) to extract it") from None
    lha_dir = ""  # what lha extracted, for the entries lhafile can't decode
    if lha and r.returncode == 0:
        lha_dir = os.path.join(tempfile.mkdtemp(prefix=".lha-", dir=os.path.dirname(os.path.abspath(dest))), "x")
        os.rename(dest, lha_dir)
    else:
        shutil.rmtree(dest)
    os.makedirs(dest)
    try:
        n = _extract_lhafile(archive, dest, log, lha_dir)
    finally:
        if lha_dir:
            shutil.rmtree(os.path.dirname(lha_dir), ignore_errors=True)
    if log:
        log(f"{display_name(archive)}: extracted {n} files with lhafile" + (f" ({why})" if why else ""))
    return dest


# ------------------------------------------------------------------- zip

# what macOS adds when it zips a folder: Finder data, never Amiga files
_MAC_JUNK = ("__MACOSX", ".DS_Store")


def zip_name(info: zipfile.ZipInfo) -> str:
    """An entry's name, with "/" separators. Without the UTF-8 flag a name is raw
    bytes, which ``zipfile`` reads as CP437: right for MS-DOS and Windows zips, but
    Amiga zips write Latin-1 ("Catalogs/español"), and Unix zips the system's
    encoding, which is UTF-8 now. A name that is valid UTF-8 is taken as UTF-8."""
    name = info.orig_filename
    if not info.flag_bits & 0x800:
        raw = name.encode("cp437")
        try:
            name = raw.decode("utf-8")
        except UnicodeDecodeError:
            if info.create_system != 0:  # 0: MS-DOS (and Windows)
                name = raw.decode("latin-1")
    return name.split("\0", 1)[0].replace("\\", "/")


def extract_zip(archive: str, dest: str) -> str:
    """Extract a zip archive into ``dest``, with the entries' dates. macOS's
    ``__MACOSX`` drawer and ``.DS_Store`` files are left out: a drawer copied with
    ``to:`` would take them along. Amiga protection bits and comments aren't kept
    (a host directory has none)."""
    name = display_name(archive)
    try:
        zf = zipfile.ZipFile(archive)
    except (zipfile.BadZipFile, OSError) as e:
        raise FetchError(f"{name}: {e}") from None
    with zf:
        entries = [(zip_name(info), info) for info in zf.infolist()]
        for path, _ in entries:  # all of them before writing anything
            parts = path.split("/")
            if path.startswith("/") or ".." in parts or ":" in parts[0]:  # also C:/x
                raise FetchError(f"{archive}: unsafe path {path!r} in the archive")
        os.makedirs(dest, exist_ok=True)
        for path, info in entries:
            parts = [p for p in path.split("/") if p not in ("", ".")]
            if not parts or parts[0] in _MAC_JUNK or parts[-1] in _MAC_JUNK:
                continue
            target = os.path.join(dest, *parts)
            if path.endswith("/"):
                os.makedirs(target, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            try:
                with zf.open(info) as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out)
            except (NotImplementedError, RuntimeError, zipfile.BadZipFile) as e:
                # an old method (implode, shrink), Deflate64, a password, a bad CRC
                raise FetchError(f"{name}: cannot extract {path}: {e}") from None
            try:
                t = time.mktime(info.date_time + (0, 0, -1))  # local time, as on the Amiga
                os.utime(target, (t, t))
            except (OverflowError, ValueError):
                pass
    return dest


# ------------------------------------------------------- the installer


def _tooltypes(icon) -> dict:
    out = {}
    for t in icon.tooltypes or []:
        t = t.strip()
        if not t or t.startswith("("):  # "(KEY=VALUE)" is a disabled tooltype
            continue
        key, _, value = t.partition("=")
        out[key.strip().upper()] = value.strip().strip('"')
    return out


def find_installer(root: str):
    """The archive's installer: (script, icon, tooltypes) as paths relative to
    ``root`` with "/" separators, or None. The shallowest icon whose default tool
    is Installer wins; its SCRIPT tooltype names the script (default: the icon's name)."""
    from .icons import Icon

    found = []
    for d, _, files in os.walk(root):
        for f in files:
            if not f.lower().endswith(".info"):
                continue
            path = os.path.join(d, f)
            try:
                icon = Icon.parse(open(path, "rb").read())
            except (ValueError, OSError):
                continue
            tool = (icon.default_tool or "").replace(":", "/").split("/")[-1]
            if tool.lower() != "installer":
                continue
            tt = _tooltypes(icon)
            script = os.path.join(d, tt.get("SCRIPT") or f[:-5])
            if not os.path.isfile(script):
                continue
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            found.append((rel.count("/"), rel.lower(), os.path.relpath(script, root).replace(os.sep, "/"), rel, tt))
    if not found:
        return None
    found.sort()
    _, _, script, icon, tt = found[0]
    return script, icon, tt


def check_installer_icon(icon, name: str):
    """A drawer's (or disk's) icon opens a window and starts no script: say so,
    rather than reading the drawer as the script."""
    from .icons import WB_DISK, WB_DRAWER, WB_GARBAGE

    if icon.type in (WB_DISK, WB_DRAWER, WB_GARBAGE):
        raise ValueError(f"installer icon {name} is a drawer's icon: give the icon of the installer "
                         f"inside it, or the script's path")


def settings_from_tooltypes(tt: dict) -> dict:
    """Installer tooltypes as job settings (APPNAME, MINUSER/DEFUSER)."""
    levels = {"NOVICE": 0, "AVERAGE": 1, "EXPERT": 2}
    out = {}
    if tt.get("APPNAME"):
        out["app-name"] = tt["APPNAME"]
    lvl = max(levels.get(tt.get("MINUSER", "").upper(), 0), levels.get(tt.get("DEFUSER", "").upper(), 0))
    if lvl:
        out["user-level"] = lvl
    return out
