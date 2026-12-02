"""The Amiga name space: volumes, devices and assigns.

Path syntax: ``NAME:a/b/c``. NAME is an assign, a volume name or a device name
(matched in that order, case-insensitively). A path without a colon is
relative to the current directory. A leading ``:`` means the root of the
current directory's volume. An empty component (``a//b`` or a leading ``/``)
means the parent directory.
"""

from __future__ import annotations

from dataclasses import dataclass

from .backend import (
    ERROR_DEVICE_NOT_MOUNTED,
    ERROR_DIR_NOT_FOUND,
    ERROR_OBJECT_EXISTS,
    ERROR_OBJECT_NOT_FOUND,
    ERROR_OBJECT_WRONG_TYPE,
    AmigaFSError,
    Backend,
    Entry,
)


@dataclass
class Location:
    backend: Backend
    parts: list[str]

    @property
    def text(self) -> str:
        return f"{self.backend.label}:" + "/".join(self.parts)

    def child(self, name: str) -> "Location":
        return Location(self.backend, self.parts + [name])

    def parent(self) -> "Location":
        return Location(self.backend, self.parts[:-1])


def split_parts(rest: str, base: list[str] | None = None) -> list[str]:
    """Resolve a path (the part after the colon, or a relative path) against
    ``base`` (default: the volume root).

    AmigaDOS rules: every empty component is a parent step ("/x" is the parent's
    "x", "a//b" is "b"), except the one a trailing slash leaves after a name:
    "a/" is "a", "/" is the parent, "a//" is a's parent.
    """
    parts: list[str] = list(base or [])
    if rest == "":
        return parts
    comps = rest.split("/")
    if rest.endswith("/"):
        comps = comps[:-1]
    for comp in comps:
        if comp == "":
            if parts:
                parts.pop()
        else:
            parts.append(comp)
    return parts


class VFS:
    def __init__(self):
        self.volumes: dict[str, Backend] = {}  # lower volume label -> backend
        self.devices: dict[str, Backend] = {}  # lower device name -> backend
        self.assigns: dict[str, list[str]] = {}  # lower name -> list of target paths
        self.assign_names: dict[str, str] = {}  # lower -> spelling
        self.device_names: dict[int, str] = {}  # id(backend) -> device name
        self._tmpdir: str | None = None

    def tempdir(self) -> str:
        """A private host directory for images extracted from other volumes."""
        if self._tmpdir is None:
            import tempfile

            self._tmpdir = tempfile.mkdtemp(prefix="buildhdf-")
        return self._tmpdir

    def host_image(self, path: str, cwd: str = "", base_dir: str = ".") -> str:
        """A host file for an image given as a host path or as an Amiga path on
        a mounted volume (e.g. "AmigaOS3.2CD:ADF/Workbench3.2.adf"), which is
        then copied to the temporary directory."""
        import os
        import stat

        host = os.path.join(base_dir, os.path.expanduser(path))
        if os.path.isfile(host):
            return host
        try:
            if stat.S_ISBLK(os.stat(host).st_mode) or stat.S_ISCHR(os.stat(host).st_mode):
                return host  # a disk (target: disk:)
        except OSError:
            pass
        if ":" not in path:
            raise AmigaFSError(ERROR_OBJECT_NOT_FOUND, f"image {path} not found")
        loc = self.resolve(path, cwd)
        data = loc.backend.read(loc.parts)
        name = loc.parts[-1] if loc.parts else "image"
        dst = os.path.join(self.tempdir(), f"{len(os.listdir(self.tempdir()))}_{name}")
        with open(dst, "wb") as f:
            f.write(data)
        return dst

    # -------------------------------------------------------- mounting

    def mount(self, backend: Backend, device: str | None = None) -> Backend:
        self.volumes[backend.label.lower()] = backend
        if device:
            self.devices[device.lower()] = backend
            self.device_names[id(backend)] = device
        return backend

    def backends(self) -> list[Backend]:
        seen, out = set(), []
        for b in list(self.volumes.values()) + list(self.devices.values()):
            if id(b) not in seen:
                seen.add(id(b))
                out.append(b)
        return out

    def relabel(self, backend: Backend, name: str):
        old = backend.label.lower()
        backend.relabel(name)
        if self.volumes.get(old) is backend:
            del self.volumes[old]
        self.volumes[name.lower()] = backend

    def unmount(self, backend: Backend):
        """Remove a volume (e.g. a virtual floppy being ejected)."""
        for table in (self.volumes, self.devices):
            for k in [k for k, v in table.items() if v is backend]:
                del table[k]
        self.device_names.pop(id(backend), None)
        backend.close()

    def find_backend(self, name: str) -> Backend | None:
        """A mounted backend by device or volume name (with or without colon)."""
        key = name.rstrip(":").lower()
        return self.devices.get(key) or self.volumes.get(key)

    def close(self):
        for b in self.backends():
            b.close()
        if self._tmpdir is not None:
            import shutil

            shutil.rmtree(self._tmpdir, ignore_errors=True)
            self._tmpdir = None

    # --------------------------------------------------------- assigns

    def assign(self, name: str, targets: list[str] | str | None, add: bool = False):
        key = name.rstrip(":").lower()
        if targets is None:
            self.assigns.pop(key, None)
            self.assign_names.pop(key, None)
            return
        if isinstance(targets, str):
            targets = [targets]
        # assigns point at the resolved location, as AmigaDOS locks do
        resolved = [self.expand(t) for t in targets]
        if add and key in self.assigns:
            self.assigns[key].extend(resolved)
        else:
            self.assigns[key] = resolved
        self.assign_names[key] = name.rstrip(":")

    # ------------------------------------------------------ resolution

    def resolve(self, path: str, cwd: str = "", _depth: int = 0) -> Location:
        """Resolve to the first existing candidate (multi-assigns), or the first."""
        cands = self.candidates(path, cwd, _depth)
        for loc in cands:
            if loc.backend.stat(loc.parts) is not None:
                return loc
        return cands[0]

    def resolve_create(self, path: str, cwd: str = "") -> Location:
        """Location for creating an object: the first candidate whose parent exists."""
        cands = self.candidates(path, cwd)
        for loc in cands:
            if not loc.parts or loc.backend.stat(loc.parts[:-1]) is not None:
                return loc
        return cands[0]

    def candidates(self, path: str, cwd: str = "", _depth: int = 0) -> list[Location]:
        if _depth > 20:
            raise AmigaFSError(ERROR_OBJECT_NOT_FOUND, f"assign loop resolving {path!r}")
        if ":" not in path:
            if not cwd:
                raise AmigaFSError(ERROR_OBJECT_NOT_FOUND, f"relative path {path!r} without a current directory")
            base = self.resolve(cwd, "", _depth + 1)
            return [Location(base.backend, split_parts(path, base.parts))]
        name, rest = path.split(":", 1)
        if name == "":
            if not cwd:
                raise AmigaFSError(ERROR_OBJECT_NOT_FOUND, f"{path!r} without a current directory")
            base = self.resolve(cwd, "", _depth + 1)
            return [Location(base.backend, split_parts(rest.lstrip("/")))]
        key = name.lower()
        if key in self.assigns:
            out = []
            for target in self.assigns[key]:
                joined = _join(target, rest)
                out.extend(self.candidates(joined, cwd, _depth + 1))
            return out
        backend = self.volumes.get(key) or self.devices.get(key)
        if backend is None:
            raise AmigaFSError(ERROR_DEVICE_NOT_MOUNTED, f"volume or assign {name}: not mounted")
        return [Location(backend, split_parts(rest))]

    def is_mounted(self, name: str) -> bool:
        key = name.rstrip(":").lower()
        return key in self.assigns or key in self.volumes or key in self.devices

    def expand(self, path: str, cwd: str = "") -> str:
        """Full path with the volume name, e.g. "C:Mount" -> "Workbench:C/Mount"."""
        loc = self.resolve(path, cwd)
        parts = loc.backend.real_parts(loc.parts)
        return f"{loc.backend.label}:" + "/".join(parts)

    def device_of(self, backend: Backend) -> str | None:
        return self.device_names.get(id(backend))

    # ---------------------------------------------------- object queries

    def stat(self, path: str, cwd: str = "") -> Entry | None:
        try:
            loc = self.resolve(path, cwd)
        except AmigaFSError:
            return None
        return loc.backend.stat(loc.parts)

    def exists(self, path: str, cwd: str = "") -> int:
        e = self.stat(path, cwd)
        if e is None:
            return 0
        return 2 if e.is_dir else 1

    def listdir(self, path: str, cwd: str = "") -> list[Entry]:
        """Directory entries; for a multi-assign, the merged entries of all targets."""
        seen: dict[str, Entry] = {}
        found = False
        for loc in self.candidates(path, cwd):
            e = loc.backend.stat(loc.parts)
            if e is None or not e.is_dir:
                continue
            found = True
            for entry in loc.backend.listdir(loc.parts):
                seen.setdefault(entry.name.lower(), entry)
        if not found:
            raise AmigaFSError(ERROR_DIR_NOT_FOUND, f"directory {path} not found")
        return sorted(seen.values(), key=lambda e: e.name.lower())

    def read(self, path: str, cwd: str = "") -> bytes:
        loc = self.resolve(path, cwd)
        return loc.backend.read(loc.parts)

    # ---------------------------------------------------- modifications

    def write(self, path: str, data: bytes, cwd: str = "", **meta):
        loc = self.resolve_create(path, cwd)
        if not loc.parts:
            raise AmigaFSError(ERROR_OBJECT_WRONG_TYPE, f"{path}: is a volume")
        loc.backend.write(loc.parts, data, **meta)

    def mkdir(self, path: str, cwd: str = "", parents: bool = False, **meta) -> bool:
        """Create a directory. Returns False if it already existed."""
        loc = self.resolve_create(path, cwd)
        e = loc.backend.stat(loc.parts)
        if e is not None:
            if e.is_dir:
                return False
            raise AmigaFSError(ERROR_OBJECT_EXISTS, f"{path}: a file with that name exists")
        if parents:
            for i in range(1, len(loc.parts)):
                if loc.backend.stat(loc.parts[:i]) is None:
                    loc.backend.mkdir(loc.parts[:i])
        loc.backend.mkdir(loc.parts, **meta)
        return True

    def delete(self, path: str, cwd: str = "", recursive: bool = False):
        loc = self.resolve(path, cwd)
        if not loc.parts:
            raise AmigaFSError(ERROR_OBJECT_WRONG_TYPE, f"{path}: cannot delete a volume")
        loc.backend.delete(loc.parts, recursive=recursive)

    def rename(self, src: str, dst: str, cwd: str = ""):
        s = self.resolve(src, cwd)
        d = self.resolve_create(dst, cwd)
        if s.backend is not d.backend:
            raise AmigaFSError(ERROR_OBJECT_WRONG_TYPE, f"rename across volumes: {src} -> {dst}")
        if not s.parts or not d.parts:
            raise AmigaFSError(ERROR_OBJECT_WRONG_TYPE, "cannot rename a volume root")
        if [p.lower() for p in s.parts] == [p.lower() for p in d.parts]:
            if s.parts[-1] != d.parts[-1]:  # case-only rename
                s.backend.rename(s.parts, s.parts[:-1] + ["._buildhdf_tmp"])
                s.backend.rename(s.parts[:-1] + ["._buildhdf_tmp"], d.parts)
            return
        s.backend.rename(s.parts, d.parts)

    def set_meta(self, path: str, cwd: str = "", **meta):
        loc = self.resolve(path, cwd)
        loc.backend.set_meta(loc.parts, **meta)

    def free_bytes(self, path: str, cwd: str = "") -> int:
        return self.resolve(path, cwd).backend.free_bytes()

    def copy_entry(self, src: Location, dst: Location, recursive: bool = True, clone: bool = True, on_file=None,
                   transform=None):
        """Copy a file or directory tree between any two backends, merging into
        existing directories. ``on_file(src_loc, dst_loc, entry)`` is called
        before each file copy and may return False to skip it.
        ``transform(data) -> data`` is applied to file contents (e.g. unpacking)."""
        e = src.backend.stat(src.parts)
        if e is None:
            raise AmigaFSError(ERROR_OBJECT_NOT_FOUND, f"{src.text} not found")
        meta = dict(protect=e.protect, date=e.date, comment=e.comment) if clone else {}
        if e.is_dir:
            existing = dst.backend.stat(dst.parts)
            if existing is None:
                dst.backend.mkdir(dst.parts, **meta)
            elif not existing.is_dir:
                raise AmigaFSError(ERROR_OBJECT_EXISTS, f"{dst.text} is a file")
            if recursive:
                for child in src.backend.listdir(src.parts):
                    target_name = child.name
                    self.copy_entry(src.child(child.name), dst.child(target_name), True, clone, on_file, transform)
                # adding entries changed the new drawer's date: put the source's back
                if clone and existing is None and dst.parts and e.date:
                    try:
                        dst.backend.set_meta(dst.parts, date=e.date)
                    except AmigaFSError:
                        pass
            return
        if on_file is not None and on_file(src, dst, e) is False:
            return
        data = src.backend.read(src.parts)
        if transform is not None:
            data = transform(data)
        dst.backend.write(dst.parts, data, **meta)


def _join(target: str, rest: str) -> str:
    if not rest:
        return target
    if target.endswith(":") or target.endswith("/"):
        return target + rest
    return target + "/" + rest
