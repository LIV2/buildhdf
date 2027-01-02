"""Looking inside images: buildhdf ls, cat, get, diff and manifest, and the
manifest a build writes."""

import os
import shutil

import pytest

from buildhdf.amigafs.adfs import AdfsBackend
from buildhdf.build import Build
from buildhdf.cli import main
from buildhdf.icons import WB_DISK, WB_DRAWER, WB_PROJECT, Icon, build_drawer_icon
from buildhdf.image import Image, protect_str, version_string

TOOL = b"\0\0\x03\xf3" + b"\0" * 8 + b"$VER: Tool 1.2 (1.1.25)\0code"


def _make(tmp_path, name="a.hdf", startup=b"echo hello\n"):
    cfg = {"target": {"image": name, "size": "20Mi", "partition": [
        {"name": "DH0", "label": "System", "size": "10Mi"},
        {"name": "DH1", "label": "Data", "size": "rest", "dostype": "PDS3"}]}}
    Build(cfg, str(tmp_path)).create_target(log=lambda *a: None)
    img = str(tmp_path / name)
    b = AdfsBackend(img, part="DH0", read_only=False)
    b.mkdir(["S"], date=1000000000.0)
    b.write(["S", "Startup-Sequence"], startup, date=1100000000.0, comment="boot")
    b.mkdir(["C"], date=1000000000.0)
    b.write(["C", "Tool"], TOOL, protect=0x02, date=1100000000.0)
    b.mkdir(["Libs"], date=1000000000.0)
    b.write(["Libs", "x.library"], b"\0\0\x03\xf3no version", date=1100000000.0)
    b.write(["Readme"], b"text", date=1100000000.0)
    b.close()
    b = AdfsBackend(img, part="DH1", read_only=False)
    b.mkdir(["Docs"])
    b.write(["Docs", "Notes"], b"notes")
    b.close()
    return img


def test_ls_partitions(tmp_path, capsys):
    img = _make(tmp_path)
    assert main(["ls", img]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].split() == ["device", "label", "type", "size", "used"]
    assert out[1].split()[:4] == ["DH0", "System", "DOS3", "10.0M"]
    assert out[2].split()[:3] == ["DH1", "Data", "PDS3"]  # the RDB's dostype


@pytest.mark.parametrize("extra, boot", [
    ({}, b"DOS\3"), ({"dostype": "DOS0"}, b"DOS\0"), ({"dostype": "DOS1"}, b"DOS\1"),
    ({"dostype": "DOS3"}, b"DOS\3"), ({"dostype": "DOS5"}, b"DOS\5"), ({"dostype": 0x444F5301}, b"DOS\1"),
    ({"dostype": "DOS1", "fs": "ffs+intl"}, b"DOS\3"),  # fs: wins
])
def test_format_follows_dostype(tmp_path, extra, boot):
    cfg = {"target": {"image": "a.hdf", "size": "10Mi", "partition": [{"name": "DH0", "size": "rest", **extra}]}}
    Build(cfg, str(tmp_path)).create_target(log=lambda *a: None)
    b = AdfsBackend(str(tmp_path / "a.hdf"), part="DH0", read_only=False)
    try:
        assert b.blkdev.read_block(0)[:4] == boot
        b.write(["Readme"], b"text")
        assert b.read(["Readme"]) == b"text"
    finally:
        b.close()


def test_ls_paths_by_device_and_label(tmp_path, capsys):
    img = _make(tmp_path)
    assert main(["ls", img, "DH0:"]) == 0
    assert capsys.readouterr().out.split() == ["C/", "Libs/", "Readme", "S/"]
    assert main(["ls", img, "data:docs"]) == 0  # labels and names in any case
    assert capsys.readouterr().out.split() == ["Notes"]
    assert main(["ls", img, "S"]) == 0  # no colon: the first partition
    assert capsys.readouterr().out.split() == ["Startup-Sequence"]


def test_ls_long_and_recursive(tmp_path, capsys):
    img = _make(tmp_path)
    assert main(["ls", "-l", "-R", img, "System:C"]) == 0
    assert capsys.readouterr().out.split()[:2] == ["----rw-d", str(len(TOOL))]
    assert main(["ls", "-R", img, "DH0:"]) == 0
    assert "S/Startup-Sequence" in capsys.readouterr().out.split()
    assert main(["ls", "-l", img, "DH0:S/Startup-Sequence"]) == 0
    out = capsys.readouterr().out
    assert "DH0:S/Startup-Sequence" in out and ": boot" in out


def test_ls_errors(tmp_path, capsys):
    img = _make(tmp_path)
    assert main(["ls", img, "DH5:"]) == 2
    assert "has no volume DH5: (it has DH0 (System), DH1 (Data))" in capsys.readouterr().err
    assert main(["ls", img, "DH0:Nothing"]) == 2
    assert main(["ls", str(tmp_path / "none.hdf")]) == 2


def test_ls_adf(tmp_path, capsys):
    from amitools.fs.blkdev.BlkDevFactory import BlkDevFactory
    from amitools.fs.ADFSVolume import ADFSVolume
    from amitools.fs.FSString import FSString

    adf = str(tmp_path / "d.adf")
    blk = BlkDevFactory().create(adf, force=True)
    vol = ADFSVolume(blk)
    vol.create(FSString("Floppy"))
    vol.close()
    blk.close()
    b = AdfsBackend(adf, read_only=False)
    b.write(["File"], b"x")
    b.close()
    assert main(["ls", adf]) == 0
    assert capsys.readouterr().out.splitlines()[1].split()[:3] == ["DF0", "Floppy", "DOS0"]
    assert main(["ls", adf, "Floppy:"]) == 0
    assert capsys.readouterr().out.split() == ["File"]


def test_cat(tmp_path, capsysbinary):
    img = _make(tmp_path)
    assert main(["cat", img, "DH0:S/Startup-Sequence", "Data:Docs/Notes"]) == 0
    assert capsysbinary.readouterr().out == b"echo hello\nnotes"


def test_get(tmp_path):
    img = _make(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    assert main(["get", img, "DH0:C/Tool", str(out)]) == 0
    assert (out / "Tool").read_bytes() == TOOL
    assert os.path.getmtime(out / "Tool") == pytest.approx(1100000000.0, abs=1)
    assert main(["get", img, "DH0:S/Startup-Sequence", str(out / "ss")]) == 0
    assert (out / "ss").read_bytes() == b"echo hello\n"
    assert main(["get", img, "DH0:S", str(out)]) == 2  # a drawer needs -R
    assert main(["get", "-R", img, "DH0:", str(out)]) == 0
    assert (out / "System" / "S" / "Startup-Sequence").read_bytes() == b"echo hello\n"
    assert (out / "System" / "Libs" / "x.library").exists()


def test_diff(tmp_path, capsys):
    a = _make(tmp_path, "a.hdf")
    shutil.copy(a, tmp_path / "same.hdf")
    assert main(["diff", a, str(tmp_path / "same.hdf")]) == 0
    assert capsys.readouterr().out == ""

    b = _make(tmp_path, "b.hdf", startup=b"echo hello\nwbstartup\n")
    w = AdfsBackend(b, part="DH0", read_only=False)
    w.set_meta(["C", "Tool"], protect=0)
    w.write(["New"], b"new")
    w.delete(["Readme"])
    w.close()
    assert main(["diff", a, b]) == 1
    out = capsys.readouterr().out.splitlines()
    assert out == ["DH0:",
                   "  ~ C/Tool (protection ----rw-d -> ----rwed)",
                   "  + New",
                   "  - Readme",
                   "  ~ S/Startup-Sequence (size 11 -> 21)"]
    assert main(["diff", "--text", a, b]) == 1
    out = capsys.readouterr().out
    assert "    +wbstartup" in out and "    --- DH0:S/Startup-Sequence" in out


def test_diff_dates(tmp_path, capsys):
    a = _make(tmp_path, "a.hdf")
    b = str(tmp_path / "b.hdf")
    shutil.copy(a, b)
    w = AdfsBackend(b, part="DH0", read_only=False)
    w.set_meta(["Readme"], date=1200000000.0)
    w.close()
    assert main(["diff", a, b]) == 0
    capsys.readouterr()
    assert main(["diff", "--dates", a, b]) == 1
    assert "~ Readme (date " in capsys.readouterr().out


def test_manifest_command(tmp_path, capsys):
    img = _make(tmp_path)
    assert main(["manifest", img]) == 0
    out = [ln.split(None, 1) for ln in capsys.readouterr().out.splitlines()]
    assert out == [["DH0:C/Tool", "Tool 1.2 (1.1.25)"], ["DH0:Libs/x.library", "(no $VER)"]]


def test_version_string_and_protect():
    assert version_string(b"..$VER: a.library 40.1 (1.1.93)\r\n") == "a.library 40.1 (1.1.93)"
    assert version_string(b"nothing") == ""
    assert protect_str(0) == "----rwed"
    assert protect_str(0x40 | 0x0F) == "-s------"


def test_build_writes_a_manifest(tmp_path):
    pkg = tmp_path / "pkg" / "C"
    pkg.mkdir(parents=True)
    (pkg / "Tool").write_bytes(TOOL)
    (tmp_path / "pkg2").mkdir()
    (tmp_path / "pkg2" / "Readme").write_bytes(b"hi")
    cfg = {"target": {"image": "t.hdf", "size": "20Mi", "partition": [{"name": "DH0", "label": "WB", "size": "rest"}]},
           "step": [{"name": "Tool", "host": "pkg", "to": "DH0:"},
                    {"name": "never", "when": {"cpu": "68060"}, "host": "pkg", "to": "DH0:"},
                    {"name": "Readme", "host": "pkg2", "to": "DH0:Docs"}]}
    results = Build(cfg, str(tmp_path)).run(log=lambda *a: None)
    assert [r.status for r in results] == ["ok", "skipped", "ok"]
    text = (tmp_path / "t.manifest.txt").read_text()
    body = text.split("\n", 3)[3]
    assert body.startswith("[1/3] Tool: ok\n  + DH0:C/\n")
    assert "  + DH0:C/Tool\n[2/3] never: skipped" in body
    assert "[3/3] Readme: ok\n  + DH0:Docs/\n" in body
    assert "  + DH0:Docs/Readme\n" in body and "DH0:C/Tool" not in body.split("[3/3]")[1].split("Versions")[0]
    assert body.rstrip().endswith("Versions\nDH0:C/Tool  Tool 1.2 (1.1.25)")


def _icon(kind, tool=None, drawer=True):
    """An icon of type kind (icons.WB_*), with or without a drawer window."""
    icon = Icon.parse(build_drawer_icon())
    icon.head[48] = kind
    icon.default_tool = tool
    if not drawer:
        icon.drawer_data = icon.drawer_data2 = None
        icon.head[66:70] = b"\0\0\0\0"
    return icon.serialize()


def test_build_gives_partitions_hard_disk_icons(tmp_path):
    """After the steps, a partition without Disk.info gets ENVARC:Sys/def_work.info
    (label Work), def_harddisk.info, or def_sys.info on the OS's own partition; one
    with a Disk.info keeps it; icon: picks another def_ icon, a host file, or none.
    What is written is a disk icon with a drawer window."""
    env = tmp_path / "os" / "Prefs" / "Env-Archive" / "Sys"
    env.mkdir(parents=True)
    (env / "def_work.info").write_bytes(_icon(WB_DISK, tool="SYS:System/DiskCopy"))
    (env / "def_harddisk.info").write_bytes(_icon(WB_DRAWER))  # not a disk icon: made one
    (env / "def_sys.info").write_bytes(_icon(WB_DISK))
    (tmp_path / "Mine.info").write_bytes(_icon(WB_PROJECT, tool="SYS:Utilities/MultiView", drawer=False))
    cfg = {"target": {"image": "t.hdf", "size": "30Mi", "manifest": False, "partition": [
        {"name": "DH0", "label": "System", "size": "8Mi", "bootable": True},
        {"name": "DH1", "label": "Work", "size": "4Mi"},
        {"name": "DH2", "label": "Games", "size": "4Mi", "dostype": "PDS3"},
        {"name": "DH3", "label": "Spare", "size": "4Mi", "icon": "none"},
        {"name": "DH4", "label": "Boot2", "size": "4Mi", "icon": "sys"},
        {"name": "DH5", "label": "Data", "size": "rest", "icon": "Mine.info"}]},
        "step": [{"name": "OS", "host": "os", "to": "DH0:"}]}
    Build(cfg, str(tmp_path)).run(log=lambda *a: None)

    def disk_info(part):
        b = AdfsBackend(str(tmp_path / "t.hdf"), part=part)
        try:
            return Icon.parse(bytes(b.read(["Disk.info"])))
        except Exception:
            return None
        finally:
            b.close()

    icons = [disk_info(f"DH{i}") for i in range(6)]
    assert icons[3] is None
    for i in (0, 1, 2, 4, 5):
        assert icons[i].type == WB_DISK and icons[i].drawer_data is not None, i
    assert icons[1].default_tool == "SYS:System/DiskCopy"  # def_work.info as it is
    assert icons[5].default_tool is None and icons[5].drawer_data2 is not None  # the project's tool dropped
    assert icons[0].serialize() == icons[4].serialize() == (env / "def_sys.info").read_bytes()

    # a Disk.info that is there (the OS installer's) stays
    cfg["target"]["overwrite"] = True
    cfg["step"][0]["actions"] = [{"textfile": "DH0:Disk.info", "text": "system"}]
    Build(cfg, str(tmp_path)).run(log=lambda *a: None)
    b = AdfsBackend(str(tmp_path / "t.hdf"), part="DH0")
    assert b.read(["Disk.info"]) == b"system"
    b.close()


def test_build_writes_no_icon_without_the_os_icons(tmp_path):
    """AmigaOS 3.1 has no def_harddisk.info: the partitions stay as they are."""
    cfg = {"target": {"image": "t.hdf", "size": "20Mi", "manifest": False, "partition": [
        {"name": "DH0", "label": "System", "size": "10Mi", "bootable": True},
        {"name": "DH1", "label": "Work", "size": "rest"}]}, "step": []}
    Build(cfg, str(tmp_path)).run(log=lambda *a: None)
    b = AdfsBackend(str(tmp_path / "t.hdf"), part="DH1")
    assert b.listdir([]) == []
    b.close()


def test_build_manifest_off_or_elsewhere(tmp_path):
    cfg = {"target": {"image": "t.hdf", "size": "10Mi", "manifest": False}, "step": []}
    Build(cfg, str(tmp_path)).run(log=lambda *a: None)
    assert not (tmp_path / "t.manifest.txt").exists()
    cfg["target"].update(manifest="lists/t.txt", overwrite=True)
    (tmp_path / "lists").mkdir()
    Build(cfg, str(tmp_path)).run(log=lambda *a: None)
    assert (tmp_path / "lists" / "t.txt").read_text().startswith("# buildhdf manifest of t.hdf")


def test_image_class_iso(tmp_path):
    pycdlib = pytest.importorskip("pycdlib")
    iso = pycdlib.PyCdlib()
    iso.new(interchange_level=3, vol_ident="TESTCD", rock_ridge="1.09")
    iso.add_fp(__import__("io").BytesIO(b"hi"), 2, "/README.;1", rr_name="ReadMe")
    path = str(tmp_path / "t.iso")
    iso.write(path)
    iso.close()
    with Image(path) as img:
        assert [(v.name, v.label, v.dostype) for v in img.volumes] == [("CD0", "TESTCD", "ISO")]
        vol, parts, e = img.stat("TESTCD:readme")
        assert img.backend(vol).read(parts) == b"hi"
