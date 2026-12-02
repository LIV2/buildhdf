"""Volume backends: the storage behind one Amiga volume.

Paths given to a backend are lists of name components, relative to the
volume root, with ``/`` parent steps already resolved. Names are matched
case-insensitively and stored case-preserving, as on AmigaDOS.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass, field

# dos.library error codes (dos/dos.h)
ERROR_OBJECT_IN_USE = 202
ERROR_OBJECT_EXISTS = 203
ERROR_DIR_NOT_FOUND = 204
ERROR_OBJECT_NOT_FOUND = 205
ERROR_BAD_TEMPLATE = 114
ERROR_OBJECT_WRONG_TYPE = 212
ERROR_INVALID_COMPONENT_NAME = 210
ERROR_DIRECTORY_NOT_EMPTY = 216
ERROR_DEVICE_NOT_MOUNTED = 218
ERROR_DISK_FULL = 221
ERROR_DELETE_PROTECTED = 222
ERROR_WRITE_PROTECTED = 223
ERROR_READ_PROTECTED = 224
ERROR_NOT_A_DOS_DISK = 225
ERROR_NOT_IMPLEMENTED = 236

FIBF_DELETE = 1 << 0  # rwed bits are inverted: set = denied
FIBF_EXECUTE = 1 << 1
FIBF_WRITE = 1 << 2
FIBF_READ = 1 << 3
FIBF_ARCHIVE = 1 << 4
FIBF_PURE = 1 << 5
FIBF_SCRIPT = 1 << 6
FIBF_HOLD = 1 << 7

ST_USERDIR = 2
ST_FILE = -3


class AmigaFSError(Exception):
    def __init__(self, code: int, msg: str):
        self.code = code
        self.msg = msg
        super().__init__(f"{msg} (DOS error {code})")


@dataclass
class Entry:
    name: str
    is_dir: bool
    size: int = 0
    protect: int = 0
    date: float = field(default_factory=time.time)  # Unix seconds
    comment: str = ""

    @property
    def entry_type(self) -> int:
        return ST_USERDIR if self.is_dir else ST_FILE


class Backend:
    """Interface. ``label`` is the volume name (no colon)."""

    label: str = ""
    read_only: bool = False

    def stat(self, parts: list[str]) -> Entry | None: ...
    def listdir(self, parts: list[str]) -> list[Entry]: ...
    def read(self, parts: list[str]) -> bytes: ...
    def write(self, parts: list[str], data: bytes, protect=0, date=None, comment="") -> None: ...
    def mkdir(self, parts: list[str], protect=0, date=None, comment="") -> None: ...
    def delete(self, parts: list[str], recursive: bool = False) -> None: ...
    def rename(self, src: list[str], dst: list[str]) -> None: ...
    def set_meta(self, parts: list[str], protect=None, date=None, comment=None) -> None: ...
    def free_bytes(self) -> int: ...
    def relabel(self, name: str) -> None: ...

    def flush(self) -> None:
        pass

    def close(self) -> None:
        pass

    def suspend(self) -> None:
        """Release the storage for another program (see vamos runner)."""

    def resume(self) -> None:
        """Take the storage back after :meth:`suspend`."""

    def real_parts(self, parts: list[str]) -> list[str]:
        """Path components with their stored spelling."""
        out = []
        for i in range(len(parts)):
            e = self.stat(parts[: i + 1])
            out.append(e.name if e else parts[i])
        return out

    def check_writable(self):
        if self.read_only:
            raise AmigaFSError(ERROR_WRITE_PROTECTED, f"volume {self.label}: is write-protected")


# --------------------------------------------------------------- RAM disk


@dataclass
class _RamNode:
    name: str
    is_dir: bool
    data: bytes = b""
    protect: int = 0
    date: float = field(default_factory=time.time)
    comment: str = ""
    children: dict = field(default_factory=dict)  # lower name -> node

    def entry(self) -> Entry:
        return Entry(self.name, self.is_dir, len(self.data), self.protect, self.date, self.comment)


class RamBackend(Backend):
    def __init__(self, label="Ram Disk", size=64 * 1024 * 1024):
        self.label = label
        self.size = size
        self.root = _RamNode(label, True)

    def _node(self, parts):
        node = self.root
        for p in parts:
            if not node.is_dir:
                return None
            node = node.children.get(p.lower())
            if node is None:
                return None
        return node

    def _parent(self, parts):
        if not parts:
            raise AmigaFSError(ERROR_OBJECT_WRONG_TYPE, "the volume root has no parent")
        parent = self._node(parts[:-1])
        if parent is None or not parent.is_dir:
            raise AmigaFSError(ERROR_DIR_NOT_FOUND, f"directory not found: {'/'.join(parts[:-1])}")
        return parent

    def stat(self, parts):
        n = self._node(parts)
        return n.entry() if n else None

    def listdir(self, parts):
        n = self._node(parts)
        if n is None or not n.is_dir:
            raise AmigaFSError(ERROR_DIR_NOT_FOUND, f"directory not found: {'/'.join(parts)}")
        return [c.entry() for c in n.children.values()]

    def read(self, parts):
        n = self._node(parts)
        if n is None or n.is_dir:
            raise AmigaFSError(ERROR_OBJECT_NOT_FOUND, f"file not found: {'/'.join(parts)}")
        return n.data

    def write(self, parts, data, protect=0, date=None, comment=""):
        parent = self._parent(parts)
        old = parent.children.get(parts[-1].lower())
        if old is not None and old.is_dir:
            raise AmigaFSError(ERROR_OBJECT_WRONG_TYPE, f"is a directory: {'/'.join(parts)}")
        name = old.name if old else parts[-1]
        parent.children[name.lower()] = _RamNode(name, False, bytes(data), protect, date or time.time(), comment)

    def mkdir(self, parts, protect=0, date=None, comment=""):
        parent = self._parent(parts)
        if parts[-1].lower() in parent.children:
            raise AmigaFSError(ERROR_OBJECT_EXISTS, f"object exists: {'/'.join(parts)}")
        parent.children[parts[-1].lower()] = _RamNode(parts[-1], True, protect=protect, date=date or time.time(), comment=comment)

    def delete(self, parts, recursive=False):
        parent = self._parent(parts)
        n = parent.children.get(parts[-1].lower())
        if n is None:
            raise AmigaFSError(ERROR_OBJECT_NOT_FOUND, f"not found: {'/'.join(parts)}")
        if n.is_dir and n.children and not recursive:
            raise AmigaFSError(ERROR_DIRECTORY_NOT_EMPTY, f"directory not empty: {'/'.join(parts)}")
        del parent.children[parts[-1].lower()]

    def rename(self, src, dst):
        sp = self._parent(src)
        n = sp.children.get(src[-1].lower())
        if n is None:
            raise AmigaFSError(ERROR_OBJECT_NOT_FOUND, f"not found: {'/'.join(src)}")
        dp = self._parent(dst)
        if dst[-1].lower() in dp.children and dp.children[dst[-1].lower()] is not n:
            raise AmigaFSError(ERROR_OBJECT_EXISTS, f"object exists: {'/'.join(dst)}")
        del sp.children[src[-1].lower()]
        n.name = dst[-1]
        dp.children[dst[-1].lower()] = n

    def set_meta(self, parts, protect=None, date=None, comment=None):
        n = self._node(parts)
        if n is None:
            raise AmigaFSError(ERROR_OBJECT_NOT_FOUND, f"not found: {'/'.join(parts)}")
        if protect is not None:
            n.protect = protect
        if date is not None:
            n.date = date
        if comment is not None:
            n.comment = comment

    def _used(self, node):
        return len(node.data) + sum(self._used(c) for c in node.children.values())

    def free_bytes(self):
        return max(0, self.size - self._used(self.root))

    def relabel(self, name):
        self.label = name


# ---------------------------------------------------- host directory


class HostDirBackend(Backend):
    """A host directory as an Amiga volume. Protection bits and comments are
    not stored; dates come from the host mtime."""

    def __init__(self, path, label=None, read_only=True):
        self.path = os.path.abspath(os.path.expanduser(path))
        if not os.path.isdir(self.path):
            raise AmigaFSError(ERROR_DIR_NOT_FOUND, f"host directory not found: {self.path}")
        self.label = label or os.path.basename(self.path.rstrip("/")) or "Host"
        self.read_only = read_only

    def _host(self, parts, must_exist=True):
        cur = self.path
        for i, p in enumerate(parts):
            try:
                names = os.listdir(cur)
            except (NotADirectoryError, FileNotFoundError):
                return None
            match = next((n for n in names if n.lower() == p.lower()), None)
            if match is None:
                if must_exist or i < len(parts) - 1:
                    return None
                match = p
            cur = os.path.join(cur, match)
        return cur

    def _entry(self, host, name):
        st = os.stat(host)
        isdir = os.path.isdir(host)
        return Entry(name, isdir, 0 if isdir else st.st_size, 0, st.st_mtime, "")

    def stat(self, parts):
        h = self._host(parts)
        if h is None or not os.path.exists(h):
            return None
        return self._entry(h, os.path.basename(h) if parts else self.label)

    def listdir(self, parts):
        h = self._host(parts)
        if h is None or not os.path.isdir(h):
            raise AmigaFSError(ERROR_DIR_NOT_FOUND, f"directory not found: {'/'.join(parts)}")
        return [self._entry(os.path.join(h, n), n) for n in sorted(os.listdir(h))]

    def read(self, parts):
        h = self._host(parts)
        if h is None or not os.path.isfile(h):
            raise AmigaFSError(ERROR_OBJECT_NOT_FOUND, f"file not found: {'/'.join(parts)}")
        with open(h, "rb") as f:
            return f.read()

    def write(self, parts, data, protect=0, date=None, comment=""):
        self.check_writable()
        h = self._host(parts, must_exist=False)
        if h is None:
            raise AmigaFSError(ERROR_DIR_NOT_FOUND, f"directory not found: {'/'.join(parts[:-1])}")
        with open(h, "wb") as f:
            f.write(data)
        if date:
            os.utime(h, (date, date))

    def mkdir(self, parts, protect=0, date=None, comment=""):
        self.check_writable()
        if self.stat(parts):
            raise AmigaFSError(ERROR_OBJECT_EXISTS, f"object exists: {'/'.join(parts)}")
        h = self._host(parts, must_exist=False)
        if h is None:
            raise AmigaFSError(ERROR_DIR_NOT_FOUND, f"directory not found: {'/'.join(parts[:-1])}")
        os.mkdir(h)

    def delete(self, parts, recursive=False):
        self.check_writable()
        h = self._host(parts)
        if h is None:
            raise AmigaFSError(ERROR_OBJECT_NOT_FOUND, f"not found: {'/'.join(parts)}")
        if os.path.isdir(h):
            if recursive:
                import shutil

                shutil.rmtree(h)
            elif os.listdir(h):
                raise AmigaFSError(ERROR_DIRECTORY_NOT_EMPTY, f"directory not empty: {'/'.join(parts)}")
            else:
                os.rmdir(h)
        else:
            os.remove(h)

    def rename(self, src, dst):
        self.check_writable()
        hs = self._host(src)
        hd = self._host(dst, must_exist=False)
        if hs is None:
            raise AmigaFSError(ERROR_OBJECT_NOT_FOUND, f"not found: {'/'.join(src)}")
        if hd is None:
            raise AmigaFSError(ERROR_DIR_NOT_FOUND, f"directory not found: {'/'.join(dst[:-1])}")
        os.rename(hs, hd)

    def set_meta(self, parts, protect=None, date=None, comment=None):
        self.check_writable()
        h = self._host(parts)
        if h is None:
            raise AmigaFSError(ERROR_OBJECT_NOT_FOUND, f"not found: {'/'.join(parts)}")
        if date is not None:
            os.utime(h, (date, date))

    def free_bytes(self):
        st = os.statvfs(self.path)
        return st.f_bavail * st.f_frsize

    def relabel(self, name):
        self.label = name
