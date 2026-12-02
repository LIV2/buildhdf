"""OFS/FFS and PFS3 volumes inside .adf / .hdf images, through amitools.fs."""

from __future__ import annotations

import os
import time

import amitools.fs.FSError as FSE
from amitools.fs.VolumeFactory import open_volume
from amitools.fs.blkdev.BlkDevFactory import BlkDevFactory
from amitools.fs.FSError import FSError
from amitools.fs.FSString import FSString
from amitools.fs.MetaInfo import MetaInfo
from amitools.fs.TimeStamp import TimeStamp, amiga_epoch

from .backend import (
    ERROR_DIR_NOT_FOUND,
    ERROR_DIRECTORY_NOT_EMPTY,
    ERROR_DISK_FULL,
    ERROR_INVALID_COMPONENT_NAME,
    ERROR_NOT_A_DOS_DISK,
    ERROR_WRITE_PROTECTED,
    ERROR_OBJECT_EXISTS,
    ERROR_OBJECT_NOT_FOUND,
    ERROR_OBJECT_WRONG_TYPE,
    AmigaFSError,
    Backend,
    Entry,
)

# amitools FSError codes -> DOS error codes
_FS_ERRORS = {
    FSE.NO_FREE_BLOCKS: ERROR_DISK_FULL,
    FSE.NAME_ALREADY_EXISTS: ERROR_OBJECT_EXISTS,
    FSE.FILE_NOT_FOUND: ERROR_OBJECT_NOT_FOUND,
    FSE.INVALID_PARENT_DIRECTORY: ERROR_DIR_NOT_FOUND,
    FSE.DELETE_NOT_ALLOWED: ERROR_DIRECTORY_NOT_EMPTY,
    FSE.INVALID_FILE_NAME: ERROR_INVALID_COMPONENT_NAME,
    FSE.INVALID_VOLUME_NAME: ERROR_INVALID_COMPONENT_NAME,
    FSE.VOLUME_READ_ONLY: ERROR_WRITE_PROTECTED,
}


def _dos_code(e: FSError) -> int:
    return _FS_ERRORS.get(getattr(e, "code", None), ERROR_OBJECT_WRONG_TYPE)


def _ts(date: float | None) -> TimeStamp:
    # TimeStamp.from_secs() drops the 1/50 s ticks, so build it from the parts
    if date is None:
        date = time.time()
    total = max(0, round((date - amiga_epoch) * 50))
    return TimeStamp(total // (50 * 60 * 60 * 24), (total // (50 * 60)) % (60 * 24), total % (50 * 60))


class AdfsBackend(Backend):
    def __init__(self, image: str, part: str | None = None, read_only: bool = True):
        self.image = os.path.abspath(os.path.expanduser(image))
        self.part = part
        self.vol = None
        self._open(read_only)
        self.read_only = bool(read_only or getattr(self.blkdev, "read_only", False))
        self.label = self.vol.get_volume_name().get_unicode()

    def _open(self, read_only):
        options = {"part": self.part} if self.part is not None else None
        try:
            self.blkdev = BlkDevFactory().open(self.image, read_only=read_only, options=options)
        except (IOError, OSError, FSError) as e:
            raise AmigaFSError(ERROR_NOT_A_DOS_DISK, f"cannot open {self.image}: {e}") from None
        # OFS/FFS or PFS3, whichever the partition's boot block says
        try:
            self.vol = open_volume(self.blkdev)
        except FSError as e:
            self.blkdev.close()
            self.vol = None
            raise AmigaFSError(ERROR_NOT_A_DOS_DISK, f"{self.image}: not a DOS volume: {e}") from None

    def suspend(self):
        """Close the image so another program (vamos) can use it."""
        self.close()

    def resume(self):
        """Reopen after :meth:`suspend`; the label may have been changed meanwhile."""
        if self.vol is None:
            self._open(self.read_only)

    def __repr__(self):
        return f"AdfsBackend({self.label!r}, {self.image}{'' if self.part is None else ':' + str(self.part)})"

    # ------------------------------------------------------------- helpers

    def _node(self, parts):
        if not parts:
            return self.vol.get_root_dir()
        try:
            return self.vol.get_path_name(FSString("/".join(parts)))
        except FSError:
            return None

    def _need(self, parts):
        n = self._node(parts)
        if n is None:
            raise AmigaFSError(ERROR_OBJECT_NOT_FOUND, f"{self.label}:{'/'.join(parts)} not found")
        return n

    def _parent_dir(self, parts):
        if not parts:
            raise AmigaFSError(ERROR_OBJECT_WRONG_TYPE, "the volume root has no parent")
        p = self._node(parts[:-1])
        if p is None or not p.is_dir():
            raise AmigaFSError(ERROR_DIR_NOT_FOUND, f"{self.label}:{'/'.join(parts[:-1])}: directory not found")
        return p

    @staticmethod
    def _entry(node, name=None) -> Entry:
        mi = node.get_meta_info()
        comment = mi.get_comment()
        ts = mi.get_mod_ts()
        is_dir = node.is_dir()
        return Entry(
            name if name is not None else node.name.name.get_unicode(),
            is_dir,
            0 if is_dir else node.get_size(),
            mi.get_protect() or 0,
            ts.get_secsf() + amiga_epoch if ts else 0.0,
            comment.get_unicode() if comment else "",
        )

    @staticmethod
    def _meta(protect, date, comment) -> MetaInfo:
        return MetaInfo(protect=protect or 0, mod_ts=_ts(date), comment=FSString(comment) if comment else None)

    def _wrap(self, what, fn):
        try:
            return fn()
        except FSError as e:
            raise AmigaFSError(_dos_code(e), f"{self.label}: {what}: {e}") from None

    # ----------------------------------------------------------------- API

    def stat(self, parts):
        n = self._node(parts)
        if n is None:
            return None
        return self._entry(n, self.label if not parts else None)

    def listdir(self, parts):
        n = self._node(parts)
        if n is None or not n.is_dir():
            raise AmigaFSError(ERROR_DIR_NOT_FOUND, f"{self.label}:{'/'.join(parts)}: directory not found")
        n.ensure_entries()
        return [self._entry(e) for e in n.get_entries()]

    def read(self, parts):
        n = self._need(parts)
        if n.is_dir():
            raise AmigaFSError(ERROR_OBJECT_WRONG_TYPE, f"{self.label}:{'/'.join(parts)} is a directory")
        data = bytes(self._wrap("read", n.get_file_data))
        n.flush()
        return data

    def write(self, parts, data, protect=0, date=None, comment=""):
        self.check_writable()
        parent = self._parent_dir(parts)
        old = self._node(parts)
        name = parts[-1]
        if old is not None:
            if old.is_dir():
                raise AmigaFSError(ERROR_OBJECT_WRONG_TYPE, f"{self.label}:{'/'.join(parts)} is a directory")
            name = old.name.name.get_unicode()
            self._wrap("replace", lambda: old.delete())
        node = self._wrap("write", lambda: parent.create_file(FSString(name), bytes(data), self._meta(protect, date, comment)))
        node.flush()

    def mkdir(self, parts, protect=0, date=None, comment=""):
        self.check_writable()
        parent = self._parent_dir(parts)
        if self._node(parts) is not None:
            raise AmigaFSError(ERROR_OBJECT_EXISTS, f"{self.label}:{'/'.join(parts)} exists")
        self._wrap("makedir", lambda: parent.create_dir(FSString(parts[-1]), self._meta(protect, date, comment)))

    def delete(self, parts, recursive=False):
        self.check_writable()
        n = self._need(parts)
        if n.is_dir() and not recursive:
            n.ensure_entries()
            if n.get_entries():
                raise AmigaFSError(ERROR_DIRECTORY_NOT_EMPTY, f"{self.label}:{'/'.join(parts)} is not empty")
        self._wrap("delete", lambda: n.delete(all=recursive))

    def rename(self, src, dst):
        self.check_writable()
        self._need(src)
        self._parent_dir(dst)
        if self._node(dst) is not None:
            raise AmigaFSError(ERROR_OBJECT_EXISTS, f"{self.label}:{'/'.join(dst)} exists")
        self._wrap("rename", lambda: self.vol.rename(FSString("/".join(src)), FSString("/".join(dst))))

    def set_meta(self, parts, protect=None, date=None, comment=None):
        self.check_writable()
        n = self._need(parts)
        if protect is not None:
            self._wrap("protect", lambda: n.change_protect(protect))
        if comment is not None:
            self._wrap("comment", lambda: n.change_comment(FSString(comment)))
        if date is not None:
            self._wrap("date", lambda: n.change_mod_ts(_ts(date)))

    def free_bytes(self):
        return self.vol.get_free_blocks() * self.blkdev.block_bytes

    def relabel(self, name):
        self.check_writable()
        self._wrap("relabel", lambda: self.vol.relabel(FSString(name)))
        self.label = name

    def flush(self):
        self.blkdev.flush()

    def close(self):
        if self.vol is not None:
            self.vol.close()
            self.blkdev.close()
            self.vol = None
