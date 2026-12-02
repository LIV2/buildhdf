"""``target: disk:`` builds onto a whole physical disk (an SD or CF card in a
reader, a USB disk) instead of an image file.

Writing the wrong disk destroys it, so the disk is checked first:

* it is a whole disk, not a partition or a file;
* nothing on it is mounted or in use. On macOS that includes the APFS
  containers stored on it (the boot disk's partitions show no mount points:
  "/" is on the synthesized container disk). On Linux: mounts, swap, and
  holders (LVM, RAID, dm-crypt);
* on macOS it is not an internal fixed disk (the boot disk is one);
* its sectors are 512 bytes, the size amitools reads and writes in.

On macOS /dev/diskN is used through /dev/rdiskN, the raw device, which is many
times faster. Raw devices take only whole, aligned sectors; amitools reads and
writes whole blocks at block offsets.
"""

from __future__ import annotations

import os
import plistlib
import re
import stat
import subprocess
import sys
from dataclasses import dataclass


class RealDiskError(ValueError):
    pass


@dataclass
class Disk:
    path: str  # the device to read and write
    size: int  # bytes
    name: str  # "disk4", "sdb"
    description: str  # for the log: "disk4: Generic STORAGE DEVICE, 31.9 GB, USB"
    eject: str  # how to remove it safely afterwards


def _gb(n: int) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{n / 1e6:.0f} MB"


def _plist(cmd: list[str]) -> dict:
    r = subprocess.run(cmd, capture_output=True)
    if r.returncode != 0:
        raise RealDiskError(f"{' '.join(cmd)} failed: {(r.stdout + r.stderr).decode(errors='replace').strip()}")
    return plistlib.loads(r.stdout)


def _on_disk(ident: str, disk: str) -> bool:
    """``ident`` (disk4, disk4s2) is ``disk`` or one of its partitions (not disk40)."""
    return ident == disk or ident.startswith(disk + "s")


def _darwin_mounted(disk: str) -> list[str]:
    """Mount points of the volumes on ``disk``: its partitions', and those of
    the APFS containers whose physical stores are on it."""
    listing = _plist(["diskutil", "list", "-plist"])
    out = []
    for d in listing.get("AllDisksAndPartitions", []):
        stores = [s.get("DeviceIdentifier", "") for s in d.get("APFSPhysicalStores", [])]
        if not (_on_disk(d.get("DeviceIdentifier", ""), disk) or any(_on_disk(s, disk) for s in stores)):
            continue
        for v in [d] + d.get("Partitions", []) + d.get("APFSVolumes", []):
            if v.get("MountPoint"):
                out.append(v["MountPoint"])
            out += [s["SnapshotMountPoint"] for s in v.get("MountedSnapshots", []) if s.get("SnapshotMountPoint")]
    return out


def _darwin(path: str) -> Disk:
    m = re.fullmatch(r"/dev/r?(disk\d+)", path)
    if not m:
        raise RealDiskError(f"{path}: not a whole disk; give /dev/diskN (diskutil list shows them)")
    disk = m.group(1)
    info = _plist(["diskutil", "info", "-plist", disk])
    media = str(info.get("MediaName") or "disk").strip()
    size = int(info.get("TotalSize") or info.get("Size") or 0)
    desc = f"{disk}: {media}, {_gb(size)}, {info.get('BusProtocol', '?')}"
    if not info.get("WholeDisk", False):
        raise RealDiskError(f"{desc}: not a whole disk")
    removable = info.get("RemovableMedia") or info.get("Removable") or info.get("Ejectable")
    if info.get("Internal") and not removable:
        raise RealDiskError(f"{desc}: an internal, fixed disk; disk: only writes external or removable ones")
    if int(info.get("DeviceBlockSize", 512)) != 512:
        raise RealDiskError(f"{desc}: {info['DeviceBlockSize']}-byte sectors; only 512-byte sectors are supported")
    mounted = _darwin_mounted(disk)
    if mounted:
        raise RealDiskError(f"{desc}: in use, mounted at {', '.join(mounted)}; "
                            f"unmount it first: diskutil unmountDisk {disk}")
    return Disk(f"/dev/r{disk}", size, disk, desc, f"diskutil eject {disk}")


def _read(path: str, default: str = "") -> str:
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return default


def _linux(path: str) -> Disk:
    real = os.path.realpath(path)  # /dev/disk/by-id/… links
    name = os.path.basename(real)
    sysdir = f"/sys/class/block/{name}"
    if not os.path.isdir(sysdir) or not stat.S_ISBLK(os.stat(real).st_mode):
        raise RealDiskError(f"{path}: not a disk (lsblk shows them)")
    if os.path.exists(f"{sysdir}/partition"):
        raise RealDiskError(f"{path}: a partition; give the whole disk")
    size = int(_read(f"{sysdir}/size", "0")) * 512  # always in 512-byte units
    model = " ".join(filter(None, (_read(f"{sysdir}/device/vendor"), _read(f"{sysdir}/device/model")))) or "disk"
    desc = f"{name}: {model}, {_gb(size)}"
    if int(_read(f"{sysdir}/queue/logical_block_size", "512")) != 512:
        raise RealDiskError(f"{desc}: {_read(f'{sysdir}/queue/logical_block_size')}-byte sectors; "
                            "only 512-byte sectors are supported")
    parts = [name] + [p for p in os.listdir(sysdir) if os.path.exists(f"{sysdir}/{p}/partition")]
    devs = {f"/dev/{p}" for p in parts}
    used = []
    for line in _read("/proc/mounts").splitlines():
        fields = line.split()
        if fields and os.path.realpath(fields[0]) in devs:
            used.append(f"mounted at {fields[1]}")
    for line in _read("/proc/swaps").splitlines()[1:]:
        if line.split() and os.path.realpath(line.split()[0]) in devs:
            used.append("swap")
    for p in parts:
        holders = os.path.join(sysdir, "" if p == name else p, "holders")
        if os.path.isdir(holders) and os.listdir(holders):
            used.append(f"held by {', '.join(os.listdir(holders))}")
    if used:
        raise RealDiskError(f"{desc}: in use ({'; '.join(used)}); unmount it first")
    return Disk(real, size, name, desc, f"sync; eject /dev/{name}")


def check(path: str) -> Disk:
    """The disk at ``path``, checked (see the module notes), or RealDiskError."""
    path = os.path.expanduser(str(path))
    try:
        st = os.stat(path)
    except OSError as e:
        raise RealDiskError(f"{path}: {e.strerror}") from None
    if not (stat.S_ISBLK(st.st_mode) or stat.S_ISCHR(st.st_mode)):
        raise RealDiskError(f"{path}: not a disk device (for an image file, use target: image:)")
    if sys.platform == "darwin":
        disk = _darwin(path)
    elif sys.platform.startswith("linux"):
        disk = _linux(path)
    else:
        raise RealDiskError("target: disk: works on macOS and Linux")
    if disk.size < 1024 * 1024:
        raise RealDiskError(f"{disk.description}: no medium, or too small")
    if not os.access(disk.path, os.R_OK | os.W_OK):
        hint = (f"run buildhdf with sudo, or give yourself the disk until it is ejected: "
                f"sudo chown $USER {disk.path}") if sys.platform == "darwin" else \
            "run buildhdf with sudo, or add yourself to the disk group"
        raise RealDiskError(f"{disk.description}: no permission to write {disk.path}; {hint}")
    return disk


def wipe_ends(disk: Disk, nbytes: int = 1024 * 1024):
    """Zero the first and last ``nbytes``: an old MBR or GPT (whose backup is at
    the end of the disk) would make the host see a broken PC disk."""
    zeros = bytes(nbytes)
    fd = os.open(disk.path, os.O_WRONLY)
    try:
        for off in (0, disk.size - nbytes):  # whole sectors at sector offsets
            os.lseek(fd, off, os.SEEK_SET)
            os.write(fd, zeros)
        os.fsync(fd)
    finally:
        os.close(fd)
