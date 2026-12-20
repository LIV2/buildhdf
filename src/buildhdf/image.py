"""Looking inside images: the partitions of a hardfile, an ADF or an ISO, and
Amiga paths in them (``buildhdf ls``, ``cat`` and ``get``).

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
