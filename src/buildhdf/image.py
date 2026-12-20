"""Looking inside images: the partitions of a hardfile, an ADF or an ISO, and
Amiga paths in them (``buildhdf ls``, ``cat``, ``get``, ``diff`` and ``manifest``).

An RDB hardfile has one volume per partition, named by its device name (DH0); a
hardfile without an RDB is DH0, an ADF DF0 and an ISO CD0. A path picks the
volume by device name or by volume label, as on the Amiga: ``DH0:C/Copy``,
``Workbench:S/Startup-Sequence``. A path without a colon is in the first volume.
Everything is opened read-only.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass

from .amigafs import AmigaFSError
from .amigafs.backend import ERROR_OBJECT_NOT_FOUND, Backend, Entry
from .amigafs.vfs import split_parts


@dataclass
class Volume:
    name: str  # device name: DH0, DF0, CD0
    label: str = ""
    dostype: str = ""
    size: int = 0  # bytes
    used: int = 0
    error: str = ""  # why it can't be read (an unformatted partition, an unknown file system)


class Image:
    """An image's volumes, each opened read-only when first used."""

    def __init__(self, path: str):
        self.path = os.path.abspath(os.path.expanduser(path))
        if not os.path.exists(self.path):
            raise FileNotFoundError(f"{path}: no such file")
        self._backends: dict[str, Backend] = {}
        self.volumes: list[Volume] = []
        if self.path.lower().endswith(".iso"):
            from .amigafs.iso import IsoBackend

            b = IsoBackend(self.path)
            size = os.path.getsize(self.path)
            self._backends["CD0"] = b
            self.volumes.append(Volume("CD0", b.label, "ISO", size, size))
            return
        from .base import rdb_partitions

        parts = rdb_partitions(self.path)
        if parts is None:
            name = "DF0" if self.path.lower().endswith(".adf") else "DH0"
            self.volumes.append(self._volume(name, None))
        else:
            self.volumes.extend(self._volume(p, p) for p in parts)

    def _volume(self, name: str, part: str | None) -> Volume:
        from amitools.fs.DosType import num_to_tag_str

        from .amigafs.adfs import AdfsBackend

        try:
            b = AdfsBackend(self.path, part=part, read_only=True)
        except AmigaFSError as e:
            return Volume(name, error=e.msg)
        self._backends[name] = b
        block = b.blkdev.block_bytes
        total, free = b.vol.get_total_blocks() * block, b.vol.get_free_blocks() * block
        part_blk = getattr(b.blkdev, "part_blk", None)  # the RDB's dostype (PDS3), not the volume's (PFS\1)
        dostype = part_blk.dos_env.dos_type if part_blk is not None else b.vol.get_dos_type()
        return Volume(name, b.label, num_to_tag_str(dostype), total, total - free)

    def volume(self, name: str) -> Volume:
        for v in self.volumes:
            if v.name.lower() == name.lower():
                return v
        for v in self.volumes:
            if v.label and v.label.lower() == name.lower():
                return v
        names = ", ".join(f"{v.name} ({v.label})" if v.label else v.name for v in self.volumes)
        raise AmigaFSError(ERROR_OBJECT_NOT_FOUND, f"{os.path.basename(self.path)} has no volume {name}: (it has {names})")

    def backend(self, vol: Volume) -> Backend:
        if vol.name not in self._backends:
            raise AmigaFSError(ERROR_OBJECT_NOT_FOUND, f"{vol.name}: can't be read: {vol.error}")
        return self._backends[vol.name]

    def resolve(self, path: str) -> tuple[Volume, list[str]]:
        """The volume and path components of ``DH0:C/Copy``, ``Workbench:S`` or ``C/Copy``."""
        if ":" in path:
            name, rest = path.split(":", 1)
            vol = self.volume(name)
        else:
            if not self.volumes:
                raise AmigaFSError(ERROR_OBJECT_NOT_FOUND, f"{self.path}: no volumes")
            vol, rest = self.volumes[0], path
        return vol, split_parts(rest)

    def stat(self, path: str) -> tuple[Volume, list[str], Entry]:
        vol, parts = self.resolve(path)
        b = self.backend(vol)
        e = b.stat(parts)
        if e is None:
            raise AmigaFSError(ERROR_OBJECT_NOT_FOUND, f"{vol.name}:{'/'.join(parts)} not found")
        return vol, b.real_parts(parts), e

    def close(self):
        for b in self._backends.values():
            b.close()
        self._backends.clear()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def walk(b: Backend, parts: list[str] | None = None):
    """(path components, entry) for everything below ``parts``, drawers before their contents."""
    parts = list(parts or [])
    for e in sorted(b.listdir(parts), key=lambda e: e.name.lower()):
        p = parts + [e.name]
        yield p, e
        if e.is_dir:
            yield from walk(b, p)


# ----------------------------------------------------------------- formatting


def protect_str(protect: int) -> str:
    """The protection bits as List shows them: hsparwed, "-" for a missing one
    (rwed are set when their bit is clear)."""
    out = ""
    for i, ch in zip(range(7, 3, -1), "hspa"):
        out += ch if protect & (1 << i) else "-"
    for i, ch in zip(range(3, -1, -1), "rwed"):
        out += "-" if protect & (1 << i) else ch
    return out


def date_str(date: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(date)) if date else "-"


def size_str(n: int) -> str:
    for unit in ("", "K", "M", "G"):
        if n < 1024 or unit == "G":
            return f"{n}{unit}" if unit == "" else f"{n:.1f}{unit}"
        n /= 1024
    return str(n)


def entry_line(e: Entry, name: str, long: bool) -> str:
    shown = name + ("/" if e.is_dir else "")
    if not long:
        return shown
    size = "Dir" if e.is_dir else str(e.size)
    line = f"{protect_str(e.protect)} {size:>10} {date_str(e.date)}  {shown}"
    return line + (f"\n: {e.comment}" if e.comment else "")


def partition_lines(img: Image) -> list[str]:
    rows = [("device", "label", "type", "size", "used")]
    for v in img.volumes:
        if v.error:
            rows.append((v.name, "?", "?", "", v.error))
        else:
            rows.append((v.name, v.label, v.dostype, size_str(v.size), size_str(v.used)))
    widths = [max(len(r[i]) for r in rows) for i in range(4)]
    return [" ".join(c.ljust(w) for c, w in zip(r[:4], widths)) + " " + r[4] for r in rows]


# ----------------------------------------------------------------- diff


def _tree(img: Image, vol: Volume) -> dict:
    b = img.backend(vol)
    return {"/".join(p).lower(): ("/".join(p), e) for p, e in walk(b)}


def _is_text(data: bytes) -> bool:
    if b"\0" in data[:8192]:
        return False
    sample = data[:8192]
    odd = sum(1 for c in sample if c < 32 and c not in b"\t\n\r\x0c\x1b")
    return odd <= len(sample) // 100


def diff(a: Image, b: Image, dates: bool = False, text: bool = False) -> list[str]:
    """The differences between two images, as lines; [] when they hold the same
    files. Volumes pair by device name (an image with one volume pairs with the
    other's one)."""
    import difflib

    out = []
    if len(a.volumes) == 1 and len(b.volumes) == 1:
        pairs = [(a.volumes[0], b.volumes[0])]
    else:
        names = [v.name for v in a.volumes] + [v.name for v in b.volumes if v.name not in [x.name for x in a.volumes]]
        pairs = []
        for n in names:
            va = next((v for v in a.volumes if v.name == n), None)
            vb = next((v for v in b.volumes if v.name == n), None)
            if va is None:
                out.append(f"+ {n}: (a partition only in {os.path.basename(b.path)})")
            elif vb is None:
                out.append(f"- {n}: (a partition only in {os.path.basename(a.path)})")
            else:
                pairs.append((va, vb))
    for va, vb in pairs:
        title = va.name if va.name == vb.name else f"{va.name} / {vb.name}"
        if va.error or vb.error:
            out.append(f"! {title}: can't be read: {va.error or vb.error}")
            continue
        ta, tb = _tree(a, va), _tree(b, vb)
        lines = []
        for key in sorted(set(ta) | set(tb)):
            if key not in tb:
                lines.append(f"- {ta[key][0]}" + ("/" if ta[key][1].is_dir else ""))
                continue
            if key not in ta:
                lines.append(f"+ {tb[key][0]}" + ("/" if tb[key][1].is_dir else ""))
                continue
            (pa, ea), (pb, eb) = ta[key], tb[key]
            what = []
            if ea.is_dir != eb.is_dir:
                what.append("drawer" if eb.is_dir else "file")
            elif not ea.is_dir:
                if ea.size != eb.size:
                    what.append(f"size {ea.size} -> {eb.size}")
                else:
                    da, db = a.backend(va).read(pa.split("/")), b.backend(vb).read(pb.split("/"))
                    if da != db:
                        what.append("content")
            if ea.protect != eb.protect:
                what.append(f"protection {protect_str(ea.protect)} -> {protect_str(eb.protect)}")
            if ea.comment != eb.comment:
                what.append(f"comment {ea.comment!r} -> {eb.comment!r}")
            if dates and round(ea.date, 2) != round(eb.date, 2):
                what.append(f"date {date_str(ea.date)} -> {date_str(eb.date)}")
            if pa != pb:
                what.append(f"name {pa} -> {pb}")
            if not what:
                continue
            lines.append(f"~ {pb}" + ("/" if eb.is_dir else "") + f" ({', '.join(what)})")
            if text and not ea.is_dir and not eb.is_dir and ("content" in what or ea.size != eb.size):
                da, db = a.backend(va).read(pa.split("/")), b.backend(vb).read(pb.split("/"))
                if _is_text(da) and _is_text(db):
                    lines.extend("    " + ln.rstrip("\n") for ln in difflib.unified_diff(
                        da.decode("latin-1").splitlines(True), db.decode("latin-1").splitlines(True),
                        f"{va.name}:{pa}", f"{vb.name}:{pb}", n=2))
        if lines:
            out.append(f"{title}:")
            out.extend("  " + ln for ln in lines)
    return out


# ----------------------------------------------------------------- versions

VERSION_DRAWERS = ("c", "l", "libs", "devs", "classes")
VERSION_SUFFIXES = (".library", ".device", ".datatype", ".class", ".gadget", ".image", ".resource", "-handler")
HUNK = b"\0\0\x03\xf3"


def version_string(data: bytes) -> str:
    """The $VER: string of a program, without "$VER: "; "" if it has none."""
    i = data.find(b"$VER:")
    if i < 0:
        return ""
    end = i + 5
    while end < len(data) and data[end] not in b"\0\r\n" and end - i < 200:
        end += 1
    return data[i + 5:end].decode("latin-1").strip()


def is_versioned(parts: list[str]) -> bool:
    """A command, library, device, handler, datatype or class: anything in C, L,
    Libs, Devs or Classes, and files named like libraries and handlers elsewhere."""
    name = parts[-1].lower()
    if name.endswith(".info"):
        return False
    return parts[0].lower() in VERSION_DRAWERS or name.endswith(VERSION_SUFFIXES)


def versions(img: Image, volumes: list[str] | None = None) -> list[tuple[str, str]]:
    """(DH0:Libs/x.library, "x.library 40.1 (1.1.93)") for every program
    :func:`is_versioned` picks on the image (or on ``volumes``)."""
    out = []
    for vol in img.volumes:
        if vol.error or (volumes is not None and vol.name not in volumes):
            continue
        b = img.backend(vol)
        for parts, e in walk(b):
            if e.is_dir or not is_versioned(parts):
                continue
            data = b.read(parts)
            if data[:4] == HUNK:
                out.append((f"{vol.name}:{'/'.join(parts)}", version_string(data) or "(no $VER)"))
    return out


def version_lines(found: list[tuple[str, str]]) -> list[str]:
    width = max((len(p) for p, _ in found), default=0)
    return [f"{p.ljust(width)}  {v}" for p, v in found]


# ----------------------------------------------------------------- build manifest


def snapshot(image: str, partitions: list[str]) -> dict:
    """(partition, lower path) -> (partition:path, is_dir, size, protection, date,
    comment) for every file and drawer on the target's partitions."""
    from .amigafs.adfs import AdfsBackend

    out = {}
    for part in partitions:
        try:
            b = AdfsBackend(image, part=part, read_only=True)
        except AmigaFSError:
            continue
        try:
            for p, e in walk(b):
                path = "/".join(p)
                out[(part, path.lower())] = (f"{part}:{path}", e.is_dir, e.size, e.protect, round(e.date, 2), e.comment)
        finally:
            b.close()
    return out


def changes(before: dict, after: dict) -> list[str]:
    """What a step did: "+ DH0:C/Tool" (new), "~ DH0:S/Startup-Sequence" (changed:
    size, date, protection or comment), "- DH0:Old" (deleted)."""
    out = []
    for key in sorted(set(before) | set(after)):
        a, b = before.get(key), after.get(key)
        if a is None:
            out.append(f"+ {b[0]}" + ("/" if b[1] else ""))
        elif b is None:
            out.append(f"- {a[0]}" + ("/" if a[1] else ""))
        elif not b[1] and a[1:] != b[1:]:  # a drawer's date changes with its contents
            out.append(f"~ {b[0]}")
    return out


class BuildManifest:
    """What each step of a build put on the target, and the versions of the
    programs it ends up with, written to a text file beside the image."""

    def __init__(self, image: str, partitions: list[str], path: str):
        self.image, self.partitions, self.path = image, partitions, path
        self.before = None  # the target before the next step (start)
        self.steps: dict[int, list[str] | None] = {}  # result index -> changes (None: not known)

    def start(self):
        """The target as the first step to run finds it: new, or restored from the step cache."""
        self.before = snapshot(self.image, self.partitions)

    def step(self, index: int):
        after = snapshot(self.image, self.partitions)
        self.steps[index] = changes(self.before, after)
        self.before = after

    def record(self, index: int, found: list[str] | None):
        """A step restored from the step cache: the changes stored with it."""
        self.steps[index] = found

    def write(self, results: list, total: int):
        lines = [f"# buildhdf manifest of {os.path.basename(self.image)}",
                 f"# written {time.strftime('%Y-%m-%d %H:%M:%S')}", ""]
        for i, r in enumerate(results):
            lines.append(f"[{i + 1}/{total}] {r.name}: {r.status}"
                         + (" (from the step cache)" if getattr(r, "cached", False) else "")
                         + (f" ({r.message.splitlines()[0]})" if r.message and r.status != "ok" else ""))
            found = self.steps.get(i, [])
            lines.extend(["  (its changes were not recorded)"] if found is None else ["  " + c for c in found])
        if len(results) < total:
            lines.append(f"(steps {len(results) + 1} to {total} did not run)")
        with Image(self.image) as img:
            found = versions(img, self.partitions)
        lines += ["", "Versions"] + version_lines(found)
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
