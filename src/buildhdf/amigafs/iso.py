"""Read-only ISO 9660 volumes (AmigaOS CDs), through pycdlib.

Amiga CDs usually record long, mixed-case names directly in the ISO 9660
directory (``Install/StartHere;1``), which pycdlib reads fine. The ``;1``
version suffix is stripped. The volume name is the primary volume
descriptor's volume identifier.
"""

from __future__ import annotations

import calendar
import io
import os

import pycdlib

from .backend import (
    ERROR_DIR_NOT_FOUND,
    ERROR_OBJECT_NOT_FOUND,
    ERROR_OBJECT_WRONG_TYPE,
    ERROR_WRITE_PROTECTED,
    AmigaFSError,
    Backend,
    Entry,
)


def _name(rec) -> str:
    n = rec.file_identifier().decode("latin-1")
    if ";" in n:
        n = n.rsplit(";", 1)[0]
    if n.endswith(".") and not rec.is_dir():
        n = n[:-1]  # "NAME." for files without extension
    return n


def _date(rec) -> float:
    d = rec.date
    try:
        t = calendar.timegm((1900 + d.years_since_1900, d.month, d.day_of_month, d.hour, d.minute, d.second, 0, 0, 0))
        return t - d.gmtoffset * 15 * 60
    except (ValueError, OverflowError):
        return 0.0


class IsoBackend(Backend):
    def __init__(self, path: str):
        self.path = os.path.abspath(os.path.expanduser(path))
        self.iso = pycdlib.PyCdlib()
        try:
            self.iso.open(self.path)
        except Exception as e:
            raise AmigaFSError(ERROR_OBJECT_NOT_FOUND, f"cannot open ISO {self.path}: {e}") from None
        self.label = self.iso.pvd.volume_identifier.decode("latin-1").strip(" \0") or "CD0"
        self.read_only = True
        self._dirs: dict[str, dict[str, tuple[str, object]]] = {}  # iso dir path -> lower name -> (name, rec)

    def _children(self, iso_dir: str):
        if iso_dir not in self._dirs:
            table = {}
            for rec in self.iso.list_children(iso_path=iso_dir):
                if rec.is_dot() or rec.is_dotdot():
                    continue
                n = _name(rec)
                table[n.lower()] = (n, rec)
            self._dirs[iso_dir] = table
        return self._dirs[iso_dir]

    def _find(self, parts):
        """Return (iso_path, record or None for the root, name)."""
        iso_dir = "/"
        rec = None
        name = self.label
        for i, p in enumerate(parts):
            if rec is not None and not rec.is_dir():
                return None
            hit = self._children(iso_dir).get(p.lower())
            if hit is None:
                return None
            name, rec = hit
            iso_dir = iso_dir.rstrip("/") + "/" + rec.file_identifier().decode("latin-1")
        return iso_dir, rec, name

    def _entry(self, rec, name) -> Entry:
        if rec is None:
            return Entry(self.label, True)
        return Entry(name, rec.is_dir(), 0 if rec.is_dir() else rec.data_length, 0, _date(rec), "")

    def stat(self, parts):
        hit = self._find(parts)
        return None if hit is None else self._entry(hit[1], hit[2])

    def listdir(self, parts):
        hit = self._find(parts)
        if hit is None or (hit[1] is not None and not hit[1].is_dir()):
            raise AmigaFSError(ERROR_DIR_NOT_FOUND, f"{self.label}:{'/'.join(parts)}: directory not found")
        return [self._entry(rec, n) for n, rec in self._children(hit[0]).values()]

    def read(self, parts):
        hit = self._find(parts)
        if hit is None:
            raise AmigaFSError(ERROR_OBJECT_NOT_FOUND, f"{self.label}:{'/'.join(parts)} not found")
        if hit[1] is None or hit[1].is_dir():
            raise AmigaFSError(ERROR_OBJECT_WRONG_TYPE, f"{self.label}:{'/'.join(parts)} is a directory")
        buf = io.BytesIO()
        self.iso.get_file_from_iso_fp(buf, iso_path=hit[0])
        return buf.getvalue()

    def _ro(self, *a, **k):
        raise AmigaFSError(ERROR_WRITE_PROTECTED, f"volume {self.label}: is a CD (read-only)")

    write = mkdir = delete = rename = set_meta = relabel = _ro

    def free_bytes(self):
        return 0

    def close(self):
        if self.iso is not None:
            self.iso.close()
            self.iso = None
