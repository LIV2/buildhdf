"""target: disk: building onto a whole disk instead of an image file."""

import os
import re
import shutil
import subprocess
import sys

import pytest

from buildhdf import realdisk
from buildhdf.amigafs.adfs import AdfsBackend
from buildhdf.build import Build

CFG = {"partition": [{"name": "DH0", "label": "System", "size": "8Mi", "bootable": True},
                     {"name": "DH1", "label": "Work", "size": "rest"}]}
STEP = {"host": "pkg", "settings": {"script": "pkg:Install"}}


def _pkg(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "Install").write_text('(makedir "DH0:Apps")\n(copyfiles (source "readme") (dest "Work:Docs"))\n'
                                              '(exit (quiet))\n')
    (tmp_path / "pkg" / "readme").write_text("on the disk")


def _check_disk(path):
    sysb = AdfsBackend(path, part="DH0")
    work = AdfsBackend(path, part="DH1")
    try:
        assert sysb.label == "System" and sysb.stat(["Apps"]).is_dir
        assert work.read(["Docs", "readme"]) == b"on the disk"
    finally:
        sysb.close()
        work.close()


def test_check_refuses_files_and_missing_paths(tmp_path):
    (tmp_path / "x.hdf").write_bytes(bytes(1024))
    with pytest.raises(realdisk.RealDiskError, match="not a disk device .*target: image:"):
        realdisk.check(str(tmp_path / "x.hdf"))
    with pytest.raises(realdisk.RealDiskError, match="No such file"):
        realdisk.check(str(tmp_path / "nothing"))


def test_target_keys(tmp_path):
    with pytest.raises(ValueError, match="not both"):
        Build({"target": {"image": "x.hdf", "disk": "/dev/disk9"}}, str(tmp_path)).image_path()
    with pytest.raises(ValueError, match="leave out size"):
        Build({"target": {"disk": "/dev/disk9", "size": "1Gi"}}, str(tmp_path)).image_path()
    with pytest.raises(ValueError, match="needs image: .* or disk:"):
        Build({"target": {}}, str(tmp_path)).image_path()


def test_realdisk_build_on_a_stand_in(tmp_path, monkeypatch):
    """The disk: path (overwrite needed, rdbtool init on what is there, the
    ends wiped) with a file standing in for the checked disk."""
    disk = tmp_path / "disk"
    disk.write_bytes(b"\xff" * (24 * 1024 * 1024))  # old contents, an old GPT's backup at the end
    stand_in = realdisk.Disk(str(disk), disk.stat().st_size, "disk9", "disk9: Card, 25 MB, USB", "eject disk9")
    monkeypatch.setattr(realdisk, "check", lambda path: stand_in)
    _pkg(tmp_path)
    cfg = {"target": {"disk": "/dev/disk9", **CFG}, "step": [STEP]}
    logs = []
    with pytest.raises(FileExistsError, match="will be erased .*overwrite: true"):
        Build(cfg, str(tmp_path)).run(log=logs.append)
    assert disk.read_bytes()[:4] == b"\xff" * 4  # nothing written
    cfg["target"]["overwrite"] = True
    results = Build(cfg, str(tmp_path)).run(log=logs.append)
    assert [r.status for r in results] == ["exit"], [r.message for r in results]
    assert disk.stat().st_size == 24 * 1024 * 1024  # the disk's size, not a size: of its own
    data = disk.read_bytes()
    assert data[:4] == b"RDSK" and data[-1024 * 1024:] == bytes(1024 * 1024)
    _check_disk(str(disk))
    assert logs[0] == "erasing disk9: Card, 25 MB, USB" and logs[-1].endswith("eject it with: eject disk9")
    # create: false installs onto the disk as it is
    (tmp_path / "pkg" / "Install").write_text('(makedir "Work:More")\n(exit (quiet))\n')
    cfg["target"] = {"disk": "/dev/disk9", "create": False, "partition": CFG["partition"]}
    assert [r.status for r in Build(cfg, str(tmp_path)).run(log=logs.append)] == ["exit"]
    _check_disk(str(disk))


def test_vamos_opens_devices_as_images():
    from amitools.vamos.path.syspath import HostFileSystem

    from buildhdf.vamos_launcher import _patch_device_images

    old = HostFileSystem.is_file
    try:
        assert not HostFileSystem().is_file("/dev/null")
        _patch_device_images()
        assert HostFileSystem().is_file("/dev/null")  # a character device
        assert not HostFileSystem().is_file("/dev")
        assert not HostFileSystem().is_file("/nonexistent")
    finally:
        HostFileSystem.is_file = old


@pytest.mark.skipif(sys.platform != "darwin" or not shutil.which("hdiutil"), reason="macOS disk images")
def test_realdisk_on_an_attached_disk_image(tmp_path):
    """A raw disk image attached without mounting is a real /dev/diskN, owned by
    the user; its raw device takes only whole sectors, as a card reader's does."""
    img = tmp_path / "card.img"
    with open(img, "wb") as f:
        f.truncate(32 * 1024 * 1024)
    r = subprocess.run(["hdiutil", "attach", "-nomount", "-imagekey", "diskimage-class=CRawDiskImage", str(img)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        pytest.skip(f"hdiutil attach: {r.stderr.strip()}")
    dev = r.stdout.split()[0]
    try:
        disk = realdisk.check(dev)
        assert disk.path == dev.replace("/dev/disk", "/dev/rdisk") and disk.size == 32 * 1024 * 1024
        _pkg(tmp_path)
        cfg = {"target": {"disk": dev, "overwrite": True, **CFG}, "step": [STEP]}
        results = Build(cfg, str(tmp_path)).run(log=lambda *a: None)
        assert [r.status for r in results] == ["exit"], [r.message for r in results]
        _check_disk(disk.path)
    finally:
        subprocess.run(["hdiutil", "detach", dev], capture_output=True)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS")
def test_boot_disk_is_refused():
    """disk0: internal and fixed, and "/" is on an APFS container stored on it."""
    with pytest.raises(realdisk.RealDiskError, match="internal|in use"):
        realdisk.check("/dev/disk0")
    with pytest.raises(realdisk.RealDiskError, match="not a whole disk"):
        realdisk.check("/dev/disk0s1")


def test_darwin_mounted_follows_apfs_stores(monkeypatch):
    listing = {"AllDisksAndPartitions": [
        {"DeviceIdentifier": "disk4", "Partitions": [{"DeviceIdentifier": "disk4s1", "MountPoint": None},
                                                     {"DeviceIdentifier": "disk4s2"}]},
        {"DeviceIdentifier": "disk5", "APFSPhysicalStores": [{"DeviceIdentifier": "disk4s2"}],
         "APFSVolumes": [{"DeviceIdentifier": "disk5s1", "MountPoint": "/Volumes/Backup"},
                         {"DeviceIdentifier": "disk5s2", "MountedSnapshots": [{"SnapshotMountPoint": "/snap"}]}]},
        {"DeviceIdentifier": "disk40", "Partitions": [{"DeviceIdentifier": "disk40s1", "MountPoint": "/Volumes/X"}]},
    ]}
    monkeypatch.setattr(realdisk, "_plist", lambda cmd: listing)
    assert realdisk._darwin_mounted("disk4") == ["/Volumes/Backup", "/snap"]  # not disk40's
    assert realdisk._darwin_mounted("disk40") == ["/Volumes/X"]
    assert re.fullmatch(r"\d+ MB", realdisk._gb(67108864))
