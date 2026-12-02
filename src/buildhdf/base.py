"""Base steps: copy an existing disk into the new target, without writing to it.

A build step with ``base:`` copies the files of a source (a hardfile, an ADF, an
ISO, a host directory or a url: archive) onto the target partitions, with their
protection bits, dates and comments. The source is opened read-only and is never
changed; the target is the new disk the build created. Later steps (installers,
url: packages, actions) then run on top of it, and a later base overwrites files
of earlier ones::

    step:
      - name: Base system
        base:
          image: media/workbench-322.hdf
          # part: DH0      one partition of the source (default: all of them)
          # to: DH0        the target partition it goes to (default: the same
          #                name, else the first target partition)
          # path: ""       a drawer inside the source, whose contents are copied
          # dest: ""       a drawer inside the target partition
      - base:              # a list copies several sources in one step
          - {image: base.hdf, part: DH1, to: Work}
          - {host: my-files, to: Work, dest: Stuff}

Without ``part:`` every partition of an RDB image goes to the target partition
with the same device name; a source partition without one is an error (name it
with ``part:``/``to:``). An ADF, ISO, host directory or archive is a single volume
and goes to ``to:`` (default: the first target partition).

The target partitions keep their own volume labels (from ``target: partition:``).
File system drivers in the source's RDB are not copied: name them in
``target: filesystem:`` (``image:``/``part:``/``path:`` can read them from the
same source image).
"""

from __future__ import annotations

import os

from .amigafs import AmigaFSError, Location, build_vfs
from .amigafs.adfs import AdfsBackend
from .amigafs.backend import RamBackend
from .amigafs.vfs import VFS, split_parts

SOURCE_KEYS = ("image", "iso", "host", "url")


class BaseError(ValueError):
    pass


def rdb_partitions(image: str) -> list[str] | None:
    """The device names of an RDB image's partitions, or None for an image
    without an RDB (an ADF, or a single-partition hardfile)."""
    from amitools.fs.blkdev.RawBlockDevice import RawBlockDevice
    from amitools.fs.rdb.RDisk import RDisk

    raw = RawBlockDevice(image, read_only=True)
    raw.open()
    try:
        rdisk = RDisk(raw)
        if rdisk.peek_block_size() is None:
            return None
        if rdisk.rdb.block_size != raw.block_bytes:
            raw.close()
            raw = RawBlockDevice(image, read_only=True, block_bytes=rdisk.rdb.block_size)
            raw.open()
            rdisk = RDisk(raw)
        if not rdisk.open():
            return None
        return [str(p.get_drive_name()) for p in rdisk.parts]
    finally:
        raw.close()


def _sources(step: dict) -> list[dict]:
    base = step["base"]
    items = base if isinstance(base, list) else [base]
    out = []
    for i, item in enumerate(items, 1):
        if isinstance(item, str):
            item = {"image": item}
        if not isinstance(item, dict) or sum(k in item for k in SOURCE_KEYS) != 1:
            raise BaseError(f"base {i}: needs one of {', '.join(SOURCE_KEYS)}")
        out.append(item)
    return out


class BaseCopier:
    def __init__(self, target_image: str, partitions: list[str], base_dir: str, log=print):
        self.target_image = os.path.abspath(target_image)
        self.partitions = partitions  # target device names, in order
        self.base_dir = base_dir
        self.log = log

    def _target_part(self, name: str | None, what: str) -> str:
        if name is None:
            return self.partitions[0]
        name = str(name).rstrip(":")
        for p in self.partitions:
            if p.lower() == name.lower():
                return p
        raise BaseError(f"{what}: the target has no partition {name} (it has {', '.join(self.partitions)})")

    def plan(self, spec: dict) -> list[tuple[dict, str]]:
        """(source volume spec, target partition) pairs for one base source."""
        src = {k: spec[k] for k in SOURCE_KEYS + ("sha256", "cache") if k in spec}
        if "image" in spec:
            path = os.path.join(self.base_dir, os.path.expanduser(str(spec["image"])))
            if not os.path.isfile(path):
                raise BaseError(f"base image {spec['image']} not found")
            if os.path.exists(self.target_image) and os.path.samefile(path, self.target_image):
                raise BaseError(f"base image {spec['image']} is the target itself")
            src["image"] = path
            if "part" in spec:
                return [({**src, "part": str(spec["part"])}, self._target_part(spec.get("to", spec["part"]), "base"))]
            parts = rdb_partitions(path)
            if parts:
                if "to" in spec and len(parts) > 1:
                    raise BaseError(f"base {spec['image']}: has {len(parts)} partitions "
                                     f"({', '.join(parts)}); with to: name one with part:")
                if "to" in spec:
                    return [({**src, "part": parts[0]}, self._target_part(spec["to"], "base"))]
                return [({**src, "part": p}, self._target_part(p, f"base {spec['image']} partition {p}"))
                        for p in parts]
        elif "part" in spec:
            raise BaseError("base: part: is only for image: sources")
        return [(src, self._target_part(spec.get("to"), "base"))]

    def copy(self, src_spec: dict, part: str, path: str = "", dest: str = "") -> tuple[int, int]:
        """Copy one source volume into target partition ``part``: (files, bytes)."""
        svfs = build_vfs({"volume": [{**src_spec, "write": False}]}, self.base_dir)
        tvfs = VFS()
        try:
            source = next(b for b in svfs.backends() if not isinstance(b, RamBackend))
            target = tvfs.mount(AdfsBackend(self.target_image, part=part, read_only=False), part)
            if source.stat(split_parts(path)) is None:
                raise BaseError(f"base: {source.label}:{path} not found")
            dparts = split_parts(dest)
            cur: list[str] = []
            for comp in dparts:  # make the dest drawers
                cur = cur + [comp]
                if target.stat(cur) is None:
                    target.mkdir(cur)
            count = [0, 0]

            def on_file(_s, _d, entry):
                count[0] += 1
                count[1] += entry.size

            tvfs.copy_entry(Location(source, split_parts(path)), Location(target, dparts), on_file=on_file)
            target.flush()
            return count[0], count[1]
        finally:
            tvfs.close()
            svfs.close()

    def run(self, step: dict) -> str:
        """Run a base step; returns a summary line."""
        lines = []
        for spec in _sources(step):
            for src_spec, part in self.plan(spec):
                what = (src_spec.get("image") or src_spec.get("iso") or src_spec.get("host")
                        or src_spec.get("url"))
                what = os.path.basename(str(what)) + (f" {src_spec['part']}" if "part" in src_spec else "")
                try:
                    files, size = self.copy(src_spec, part, str(spec.get("path", "")), str(spec.get("dest", "")))
                except AmigaFSError as e:
                    raise BaseError(f"base {what} -> {part}: {e.msg}") from None
                line = f"{what} -> {part}:{spec.get('dest', '')} ({files} files, {size // 1024} KiB)"
                self.log(f"    {line}")
                lines.append(line)
        return "; ".join(lines)
