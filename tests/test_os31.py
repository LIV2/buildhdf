"""Acceptance tests against the real AmigaOS 3.1 Install script."""

from buildhdf.interp import Interpreter
from buildhdf.parser import parse_bytes


def test_parses(os31_install_script):
    nodes = parse_bytes(os31_install_script)
    it = Interpreter(nodes)
    assert set(it.procs) == {"update", "dolocale", "terminate"}
    assert it.has_welcome


def test_english_strings_and_kickstart_check(os31_install_script):
    """Without volumes the script runs until its first filesystem statement."""
    it = Interpreter(parse_bytes(os31_install_script), language="english", icon="Install3.1:Install/English.info")
    result = it.run()
    assert result.status == "error" and "no volumes configured" in result.message
    assert it.vars["default_lang"] == 4
    assert it.vars["askforworkbench"] == 0  # (set askForWorkbench FALSE)
    assert "Install Release 3.1" in it.vars["#ask-function-1"]


def _tool(name):
    import os
    import sys

    return os.path.join(os.path.dirname(sys.executable), name)


def test_full_install_onto_hdf(tmp_path, os31_install_script):
    """The complete 3.1 install from the six floppies onto a new RDB hardfile."""
    import subprocess

    from conftest import ADF_DIR, read_adf_file
    from buildhdf.amigafs.adfs import AdfsBackend
    from buildhdf.job import Job

    hdf = tmp_path / "sys31.hdf"
    subprocess.run([_tool("rdbtool"), str(hdf), "create", "size=60Mi", "+", "init", "+", "add", "size=100%",
                    "name=DH0", "fs=DOS3", "bootable=true"], check=True, capture_output=True)
    subprocess.run([_tool("xdftool"), str(hdf), "open", "part=DH0", "+", "format", "Workbench", "ffs+intl"],
                   check=True, capture_output=True)
    disks = ["install", "workbench", "extras", "locale", "fonts", "storage"]
    config = {
        "settings": {"script": "Install3.1:Install/Install", "icon": "Install3.1:Install/English.info",
                     "sys": "Install3.1:", "boot-dev": "DH0:", "language": "english"},
        "volume": [{"image": str(ADF_DIR / f"amiga-os-310-{d}.adf")} for d in disks]
        + [{"image": str(hdf), "part": "DH0", "device": "DH0", "write": True}],
        "answer": [
            {"function": "askbool", "prompt": 'Select "Install Release 3.1"', "value": "Install Release 3.1"},
            {"function": "askoptions", "prompt": "language", "value": ["English", "Deutsch"]},
            {"function": "askoptions", "prompt": "printer", "value": ["HP Printers"]},
            {"function": "askoptions", "prompt": "keymap", "value": []},
        ],
        "keymaps": {"install": ["gb"], "active": "d", "sources": ["Storage3.1:Keymaps"]},
    }
    it, result = Job(config, str(tmp_path)).run()
    assert result.status == "ok", result.message
    # UpdateWBFiles ran under vamos (it returns 20 on a fresh disk: nothing to convert)
    from buildhdf.vamos import find_vamos

    if find_vamos():
        assert any(k == "vamos-run" and "UpdateWBFiles" in t for k, t in it.events)
    assert not any(k == "skipped" for k, _ in it.events)

    b = AdfsBackend(str(hdf), part="DH0")
    try:
        names = {e.name for e in b.listdir([])}
        assert {"C", "Libs", "Devs", "Prefs", "Fonts", "Locale", "Storage", "Storage.info", "Tools", "Disk.info"} <= names
        # S:Startup-Sequence is the hard drive version from the Install disk
        install_adf = ADF_DIR / "amiga-os-310-install.adf"
        assert b.read(["S", "Startup-Sequence"]) == bytes(read_adf_file(install_adf, "Update/Startup-HardDrive"))
        # PAL monitor moved out of Storage; selected printer installed
        assert b.stat(["Devs", "Monitors", "PAL"]) is not None and b.stat(["Storage", "Monitors", "PAL"]) is None
        assert any(e.name.startswith("HP_") for e in b.listdir(["Devs", "Printers"]))
        # German catalogs installed, no English catalog directory needed
        assert b.stat(["Locale", "Catalogs", "deutsch", "Sys"]) is not None
        assert b.stat(["Locale", "Languages", "deutsch.language"]) is not None
        # IconPos positions from the end of the script
        from buildhdf.icons import get_positions
        from buildhdf.keymaps import parse_input_prefs

        assert get_positions(b.read(["Storage.info"])) == {"x": 270, "y": 38, "dx": 480, "dy": 77, "dw": 107, "dh": 199}
        # only the selected keymaps, the active one in input.prefs
        assert sorted(e.name for e in b.listdir(["Devs", "Keymaps"])) == ["d", "d.info", "gb", "gb.info"]
        assert parse_input_prefs(b.read(["Prefs", "Env-Archive", "Sys", "input.prefs"]))["keymap"] == "d"
        # files are cloned from the floppy, including the date's ticks
        wb = AdfsBackend(str(ADF_DIR / "amiga-os-310-workbench.adf"))
        src, dst = wb.stat(["C", "Copy"]), b.stat(["C", "Copy"])
        assert (src.size, src.protect, src.date) == (dst.size, dst.protect, dst.date)
        wb.close()
    finally:
        b.close()


def test_include_on_new_disk(tmp_path, os31_install_script):
    """examples/include/os31.yaml as a build's first step: 3.1 from the six floppies
    onto a new hardfile with two partitions, for a 3.1 ROM."""
    from pathlib import Path

    from conftest import ADF_DIR
    from buildhdf.amigafs.adfs import AdfsBackend
    from buildhdf.build import Build
    from buildhdf.config import load

    steps = load(str(Path(__file__).resolve().parent.parent / "examples" / "include" / "os31.yaml"))["step"][:1]
    assert [s["name"] for s in steps] == ["AmigaOS 3.1"]  # the OS; not MMULib after it
    for vol in steps[0]["volume"]:  # the floppies, wherever BUILDHDF_ADF_DIR puts them
        vol["image"] = str(ADF_DIR / Path(vol["image"]).name)
    cfg = {
        "target": {"image": "t.hdf", "size": "100Mi", "partition": [
            {"name": "DH0", "label": "Workbench", "size": "60Mi", "bootable": True},
            {"name": "DH1", "label": "Work", "size": "rest"}]},
        "system": {"kickstart": "40.68", "model": "A1200"},
        "step": steps,
    }
    results = Build(cfg, str(tmp_path)).run(log=lambda *a: None)
    assert [r.status for r in results] == ["ok"], [r.message for r in results]
    b = AdfsBackend(str(tmp_path / "t.hdf"), part="DH0")
    try:
        names = lambda path: sorted(e.name for e in b.listdir(path))  # noqa: E731
        assert b.read(["S", "Startup-Sequence"]).startswith(b"; $VER: Startup-Sequence_HardDrive")
        assert names(["Locale", "Catalogs"]) == ["english"]
        assert names(["Devs", "Printers"]) == ["Generic", "Generic.info"]
        assert names(["Devs", "Keymaps"]) == []  # usa is in ROM
        assert b.stat(["Prefs", "Env-Archive", "Sys", "input.prefs"]) is None
        # (makedir "Storage" (infos)) gets the Workbench floppy's drawer picture, as
        # icon.library's built-in default drawer gives it on a real 3.1 Amiga
        wb = AdfsBackend(str(ADF_DIR / "amiga-os-310-workbench.adf"))
        drawer = bytes(wb.read(["Utilities.info"]))
        wb.close()
        image = slice(78 + 56, 78 + 56 + 20 + 224)  # the Image after DiskObject and DrawerData
        assert bytes(b.read(["Storage.info"]))[image] == drawer[image]
    finally:
        b.close()


def test_german_strings(os31_install_script):
    it = Interpreter(parse_bytes(os31_install_script), language="deutsch")
    it.run()
    assert it.vars["default_lang"] == 2  # askoptions bitmask: bit 1 = Deutsch
