"""Application installers: hardware probes, command rules, vamos fixes, MMULib."""

import os
from pathlib import Path

import pytest

from test_fs_builtins import make_env
from buildhdf.answers import Answers
from buildhdf.interp import Interpreter
from buildhdf.parser import parse


def make_rdb(path, size, label):
    import subprocess
    import sys

    tool = lambda n: os.path.join(os.path.dirname(sys.executable), n)  # noqa: E731
    subprocess.run([tool("rdbtool"), str(path), "create", f"size={size}", "+", "init", "+", "add", "size=100%",
                    "name=DH0", "fs=DOS3"], check=True, capture_output=True)
    subprocess.run([tool("xdftool"), str(path), "open", "part=DH0", "+", "format", label, "ffs+intl"],
                   check=True, capture_output=True)


def run_with(src, system=None, settings=None):
    vfs = make_env()
    it = Interpreter(parse(src), vfs=vfs, cwd="Src:", answers=Answers(settings=settings or {}, system=system or {}))
    return it, it.run(), vfs


def test_testcpu_and_find_probes():
    src = """
        (set a (run "..MU..:Install/TestCPU 68020" (safe)))
        (set b (run "..MU..:Install/TestCPU 68030" (safe)))
        (set c (run "..MU..:Install/TestCPU 68040" (safe)))
        (set d (run "X:FindResident 68040.library" (safe)))
        (set e (run "X:FindDevice scsi.device" (safe)))
        (set f (run "X:FindPort BOOT-MMU-Port" (safe)))
    """
    it, res, _ = run_with(src, system={"cpu": "68030", "resident": {"68040.library": "40.1"}, "devices": ["scsi.device"]})
    assert res.status == "ok", res.message
    assert [it.vars[k] for k in "abcdef"] == [0, 0, 5, 0, 0, 5]


def test_command_rules_and_default_viewer_skip():
    rules = [{"match": r"^FancyTool ", "rc": 7, "output": "hello\n"}]
    src = """
        (set v (run "\\"SYS:Utilities/MultiView\\" Doc.guide" (safe)))
        (set r (run "FancyTool >T:out" (safe)))
        (set o (getenv "../T/out"))
    """
    it, res, vfs = run_with(src, settings={"_command_rules": rules})
    assert res.status == "ok", res.message
    assert it.vars["v"] == 0 and it.vars["r"] == 7
    assert vfs.read("T:out") == b"hello\n"


def test_default_rule_does_not_catch_sed():
    import re

    from buildhdf.amigados import DEFAULT_COMMAND_RULES

    pat = DEFAULT_COMMAND_RULES[0]["match"]
    assert not re.search(pat, "..MU..:Install/Sed FROM x", re.I)
    assert re.search(pat, "Ed S:Startup-Sequence", re.I)


def test_volume_path_rewrite():
    from buildhdf.vamos import VamosRunner

    vfs = make_env()
    vfs.mkdir("Work:S")
    vfs.write("Work:S/Startup-Sequence", b"x")
    vfs.assign("SYS", "Work:")
    vfs.assign("S", "Work:S")
    labels = {id(b): ("RAM" if b.label == "Ram Disk" else b.label) for b in vfs.backends()}
    f = VamosRunner._volume_path
    assert f(vfs, "SYS:s/startup-sequence", labels) == "Work:S/Startup-Sequence"
    assert f(vfs, "S:Startup-Sequence", labels) == "Work:S/Startup-Sequence"
    assert f(vfs, "T:new.file", labels) == "RAM:T/new.file"
    assert f(vfs, "{1}SYS:MuTools/{2}", labels) == "{1}SYS:MuTools/{2}"  # a pattern, not a path
    assert f(vfs, "Work:x", labels) == "Work:x"  # volume paths are left alone


def test_launcher_patches():
    pytest.importorskip("machine68k")
    from buildhdf import vamos_launcher

    vamos_launcher.apply_patches()
    from amitools.vamos.lib.UtilityLibrary import UtilityLibrary

    class Cpu:
        def __init__(self, v):
            self.v = v

        def r_reg(self, r):
            return self.v

    class Ctx:
        def __init__(self, v):
            self.cpu = Cpu(v)

    up = lambda v: UtilityLibrary.ToUpper(None, Ctx(v))  # noqa: E731
    assert [up(ord(c)) for c in "az"] == [ord("A"), ord("Z")]
    assert up(0xDF) == 0xDF  # ß stays ß
    assert up(0xFF) == 0xFF  # ÿ has no Latin-1 capital
    assert up(0xE9) == 0xC9  # é -> É
    assert up(0xF7) == 0xF7  # ÷ is not a letter


def test_launcher_additions_whatever_the_version(monkeypatch):
    """ENV: variables and disks as -V volumes are applied even when the installed
    amitools no longer needs the bug fixes."""
    pytest.importorskip("machine68k")
    import amitools.tools.vamos

    from buildhdf import vamos_launcher

    applied = []
    monkeypatch.setattr(vamos_launcher, "_apply", lambda fns: applied.extend(fn.__name__ for fn in fns))
    monkeypatch.setattr(amitools.tools.vamos, "main", lambda argv: 0)
    for needed in (True, False):
        applied.clear()
        monkeypatch.setattr(vamos_launcher, "needs_patches", lambda: needed)
        assert vamos_launcher.main([]) == 0
        assert "_patch_global_vars" in applied and "_patch_device_images" in applied
        assert "_patch_icon_files" in applied and "_patch_double_colon" in applied
        assert ("_patch_same_lock" in applied) is needed


def test_launcher_double_colon_is_the_volume_root():
    """C:Edit's work file is "<volume>:" + ":T/E00-WK1"; in AmigaDOS a colon after
    the volume's is its root."""
    pytest.importorskip("machine68k")
    from buildhdf import vamos_launcher

    vamos_launcher._patch_double_colon()
    from amitools.vamos.path.amipath import AmiPath

    assert str(AmiPath("Workbench::T/E00-WK1")) == "Workbench:T/E00-WK1"
    assert str(AmiPath("::T")) == ":T"
    assert str(AmiPath("a:b/c")) == "a:b/c" and str(AmiPath("")) == ""


MAGICWB = Path(os.environ.get("BUILDHDF_MAGICWB_DIR", Path(__file__).resolve().parent.parent / "media" / "MagicWB"))


def test_icon_library_on_an_image(tmp_path):
    """MagicWB's IconUpdate (icon.library GetDiskObject/PutDiskObject) changes an
    icon on a disk image: vamos's icon.library used host paths, which a volume on
    an image doesn't have ("ToFile: ... does not exist")."""
    if not (MAGICWB / "Programs" / "IconUpdate").exists():
        pytest.skip(f"{MAGICWB} not found (set BUILDHDF_MAGICWB_DIR)")
    from buildhdf.amigafs import VFS, HostDirBackend, RamBackend
    from buildhdf.amigafs.adfs import AdfsBackend
    from buildhdf.vamos import VamosRunner, find_vamos

    exe = find_vamos()
    if exe is None:
        pytest.skip("vamos not available")
    work = tmp_path / "work.hdf"
    make_rdb(work, "4Mi", "Work")
    before = (MAGICWB / "XEN-Icons" / "Prefs.info").read_bytes()
    vfs = VFS()
    vfs.mount(RamBackend(), "RAM").mkdir(["T"])
    vfs.mount(AdfsBackend(str(work), part="DH0", read_only=False), "DH0").write(["Target.info"], before)
    vfs.mount(HostDirBackend(str(MAGICWB), "MagicWB", read_only=True))
    vfs.assign("C", "RAM:")
    it = Interpreter(parse('(set rc (run "MagicWB:Programs/IconUpdate tsd XEN-Icons/System/FixFonts.info Work:Target"))'),
                     vfs=vfs, cwd="MagicWB:")
    runner = VamosRunner(exe)
    it.external_runner = runner
    try:
        res = it.run()
    finally:
        runner.close()
    assert res.status == "ok", res.message
    assert it.vars["rc"] == 0, [t for k, t in it.events if k in ("output", "vamos")]
    after = vfs.read("Work:Target.info")
    assert after != before and after[:2] == b"\xe3\x10"  # rewritten, still an icon
    vfs.close()


WB322 =Path(os.environ.get("BUILDHDF_WB322_HDF", Path(__file__).resolve().parent.parent / "media" / "workbench-322.hdf"))


def test_vamos_recursive_copy_with_launcher(tmp_path):
    """The real AmigaOS 3.2.2 C:Copy ALL under vamos, which needs both dos.library fixes."""
    if not WB322.exists():
        pytest.skip(f"{WB322} not found")
    from buildhdf.amigafs import VFS, HostDirBackend, RamBackend
    from buildhdf.amigafs.adfs import AdfsBackend
    from buildhdf.vamos import VamosRunner, find_vamos

    exe = find_vamos()
    if exe is None:
        pytest.skip("vamos not available")
    (tmp_path / "src" / "sub" / "deep").mkdir(parents=True)
    (tmp_path / "src" / "a.txt").write_bytes(b"A")
    (tmp_path / "src" / "sub" / "deep" / "b.txt").write_bytes(b"B")
    import shutil
    import subprocess
    import sys

    tool = lambda n: os.path.join(os.path.dirname(sys.executable), n)  # noqa: E731
    work = tmp_path / "work.hdf"
    make_rdb(work, "8Mi", "Work")
    sysimg = tmp_path / "sys.hdf"
    shutil.copyfile(WB322, sysimg)

    vfs = VFS()
    vfs.mount(RamBackend(), "RAM").mkdir(["T"])
    vfs.mount(AdfsBackend(str(sysimg), part="DH0", read_only=True), "DH0")
    vfs.mount(AdfsBackend(str(work), part="DH0", read_only=False), "DH1")
    vfs.mount(HostDirBackend(str(tmp_path / "src"), "Src"))
    vfs.assign("C", "DH0:C")
    it = Interpreter(parse('(set rc (run "C:Copy Src: Work:Copied ALL CLONE QUIET"))'), vfs=vfs, cwd="Work:")
    runner = VamosRunner(exe)
    it.external_runner = runner
    # make Copy external for this test
    from buildhdf import amigados

    saved = amigados.INTERNAL.pop("copy")
    try:
        res = it.run()
    finally:
        amigados.INTERNAL["copy"] = saved
        runner.close()
    assert res.status == "ok", res.message
    assert it.vars["rc"] == 0
    assert vfs.read("Work:Copied/sub/deep/b.txt") == b"B"
    vfs.close()


MMULIB = os.environ.get("BUILDHDF_MMULIB_DIR")  # the extracted MMULib.lha (contains Install/Install)


@pytest.mark.skipif(not MMULIB, reason="set BUILDHDF_MMULIB_DIR to an extracted MMULib.lha")
@pytest.mark.parametrize("mmu", [True, False])
def test_mmulib_without_mmu_starts_no_mutools(tmp_path, mmu):
    """mmulib.yaml: MuFastRom and MuFastZero start at boot only with an MMU;
    without, they fail and stop S:User-Startup."""
    from buildhdf.amigafs.adfs import AdfsBackend
    from buildhdf.build import Build

    import shutil

    hdf = tmp_path / "sys.hdf"
    make_rdb(hdf, "20Mi", "System")
    b = AdfsBackend(str(hdf), part="DH0", read_only=False)
    for d in (["S"], ["C"], ["Libs"], ["Devs"], ["Prefs"], ["Prefs", "Env-Archive"], ["Utilities"]):
        b.mkdir(d)
    b.write(["S", "Startup-Sequence"], b"C:SetPatch QUIET\nC:LoadWB\nEndCLI >NIL:\n")
    b.write(["S", "User-Startup"], b";\n")
    b.close()
    (tmp_path / "include").mkdir()
    from buildhdf.search import BUILTIN_INCLUDES

    text = open(os.path.join(BUILTIN_INCLUDES, "mmulib.yaml")).read()
    (tmp_path / "include" / "mmulib.yaml").write_text(text.replace(
        "url: https://aminet.net/util/libs/MMULib.lha", "host: ../mmulib"))
    shutil.copytree(MMULIB, tmp_path / "mmulib" / "MMULib")
    cfg = {"target": {"image": str(hdf), "create": False},
           "system": {"kickstart": "47.96", "cpu": "68030", "mmu": mmu},
           "step": [{"include": "include/mmulib.yaml"}]}
    results = Build(cfg, str(tmp_path)).run(log=lambda *a: None)
    assert [r.status for r in results] in (["ok"], ["exit"]), [r.message for r in results]
    b = AdfsBackend(str(hdf), part="DH0")
    startup = b.read(["S", "User-Startup"]).decode("latin-1")
    b.close()
    assert ("MuFastRom" in startup) is mmu  # MuFastZero only where the installer finds it fits
    if not mmu:
        assert "MuFastZero" not in startup


@pytest.mark.skipif(not MMULIB, reason="set BUILDHDF_MMULIB_DIR to an extracted MMULib.lha")
def test_mmulib_install(tmp_path):
    """MMULib onto a blank FFS volume acting as SYS:, 68030 machine."""
    import subprocess
    import sys

    from buildhdf.amigafs.adfs import AdfsBackend
    from buildhdf.job import Job

    tool = lambda n: os.path.join(os.path.dirname(sys.executable), n)  # noqa: E731
    hdf = tmp_path / "sys.hdf"
    make_rdb(hdf, "20Mi", "System")
    b = AdfsBackend(str(hdf), part="DH0", read_only=False)
    for d in (["S"], ["C"], ["Libs"], ["Devs"], ["Prefs"], ["Prefs", "Env-Archive"], ["Utilities"]):
        b.mkdir(d)
    b.write(["S", "Startup-Sequence"], b"C:SetPatch QUIET\nC:LoadWB\nEndCLI >NIL:\n")
    b.write(["S", "User-Startup"], b";\n")
    b.close()
    config = {
        "settings": {"script": "MMULib:Install/Install", "icon": "MMULib:Install/Install.info", "sys": "DH0:"},
        "system": {"kickstart": "47.96", "cpu": "68030", "fpu": "68882"},
        "volume": [{"image": str(hdf), "part": "DH0", "device": "DH0", "write": True},
                   {"host": MMULIB, "name": "MMULib"}],
    }
    it, result = Job(config, str(tmp_path)).run()
    assert result.status in ("ok", "exit"), result.message
    b = AdfsBackend(str(hdf), part="DH0")
    try:
        # what else gets installed (CPU library, MMU-Configuration, SetPatch
        # patch) depends on the system found; this minimal one has no SetPatch
        # or CPU libraries, so only the core is checked
        assert b.stat(["Libs", "mmu.library"]) is not None
    finally:
        b.close()


def test_copyfiles_source_empty_is_current_dir():
    vfs = make_env()
    it = Interpreter(parse('(copyfiles (source "") (dest "Work:Docs") (choices "Disk.info"))'), vfs=vfs, cwd="Src:")
    res = it.run()
    assert res.status == "ok", res.message
    assert [e.name for e in vfs.listdir("Work:Docs")] == ["Disk.info"]


XSYSINFO = os.environ.get("BUILDHDF_XSYSINFO_DIR")  # directory holding the extracted xSysInfo-0.12.0/


@pytest.mark.skipif(not XSYSINFO, reason="set BUILDHDF_XSYSINFO_DIR to the extracted xSysInfo.lha")
def test_xsysinfo_install_and_upgrade(tmp_path):
    from buildhdf.amigafs.adfs import AdfsBackend
    from buildhdf.job import Job

    hdf = tmp_path / "sys.hdf"
    make_rdb(hdf, "10Mi", "System")
    b = AdfsBackend(str(hdf), part="DH0", read_only=False)
    for d in (["Libs"], ["Utilities"]):
        b.mkdir(d)
    b.close()
    pkg = next(p for p in os.listdir(XSYSINFO) if p.startswith("xSysInfo-") and not p.endswith(".info"))
    config = {
        "settings": {"script": f"Downloads:{pkg}/Install", "icon": f"Downloads:{pkg}/Install.info", "sys": "DH0:"},
        "volume": [{"image": str(hdf), "part": "DH0", "device": "DH0", "write": True},
                   {"host": XSYSINFO, "name": "Downloads"}],
    }
    it, result = Job(config, str(tmp_path)).run()
    assert result.status == "exit" and result.message.startswith("Installation complete"), result.message
    b = AdfsBackend(str(hdf), part="DH0")
    try:
        assert b.read(["Libs", "identify.library"]) == open(os.path.join(XSYSINFO, pkg, "Libs", "identify.library"), "rb").read()
        assert b.stat(["Utilities", "xSysInfo", "Catalogs", "deutsch", "xSysInfo.catalog"]) is not None
        assert b.stat(["Utilities", "xSysInfo.info"]) is not None  # the package drawer's own icon
    finally:
        b.close()
    # second run: the upgrade questions ask with the installed versions
    it, result = Job(config, str(tmp_path)).run()
    asked = [q.prompt for q in it.questions if q.function == "askbool"]
    assert len(asked) == 2 and "Installed version: 45.1" in asked[1]


def test_procedure_defined_in_executed_branch_wins():
    src = """
        (if (= @language "english")
            ((procedure P_MSG (set m "english")))
        )
        (if (= @language "deutsch")
            ((procedure P_MSG (set m "deutsch")))
        )
        (P_MSG)
    """
    it = Interpreter(parse(src), language="english")
    assert it.run().status == "ok" and it.vars["m"] == "english"
    it = Interpreter(parse(src), language="deutsch")
    assert it.run().status == "ok" and it.vars["m"] == "deutsch"
    # still callable before its (unexecuted) definition
    it = Interpreter(parse("(P_LATER) (procedure P_LATER (set x 1))"))
    assert it.run().status == "ok" and it.vars["x"] == 1


def test_loop_guard_for_unanswered_confirmation():
    src = """
        (set ok 0)
        (until ok
            (set path (askdir (prompt "Where?") (default "SYS:")))
            (set ok (askbool (prompt "Are all of these choices correct?")))
        )
    """
    it = Interpreter(parse(src), user_level=2, answers=Answers(settings={"max-repeats": 20}))
    res = it.run()
    assert res.status == "abort" and "asked 20 times" in res.message
    it = Interpreter(parse(src), user_level=2, answers=Answers.from_dict(
        {"answer": [{"function": "askbool", "prompt": "Are all of these", "value": True}]}))
    assert it.run().status == "ok"


def test_findboard_counts_boards():
    src = '(set u (run "FindBoard 2011 96" (safe))) (set p (run "FindBoard 2167 21" (safe)))'
    it, res, _ = run_with(src, system={"boards": ["2011/96", "2167/21", "2167/21"]})
    assert res.status == "ok" and (it.vars["u"], it.vars["p"]) == (1, 2)


def test_build_two_steps(tmp_path):
    """A build creates the partitioned target and runs inline steps on it in order."""
    from buildhdf.amigafs.adfs import AdfsBackend
    from buildhdf.build import Build

    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "Install").write_text(
        '(makedir "SYS:Apps") (copyfiles (source "readme") (dest "Work:Docs")) (exit "done")\n')
    (tmp_path / "pkg" / "readme").write_text("hello")
    (tmp_path / "pkg2").mkdir()
    (tmp_path / "pkg2" / "Install").write_text(
        '(if (= (exists "SYS:Apps") 2) (textfile (dest "SYS:Apps/second") (append (database "cpu"))) (abort "step 1 missing"))\n')
    config = {
        "target": {"image": "t.hdf", "size": "12Mi",
                   "partition": [{"name": "DH0", "label": "System", "size": "6Mi", "bootable": True},
                                 {"name": "DH1", "label": "Work", "size": "rest"}]},
        "system": {"cpu": "68040"},
        "step": [
            {"name": "one", "settings": {"script": "Pkg:Install", "cwd": "Pkg:", "sys": "DH0:"},
             "volume": [{"host": "pkg", "name": "Pkg"}]},
            {"name": "two", "settings": {"script": "Pkg:Install", "cwd": "Pkg:", "sys": "DH0:"},
             "volume": [{"host": "pkg2", "name": "Pkg"}], "system": {"cpu": "68000"}},
        ],
    }
    results = Build(config, str(tmp_path)).run(log=lambda *a: None)
    assert [r.status for r in results] == ["exit", "ok"], [r.message for r in results]
    sysb = AdfsBackend(str(tmp_path / "t.hdf"), part="DH0")
    work = AdfsBackend(str(tmp_path / "t.hdf"), part="DH1")
    try:
        assert sysb.read(["Apps", "second"]) == b"68040"  # the build's [system] wins
        assert work.read(["Docs", "readme"]) == b"hello"
        assert (sysb.label, work.label) == ("System", "Work")
    finally:
        sysb.close()
        work.close()


def test_quote_arg_keeps_keywords_outside_quotes():
    from buildhdf.vamos import quote_arg

    assert quote_arg("STARTUP=CHECK") == "STARTUP=CHECK"
    assert quote_arg("P96CARD=a b") == 'P96CARD="a b"'
    assert quote_arg("Work:My Dir") == '"Work:My Dir"'
    assert quote_arg("{1}SYS:x=y z") == '"{1}SYS:x=y z"'  # not a keyword


def test_command_rule_run_then_env():
    rules = [{"match": "Detect", "run": True, "env": {"Card": "11"}},
             {"match": "Stub", "rc": 3, "env": {"Stubbed": "yes"}}]
    src = """
        (set a (run "Echo >ENV:Card 0" (safe)))
        (set b (run "Detect" (safe)))
        (set c (run "Stub" (safe)))
        (set card (getenv "Card")) (set st (getenv "Stubbed"))
    """
    it, res, _ = run_with(src, settings={"_command_rules": rules})
    assert res.status == "ok", res.message
    assert (it.vars["c"], it.vars["card"], it.vars["st"]) == (3, "11", "yes")


PRISM = os.environ.get("BUILDHDF_PRISM_DIR")  # the extracted PrismRTG-*.lha's PrismRTG/ directory


@pytest.mark.skipif(not PRISM, reason="set BUILDHDF_PRISM_DIR to the extracted PrismRTG directory")
def test_vamos_global_vars_handoff(tmp_path):
    """PrismSetup DETECT reports through SetVar(GVF_GLOBAL_ONLY); under vamos the
    variables must end up in buildhdf's ENV:, and ENV: must be visible to it."""
    from buildhdf.amigafs import VFS, HostDirBackend, RamBackend
    from buildhdf.vamos import VamosRunner, find_vamos

    exe = find_vamos()
    if exe is None:
        pytest.skip("vamos not available")
    vfs = VFS()
    ram = vfs.mount(RamBackend(), "RAM")
    ram.mkdir(["ENV"])
    ram.mkdir(["T"])
    vfs.assign("ENV", "RAM:ENV")
    vfs.assign("T", "RAM:T")
    vfs.mount(HostDirBackend(PRISM, "Prism"))
    vfs.write("ENV:Stale", b"x")
    it = Interpreter(parse('(set rc (run "PrismSetup >NIL: DETECT"))'), vfs=vfs, cwd="Prism:",
                     answers=Answers(system={"cpu": "68040"}))
    runner = VamosRunner(exe)
    it.external_runner = runner
    try:
        res = it.run()
    finally:
        runner.close()
    assert res.status == "ok" and it.vars["rc"] == 0, res.message
    assert vfs.read("ENV:PrismCard") == b"0"  # no boards under vamos
    assert vfs.read("ENV:PrismP96") == b"0"
    assert vfs.read("ENV:Stale") == b"x"
    vfs.close()


def test_build_pfs3_partition_with_rdb_driver(tmp_path):
    """A PFS3 (PDS3) partition with pfs3aio in the RDB, taken from the 3.2.2 hardfile;
    an install step writes onto it and real C:List reads it back under vamos."""
    if not WB322.exists():
        pytest.skip(f"{WB322} not found")
    import subprocess
    import sys

    from buildhdf.amigafs.adfs import AdfsBackend
    from buildhdf.build import Build

    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "Install").write_text(
        '(copyfiles (source "readme") (dest "Work:Docs"))\n'
        '(protect "Work:Docs/readme" "+s")\n'
        '(run "C:List Work:Docs >T:listing")\n'
        '(copyfiles (source "T:listing") (dest "Work:"))\n')
    (tmp_path / "pkg" / "readme").write_text("on pfs3")
    config = {
        "target": {"image": "t.hdf", "size": "16Mi",
                   "partition": [{"name": "DH0", "label": "System", "size": "6Mi", "bootable": True},
                                 {"name": "DH1", "label": "Work", "size": "rest", "dostype": "PDS3"}],
                   "filesystem": [{"dostype": "PDS3", "image": str(WB322), "part": "DH0", "path": "L/pfs3aio"}]},
        "system": {"cpu": "68020"},
        "step": [{"name": "pfs3", "settings": {"script": "Pkg:Install", "cwd": "Pkg:", "sys": "DH0:"},
                  "volume": [{"host": "pkg", "name": "Pkg"}],
                  "assigns": {"C": "DH9:C"}}],
    }
    # real C: commands come from the 3.2.2 hardfile, mounted read-only as DH9
    config["step"][0]["volume"].append({"image": str(WB322), "part": "DH0", "device": "DH9"})
    results = Build(config, str(tmp_path)).run(log=lambda *a: None)
    assert [r.status for r in results] == ["ok"], [r.message for r in results]
    info = subprocess.run([os.path.join(os.path.dirname(sys.executable), "rdbtool"), "-r", str(tmp_path / "t.hdf"),
                           "info"], capture_output=True, text=True).stdout
    assert "PDS3/0x50445303" in info and "FileSystem #0 PDS3" in info
    work = AdfsBackend(str(tmp_path / "t.hdf"), part="DH1")
    try:
        assert type(work.vol).__name__ == "PFS3Volume"
        assert work.read(["Docs", "readme"]) == b"on pfs3"
        assert work.stat(["Docs", "readme"]).protect & 0x40
        assert b"readme" in work.read(["listing"])  # written by C:List running under vamos
    finally:
        work.close()


def test_build_common_volume_and_step_override(tmp_path):
    """A build-level volume is mounted in every step; a step's own volume of the
    same name replaces it for that step."""
    from buildhdf.amigafs.adfs import AdfsBackend
    from buildhdf.build import Build

    for d, text in (("downloads/one", "first"), ("downloads/two", "second"), ("other", "override")):
        (tmp_path / d).mkdir(parents=True)
        (tmp_path / d / "Install").write_text(f'(textfile (dest "SYS:{d.replace("/", "_")}") (append "{text}"))\n')
    config = {
        "target": {"image": "t.hdf", "size": "8Mi", "partition": [{"name": "DH0", "label": "System", "size": "rest"}]},
        "volume": [{"host": "downloads", "name": "Downloads"}],
        "step": [
            {"name": "a", "settings": {"script": "Downloads:one/Install", "cwd": "Downloads:one", "sys": "DH0:"}},
            {"name": "b", "settings": {"script": "Downloads:two/Install", "cwd": "Downloads:two", "sys": "DH0:"}},
            {"name": "c", "settings": {"script": "Downloads:Install", "cwd": "Downloads:", "sys": "DH0:"},
             "volume": [{"host": "other", "name": "Downloads"}]},
        ],
    }
    results = Build(config, str(tmp_path)).run(log=lambda *a: None)
    assert [r.status for r in results] == ["ok", "ok", "ok"], [r.message for r in results]
    b = AdfsBackend(str(tmp_path / "t.hdf"), part="DH0")
    try:
        assert b.read(["downloads_one"]) == b"first" and b.read(["downloads_two"]) == b"second"
        assert b.read(["other"]) == b"override"
    finally:
        b.close()


def test_icon_defaults_to_script_info(tmp_path):
    from buildhdf.job import Job

    (tmp_path / "pkg" / "Install").mkdir(parents=True)
    (tmp_path / "pkg" / "Install" / "Setup").write_text('(set i @icon) (set e (exists "Setup"))\n')
    (tmp_path / "pkg" / "Other.info").write_text("")
    vol = [{"host": str(tmp_path / "pkg"), "name": "Pkg"}]
    it, res = Job({"settings": {"script": "Pkg:Install/Setup"}, "volume": vol}, str(tmp_path)).run()
    assert res.status == "ok", res.message
    assert it.vars["i"] == "Pkg:Install/Setup.info"
    assert it.vars["e"] == 1  # the current dir is the script's drawer
    it, res = Job({"settings": {"script": "Pkg:Install/Setup", "icon": "Pkg:Other.info"}, "volume": vol},
                  str(tmp_path)).run()
    assert it.vars["i"] == "Pkg:Other.info"  # an explicit icon wins
