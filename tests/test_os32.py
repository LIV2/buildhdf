"""AmigaOS 3.2 support: .Z unpacking, icons/tooltypes, DAControl, ISO, full install."""

import os
from pathlib import Path

import pytest

from test_fs_builtins import make_env, run
from buildhdf.icons import Icon, build_drawer_icon
from buildhdf.unixcompress import decompress, is_compressed

ISO = Path(os.environ.get("BUILDHDF_OS32_ISO", Path(__file__).resolve().parent.parent / "media" / "AmigaOS3.2CD.iso"))


# ------------------------------------------------------------ compress(1)


def lzw_compress(data: bytes, maxbits: int = 12) -> bytes:
    """Minimal compress(1) encoder (block mode), only for testing the decoder."""
    out_bits = []
    table = {bytes([i]): i for i in range(256)}
    free, n_bits, maxcode = 257, 9, 511
    codes = []
    w = b""
    for c in data:
        wc = w + bytes([c])
        if wc in table:
            w = wc
            continue
        codes.append((table[w], n_bits))
        # as compress.c: after writing a code, grow if free_ent > maxcode,
        # then add the new table entry
        if free > maxcode and n_bits < maxbits:
            codes.append(("grow", n_bits))
            n_bits += 1
            maxcode = (1 << n_bits) - 1
        if free < (1 << maxbits):
            table[wc] = free
            free += 1
        w = bytes([c])
    if w:
        codes.append((table[w], n_bits))
    # pack LSB first; on width change pad to a group of n_bits bytes
    bitbuf, nbits, out = 0, 0, bytearray()
    group_bits = 0
    for code, width in codes:
        if code == "grow":
            pad = (-group_bits) % (width * 8)
            nbits += pad
            group_bits = 0
            while nbits >= 8:
                out.append(bitbuf & 0xFF)
                bitbuf >>= 8
                nbits -= 8
            continue
        bitbuf |= code << nbits
        nbits += width
        group_bits += width
        while nbits >= 8:
            out.append(bitbuf & 0xFF)
            bitbuf >>= 8
            nbits -= 8
    if nbits:
        out.append(bitbuf & 0xFF)
    return b"\x1f\x9d" + bytes([0x80 | maxbits]) + bytes(out)


@pytest.mark.parametrize("data", [b"a", b"TOBEORNOTTOBEORTOBEORNOT" * 50, bytes(range(256)) * 40, os.urandom(20000)])
def test_decompress_roundtrip(data):
    z = lzw_compress(data)
    assert is_compressed(z)
    assert decompress(z) == data


def test_copyfiles_compression_unpacks():
    vfs = make_env()
    vfs.write("Src:Libs/x.catalog.Z", lzw_compress(b"catalog data" * 100))
    it, res, _ = run('(copyfiles (source "Src:Libs/x.catalog.Z") (dest "Work:Cat") (compression) (newname "x.catalog"))', vfs)
    assert res.status == "ok", res.message
    assert vfs.read("Work:Cat/x.catalog") == b"catalog data" * 100


# ----------------------------------------------------------------- icons


def test_icon_tooltypes_roundtrip():
    icon = Icon.parse(build_drawer_icon())
    assert icon.tooltypes is None and icon.default_tool is None
    icon.set_tooltype("DONOTWAIT", "")
    icon.set_tooltype("STARTPRI", "5")
    icon.default_tool = "SYS:Utilities/MultiView"
    icon.stack = 8192
    data = icon.serialize()
    again = Icon.parse(data)
    assert again.tooltypes == ["DONOTWAIT", "STARTPRI=5"]
    assert again.default_tool == "SYS:Utilities/MultiView" and again.stack == 8192
    assert again.serialize() == data
    again.set_tooltype("startpri", "1")
    again.set_tooltype("DONOTWAIT", None)
    assert again.tooltypes == ["startpri=1"]


def test_new_tooltype_above_newicons_image():
    """A NewIcons icon's image is in tool types after its marker line: a new tool
    type goes above it (and the blank line before it), as WBDock2's LCARS icon."""
    icon = Icon.parse(build_drawer_icon())
    icon.tooltypes = ["STYLE=L", " ", "*** DON'T EDIT THE FOLLOWING LINES!! ***", "IM1=abc"]
    icon.set_tooltype("DONOTWAIT", "")
    assert icon.tooltypes == ["STYLE=L", "DONOTWAIT", " ", "*** DON'T EDIT THE FOLLOWING LINES!! ***", "IM1=abc"]


def test_tooltype_iconinfo_and_copytooltypes():
    vfs = make_env()
    vfs.write("Work:App.info", build_drawer_icon())
    vfs.write("Work:Other.info", build_drawer_icon())
    it, res, _ = run("""
        (tooltype (dest "Work:App") (settooltype "UNIT" "") (settooltype "PUBSCREEN" "Workbench") (setstack 16384))
        (iconinfo (dest "Work:App.info") (gettooltype "PUBSCREEN" ps) (getstack st) (getdefaulttool dt))
        (run "CopyToolTypes Work:App.info Work:Other.info STACK QUIET")
        (iconinfo (dest "Work:Other") (gettooltype "UNIT" unit) (getstack st2))
        (set missing (tooltype (dest "Work:nope") (settooltype "X" "1")))
    """, vfs)
    assert res.status == "ok", res.message
    assert (it.vars["ps"], it.vars["st"], it.vars["dt"]) == ("Workbench", 16384, "")
    assert (it.vars["unit"], it.vars["st2"]) == ("", 16384)
    assert Icon.parse(vfs.read("Work:Other.info")).tooltypes == ["UNIT", "PUBSCREEN=Workbench"]
    assert it.vars["missing"] == 0


# ------------------------------------------------------ 3.2 commands


def _adf_bytes(label: str) -> bytes:
    import tempfile

    from amitools.fs.ADFSVolume import ADFSVolume
    from amitools.fs.blkdev.BlkDevFactory import BlkDevFactory
    from amitools.fs.FSString import FSString

    with tempfile.TemporaryDirectory() as d:
        p = os.path.join(d, "x.adf")
        blk = BlkDevFactory().create(p)
        vol = ADFSVolume(blk)
        vol.create(FSString(label))
        vol.create_dir(FSString("Keymaps"))
        vol.close()
        blk.close()
        return open(p, "rb").read()


def test_dacontrol_load_eject_and_getdevice():
    vfs = make_env()
    vfs.mkdir("Src:ADF")
    vfs.write("Src:ADF/Storage3.2.adf", _adf_bytes("Storage3.2"))
    it, res, _ = run("""
        (run "DAControl ENABLECACHE=YES CACHESIZE=901120 LOAD \\"Src:ADF/Storage3.2.adf\\"")
        (set a (exists "Storage3.2:Keymaps"))
        (set dev (getdevice "Storage3.2:"))
        (run (cat "DAControl TIMEOUT 15 EJECT DEVICE \\"" dev "\\""))
        (set b (exists "Storage3.2:Keymaps"))
        (run "DAControl load Src:ADF/Storage3.2.adf device da3:")
        (set c (getdevice "Storage3.2:"))
    """, vfs)
    assert res.status == "ok", res.message
    assert (it.vars["a"], it.vars["dev"], it.vars["b"], it.vars["c"]) == (2, "DA0", 0, "da3")
    vfs.close()


def test_amigamodel_cpu_guessbootdev_to():
    from buildhdf.answers import Answers
    from buildhdf.interp import Interpreter
    from buildhdf.parser import parse

    vfs = make_env()
    src = """
        (run "Src:C/AmigaModel to ENV:AmigaModel" (safe))
        (run "Src:C/CPU CPUType to ENV:CPU" (safe))
        (run "Src:C/GuessBootDev Install3.2: TO ENV:BootDev" (safe))
        (set m (getenv "AmigaModel")) (set c (getenv "CPU")) (set b (getenv "BootDev"))
    """
    it = Interpreter(parse(src), vfs=vfs, cwd="Src:",
                     answers=Answers(settings={"boot-dev": "DH0:"}, system={"model": "A4000", "cpu": "68040"}))
    assert it.run().status == "ok"
    # A4000 prints as the real AmigaModel does: the scripts look for A4000D/A4000T
    assert (it.vars["m"], it.vars["c"], it.vars["b"]) == ("A4000D\n", "68040\n", "DH0:\n")


def test_v44_stubs():
    it, res, _ = run('(set r (reboot)) (effect "center" "horizontal" $000000 $0000ff) (set w (querydisplay "screen" "width"))')
    assert res.status == "ok" and it.vars["r"] == 0 and it.vars["w"] == 640


# --------------------------------------------------------- ISO + full run


@pytest.fixture(scope="module")
def iso():
    if not ISO.exists():
        pytest.skip(f"{ISO} not found (set BUILDHDF_OS32_ISO)")
    return ISO


def test_iso_backend(iso):
    from buildhdf.amigafs.iso import IsoBackend

    b = IsoBackend(str(iso))
    try:
        assert b.label == "AmigaOS3.2CD"
        assert b.stat(["install", "STARTHERE"]).name == "StartHere"
        assert len(b.read(["ADF", "Install3.2.adf"])) == 901120
    finally:
        b.close()


def _tool(name):
    import sys

    return os.path.join(os.path.dirname(sys.executable), name)


def test_full_install_32(tmp_path, iso):
    import subprocess

    from buildhdf.amigafs.adfs import AdfsBackend
    from buildhdf.job import Job
    from buildhdf.keymaps import parse_input_prefs

    hdf = tmp_path / "sys32.hdf"
    subprocess.run([_tool("rdbtool"), str(hdf), "create", "size=120Mi", "+", "init", "+", "add", "size=100%",
                    "name=DH0", "fs=DOS3", "bootable=true"], check=True, capture_output=True)
    subprocess.run([_tool("xdftool"), str(hdf), "open", "part=DH0", "+", "format", "Workbench", "ffs+intl"],
                   check=True, capture_output=True)
    config = {
        "settings": {"script": "Install3.2:Install/Install", "icon": "Install3.2:Install/English.info",
                     "sys": "AmigaOS3.2CD:", "boot-dev": "DH0:", "language": "english"},
        "system": {"kickstart": "47.96", "model": "A1200", "cpu": "68020", "total-mem": "16777216"},
        "volume": [{"iso": str(iso), "device": "CD0"},
                   {"image": "AmigaOS3.2CD:ADF/Install3.2.adf", "device": "DA0"},
                   {"image": str(hdf), "part": "DH0", "device": "DH0", "write": True}],
        "answer": [
            {"function": "askchoice", "prompt": "Please select", "value": "Install Release 3.2"},
            {"function": "askoptions", "prompt": "Which languages", "value": ["English", "Deutsch"]},
            {"function": "askoptions", "prompt": "Which keymaps", "always": True, "value": []},
        ],
        "keymaps": {"install": ["gb"], "active": "d", "mount": ["AmigaOS3.2CD:ADF/Storage3.2.adf"],
                    "sources": ["Storage3.2:Keymaps"]},
    }
    it, result = Job(config, str(tmp_path)).run()
    assert result.status == "ok", result.message
    assert not any(k in ("skipped", "error") for k, _ in it.events)
    loaded = [t for k, t in it.events if k == "action" and t.startswith("DAControl:") and "mounted" in t]
    assert any("Workbench3.2.adf" in t for t in loaded) and any("Locale-DE.adf" in t for t in loaded)

    b = AdfsBackend(str(hdf), part="DH0")
    try:
        names = {e.name.lower() for e in b.listdir([])}
        assert {"c", "libs", "devs", "prefs", "fonts", "locale", "storage", "tools", "classes"} <= names
        assert b.read(["S", "Startup-sequence"]).startswith(b"; $VER: Startup-Sequence_HardDrive 47")
        # German catalogs unpacked from .Z
        cat = b.read(["Locale", "Catalogs", "deutsch", "Sys", "dos.catalog"])
        assert cat[:4] == b"FORM"
        assert not any(e.name.endswith(".Z") for e in b.listdir(["Locale", "Catalogs", "deutsch", "Sys"]))
        assert sorted(e.name for e in b.listdir(["Devs", "Keymaps"])) == ["d", "d.info", "gb", "gb.info"]
        assert parse_input_prefs(b.read(["Prefs", "Env-Archive", "Sys", "input.prefs"]))["keymap"] == "d"
    finally:
        b.close()
