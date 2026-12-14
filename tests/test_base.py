"""Base steps: a read-only source disk copied into a new target."""

import hashlib
import os

import pytest

from buildhdf.amigafs.adfs import AdfsBackend
from buildhdf.build import Build
from buildhdf.base import rdb_partitions


def _sha(path):
    return hashlib.sha256(open(path, "rb").read()).hexdigest()


def _walk(b, parts=()):
    out = {}
    for e in b.listdir(list(parts)):
        p = list(parts) + [e.name]
        out["/".join(p)] = (e.is_dir, e.size, e.protect, round(e.date, 2), e.comment,
                            None if e.is_dir else b.read(p))
        if e.is_dir:
            out.update(_walk(b, p))
    return out


@pytest.fixture
def source(tmp_path):
    """A two-partition source disk made by a build, with files on both."""
    cfg = {"target": {"image": "src.hdf", "size": "20Mi", "partition": [
        {"name": "DH0", "label": "System", "size": "10Mi"}, {"name": "DH1", "label": "Data", "size": "rest"}]}}
    Build(cfg, str(tmp_path)).create_target(log=lambda *a: None)
    img = str(tmp_path / "src.hdf")
    for part, files in (("DH0", {("C", "Tool"): b"tool"}), ("DH1", {("Docs", "Readme"): b"hello"})):
        b = AdfsBackend(img, part=part, read_only=False)
        for (d, f), data in files.items():
            b.mkdir([d], date=1000000000.0)
            b.write([d, f], data, protect=0x40, date=1100000000.0, comment="a note")
        b.close()
    return img


def _build(tmp_path, steps, partitions=None):
    cfg = {"target": {"image": "new.hdf", "size": "30Mi", "overwrite": True,
                      "partition": partitions or [{"name": "DH0", "label": "Workbench", "size": "15Mi"},
                                                  {"name": "DH1", "label": "Work", "size": "rest"}]},
           "step": steps}
    return Build(cfg, str(tmp_path)).run(log=lambda *a: None)


def test_rdb_partitions(source):
    assert rdb_partitions(source) == ["DH0", "DH1"]


def test_partition_max_transfer_and_mask(tmp_path):
    from amitools.fs.blkdev.RawBlockDevice import RawBlockDevice
    from amitools.fs.rdb.RDisk import RDisk

    cfg = {"target": {"image": "t.hdf", "size": "20Mi", "partition": [
        {"name": "DH0", "size": "6Mi"},  # the defaults
        {"name": "DH1", "size": "6Mi", "max-transfer": 0xFFFFFF},  # YAML's unquoted 0xFFFFFF is an int
        {"name": "DH2", "size": "rest", "max-transfer": "0xFFFE00", "mask": 0x7FFFFFFC}]}}
    Build(cfg, str(tmp_path)).create_target(log=lambda *a: None)
    raw = RawBlockDevice(str(tmp_path / "t.hdf"), read_only=True)
    raw.open()
    try:
        rdisk = RDisk(raw)
        assert rdisk.open()
        envs = [p.part_blk.dos_env for p in rdisk.parts]
        assert [(e.max_transfer, e.mask) for e in envs] == [
            (0x1FE00, 0x7FFFFFFE), (0xFFFFFF, 0x7FFFFFFE), (0xFFFE00, 0x7FFFFFFC)]
    finally:
        raw.close()
    cfg["target"]["overwrite"] = True
    cfg["target"]["partition"][0]["max-transfer"] = "128K"
    with pytest.raises(ValueError, match=r"'128K' \(DH0: max-transfer\): not a number"):
        Build(cfg, str(tmp_path)).create_target(log=lambda *a: None)


def test_base_whole_disk_by_name(tmp_path, source):
    before = _sha(source)
    results = _build(tmp_path, [{"name": "start", "base": {"image": "src.hdf"}}])
    assert [r.status for r in results] == ["ok"]
    assert _sha(source) == before  # never written
    for part in ("DH0", "DH1"):
        a, b = AdfsBackend(source, part=part), AdfsBackend(str(tmp_path / "new.hdf"), part=part)
        assert _walk(a) == _walk(b)  # contents, protection, dates (drawers too), comments
        a.close()
        b.close()
    t = AdfsBackend(str(tmp_path / "new.hdf"), part="DH1")
    assert t.label == "Work"  # the target keeps its own labels
    t.close()


def test_base_part_to_and_dest(tmp_path, source):
    results = _build(tmp_path, [{"base": [{"image": "src.hdf", "part": "DH1", "to": "DH0", "dest": "Old/Data"},
                                           {"image": "src.hdf", "part": "DH0", "path": "C", "to": "DH1"}]}])
    assert results[0].status == "ok", results[0].message
    t = AdfsBackend(str(tmp_path / "new.hdf"), part="DH0")
    assert t.read(["Old", "Data", "Docs", "Readme"]) == b"hello"
    t.close()
    t = AdfsBackend(str(tmp_path / "new.hdf"), part="DH1")
    assert t.read(["Tool"]) == b"tool"
    t.close()


def test_base_then_package_step(tmp_path, source):
    results = _build(tmp_path, [{"base": {"image": "src.hdf"}},
                                {"actions": [{"makedir": "DH1:Docs/New"}]}])
    assert [r.status for r in results] == ["ok", "ok"], results[-1].message
    t = AdfsBackend(str(tmp_path / "new.hdf"), part="DH1")
    assert t.read(["Docs", "Readme"]) == b"hello" and t.stat(["Docs", "New"]).is_dir
    t.close()
    s = AdfsBackend(source, part="DH1")
    assert s.stat(["Docs", "New"]) is None
    s.close()


def test_base_host_dir(tmp_path):
    (tmp_path / "files" / "S").mkdir(parents=True)
    (tmp_path / "files" / "S" / "User-Startup").write_bytes(b"; mine\n")
    results = _build(tmp_path, [{"base": {"host": "files", "to": "DH0"}}])
    assert results[0].status == "ok", results[0].message
    t = AdfsBackend(str(tmp_path / "new.hdf"), part="DH0")
    assert t.read(["S", "User-Startup"]) == b"; mine\n"
    t.close()


def test_base_errors(tmp_path, source):
    # a source partition the target doesn't have
    r = _build(tmp_path, [{"base": {"image": "src.hdf"}}], partitions=[{"name": "DH0", "size": "rest"}])
    assert r[0].status == "error" and "DH1" in r[0].message
    # to: with several source partitions
    r = _build(tmp_path, [{"base": {"image": "src.hdf", "to": "DH0"}}])
    assert r[0].status == "error" and "part:" in r[0].message
    # the target as its own source
    r = _build(tmp_path, [{"base": {"image": "new.hdf"}}])
    assert r[0].status == "error" and "target itself" in r[0].message
    # other keys in a base step
    r = _build(tmp_path, [{"base": {"image": "src.hdf"}, "to": "Work:"}])
    assert r[0].status == "error"


def test_include_steps_from_other_files(tmp_path):
    """include: puts another file's steps in place (nested too); paths in them are
    relative to the file they are written in; loops and stray keys are errors."""
    from buildhdf.config import ConfigError

    common = tmp_path / "common"
    (common / "files").mkdir(parents=True)
    (common / "files" / "note.txt").write_text("hi\n")
    (common / "apps.yaml").write_text(
        "step:\n  - include: more.yaml\n"
        "  - host: files\n    actions:\n      - {copy: note.txt, to: \"Work:Notes\"}\n")
    (common / "more.yaml").write_text('step:\n  - actions:\n      - {makedir: "Work:Nested"}\n')
    (tmp_path / "builds").mkdir()
    cfg = {"target": {"image": "new.hdf", "size": "20Mi", "partition": [{"name": "DH0", "label": "Work"}]},
           "step": [{"include": "../common/apps.yaml"}, {"actions": [{"makedir": "Work:Own"}]}]}
    build = Build(cfg, str(tmp_path / "builds"))
    assert len(build.config["step"]) == 3 and len(cfg["step"]) == 2  # the caller's config is unchanged
    results = build.run(log=lambda *a: None)
    assert [r.status for r in results] == ["ok"] * 3, [r.message for r in results]
    t = AdfsBackend(str(tmp_path / "builds" / "new.hdf"), part="DH0")
    try:
        assert t.read(["Notes", "note.txt"]) == b"hi\n"
        assert t.stat(["Nested"]).is_dir and t.stat(["Own"]).is_dir
    finally:
        t.close()
    (common / "loop.yaml").write_text("step:\n  - include: loop.yaml\n")
    with pytest.raises(ConfigError, match="include loop"):
        Build({"step": [{"include": "../common/loop.yaml"}]}, str(tmp_path / "builds"))
    (common / "bad.yaml").write_text('target: {size: 1Gi}\nstep: []\n')
    with pytest.raises(ConfigError, match="only step:, system: and options:"):
        Build({"step": [{"include": "../common/bad.yaml"}]}, str(tmp_path / "builds"))
    with pytest.raises(ConfigError, match="not found"):
        Build({"step": [{"include": "nothing.yaml"}]}, str(tmp_path / "builds"))
