"""Read-only ISO 9660 volumes (AmigaOS CDs), through pycdlib.

Amiga CDs usually record long, mixed-case names directly in the ISO 9660
directory (``Install/StartHere;1``), which pycdlib reads fine. The ``;1``
version suffix is stripped. CDs with Rock Ridge (the AmigaOS 3.9 CD, made with
MakeCD) have upper-case ISO names and the real ones in Rock Ridge NM records;
those are used. The volume name is the primary volume descriptor's volume
identifier.

Such CDs also carry Amiga "AS" records in the system use area: the protection
bits and the file comment. pycdlib stops at system use records it doesn't know
("Unknown SUSP record"), so they are taken out before it parses an area and
kept here (see :func:`_patch_pycdlib`).
"""

from __future__ import annotations

import calendar
import os

import pycdlib
from pycdlib import rockridge

from .backend import (
    ERROR_DIR_NOT_FOUND,
    ERROR_OBJECT_NOT_FOUND,
    ERROR_OBJECT_WRONG_TYPE,
    ERROR_WRITE_PROTECTED,
    AmigaFSError,
    Backend,
    Entry,
)


# ------------------------------------------------- Amiga "AS" system use records

_collecting: dict | None = None  # id(RockRidge) -> [record, protection, comment], while an ISO opens


def take_amiga_records(area: bytes, start: int = 0) -> tuple[bytes, list[bytes]]:
    """Split the Amiga "AS" entries out of a system use area: (the area without
    them, the AS entries). Entries are SIG(2) LEN(1) VERSION(1) DATA; scanning
    stops at an ST terminator or anything malformed, which is left as it is."""
    kept, found = [area[:start]], []
    off = start
    while off + 4 <= len(area):
        sig, ln = area[off:off + 2], area[off + 2]
        if ln < 4 or off + ln > len(area) or sig == b"ST":
            break
        (found if sig == b"AS" else kept).append(area[off:off + ln])
        off += ln
    kept.append(area[off:])
    return b"".join(kept), found


def parse_amiga_records(entries: list[bytes]) -> tuple[int | None, str]:
    """(protection, comment) from AS entries. FLAGS bit 0: a 4-byte protection
    (big-endian; the Amiga's HSPARWED bits in the low byte) follows; bit 1: a
    comment follows, its length byte counting itself; bit 2: the comment goes
    on in the next AS entry."""
    protection, comment = None, b""
    for e in entries:
        flags, p = e[4] if len(e) > 4 else 0, 5
        if flags & 1 and p + 4 <= len(e):
            protection = int.from_bytes(e[p:p + 4], "big")
            p += 4
        if flags & 2 and p < len(e):
            n = e[p]
            comment += e[p + 1:p + max(n, 1)]
    return protection, comment.decode("latin-1")


def _patch_pycdlib():
    """Wrap RockRidge.parse so AS entries are removed from each area (pycdlib
    would refuse them) and collected for the ISO being opened. Only reading uses
    this; nothing is written back."""
    parse = rockridge.RockRidge.parse
    if getattr(parse, "_buildhdf", False):
        return

    def parse_without_amiga_records(self, record, is_first_dir_record_of_root, bytes_to_skip, continuation,
                                    dr_name):
        record, found = take_amiga_records(record, bytes_to_skip)
        if found and _collecting is not None:
            _collecting.setdefault(id(self), [self, []])[1].extend(found)
        return parse(self, record, is_first_dir_record_of_root, bytes_to_skip, continuation, dr_name)

    parse_without_amiga_records._buildhdf = True
    rockridge.RockRidge.parse = parse_without_amiga_records


# ------------------------------------------------------------------- the backend


def _name(rec) -> str:
    rr = rec.rock_ridge
    if rr is not None:
        try:
            nm = rr.name()
        except Exception:
            nm = b""
        if nm:
            return nm.decode("latin-1")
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
        global _collecting
        self.path = os.path.abspath(os.path.expanduser(path))
        self.iso = pycdlib.PyCdlib()
        _patch_pycdlib()
        _collecting = {}
        try:
            self.iso.open(self.path)
        except Exception as e:
            raise AmigaFSError(ERROR_OBJECT_NOT_FOUND, f"cannot open ISO {self.path}: {e}") from None
        finally:
            # id(RockRidge) -> (protection, comment); the RockRidge objects live
            # as long as the ISO is open, so their ids stay theirs
            self._amiga = {k: parse_amiga_records(v[1]) for k, v in (_collecting or {}).items()}
            self._amiga_keep = [v[0] for v in (_collecting or {}).values()]
            _collecting = None
        self.label = self.iso.pvd.volume_identifier.decode("latin-1").strip(" \0") or "CD0"
        self.read_only = True
        self._dirs: dict[int, dict[str, tuple[str, object]]] = {}  # id(dir record) -> lower name -> (name, rec)

    def _dir(self, rec):
        """The directory record to list: a Rock Ridge child link (a directory moved
        for depth) points at the moved one."""
        rr = rec.rock_ridge
        moved = getattr(rr, "cl_to_moved_dr", None) if rr is not None else None
        return moved if moved is not None else rec

    @staticmethod
    def _hidden(rec) -> bool:
        """., .. and the relocated copy of a deep directory (Rock Ridge RE)."""
        if rec.is_dot() or rec.is_dotdot():
            return True
        rr = rec.rock_ridge
        return rr is not None and getattr(rr.dr_entries, "re_record", None) is not None

    def _is_dir(self, rec) -> bool:
        return self._dir(rec).is_dir()

    def _children(self, dir_rec):
        """{lower name: (name, record)}, from the records themselves: pycdlib's own
        path lookup encodes names as UTF-8, so Latin-1 ones ("español") fail."""
        key = id(dir_rec)
        if key not in self._dirs:
            table = {}
            for rec in self._dir(dir_rec).children:
                if not self._hidden(rec):
                    n = _name(rec)
                    table[n.lower()] = (n, rec)
            self._dirs[key] = table
        return self._dirs[key]

    def _find(self, parts):
        """Return (record, name); the record is None for the root."""
        rec, name = None, self.label
        cur = self.iso.pvd.root_directory_record()
        for p in parts:
            if rec is not None and not self._is_dir(rec):
                return None
            hit = self._children(cur)
            hit = hit.get(p.lower())
            if hit is None:
                return None
            name, rec = hit
            cur = rec
        return rec, name

    def _entry(self, rec, name) -> Entry:
        if rec is None:
            return Entry(self.label, True)
        is_dir = self._is_dir(rec)
        protection, comment = self._amiga.get(id(rec.rock_ridge), (None, "")) if rec.rock_ridge else (None, "")
        return Entry(name, is_dir, 0 if is_dir else rec.data_length, protection or 0, _date(rec), comment)

    def stat(self, parts):
        hit = self._find(parts)
        return None if hit is None else self._entry(*hit)

    def listdir(self, parts):
        hit = self._find(parts)
        if hit is None or (hit[0] is not None and not self._is_dir(hit[0])):
            raise AmigaFSError(ERROR_DIR_NOT_FOUND, f"{self.label}:{'/'.join(parts)}: directory not found")
        d = self.iso.pvd.root_directory_record() if hit[0] is None else hit[0]
        return [self._entry(rec, n) for n, rec in self._children(d).values()]

    def read(self, parts):
        hit = self._find(parts)
        if hit is None:
            raise AmigaFSError(ERROR_OBJECT_NOT_FOUND, f"{self.label}:{'/'.join(parts)} not found")
        rec = hit[0]
        if rec is None or self._is_dir(rec):
            raise AmigaFSError(ERROR_OBJECT_WRONG_TYPE, f"{self.label}:{'/'.join(parts)} is a directory")
        # a file's data is contiguous from its extent
        with open(self.path, "rb") as f:
            f.seek(rec.extent_location() * self.iso.logical_block_size)
            return f.read(rec.data_length)

    def _ro(self, *a, **k):
        raise AmigaFSError(ERROR_WRITE_PROTECTED, f"volume {self.label}: is a CD (read-only)")

    write = mkdir = delete = rename = set_meta = relabel = _ro

    def free_bytes(self):
        return 0

    def close(self):
        if self.iso is not None:
            self.iso.close()
            self.iso = None
