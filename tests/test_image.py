"""Looking inside images: buildhdf ls, cat, get and diff."""

import os
import shutil

import pytest

from buildhdf.amigafs.adfs import AdfsBackend
from buildhdf.build import Build
from buildhdf.cli import main
from buildhdf.image import Image, protect_str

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


def test_protect_str():
    assert protect_str(0) == "----rwed"
    assert protect_str(0x40 | 0x0F) == "-s------"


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
