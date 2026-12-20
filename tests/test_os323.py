"""The AmigaOS 3.2.3 update (the os323 include), and what it needs:
local url: archives, level-1 drawer headers, DAControl INFO, Version RES and the
ROM's module versions, AmigaModel's names."""

import os
import struct
import subprocess
import sys
from pathlib import Path

import pytest

from buildhdf import fetch, kickstart
from buildhdf.amigafs.adfs import AdfsBackend
from buildhdf.build import Build
from buildhdf.job import Job

ROOT = Path(__file__).resolve().parent.parent
ISO = Path(os.environ.get("BUILDHDF_OS32_ISO", ROOT / "media" / "AmigaOS3.2CD.iso"))
UPDATE = Path(os.environ.get("BUILDHDF_OS323_LHA", ROOT / "media" / "AmigaOS-3.2.3.lha"))


def _tool(name):
    return os.path.join(os.path.dirname(sys.executable), name)


def _crc16(data: bytes) -> int:
    crc = 0
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def lha1_with_drawers(files) -> bytes:
    """Level-1 headers as Amiga LhA writes them: the file name in the base
    header, the drawer in an extended header (type 2, parts split by 0xFF)."""
    out = b""
    for path, data in files:
        drawer, _, name = path.rpartition("/")
        ext = (b"\x02" + drawer.replace("/", "\xff").encode("latin-1") + b"\0\0") if drawer else b""
        name = name.encode("latin-1")
        body = (b"-lh0-" + struct.pack("<IIIBBB", len(ext) + len(data), len(data), 0x00210000, 0x20, 1, len(name))
                + name + struct.pack("<H", _crc16(data)) + b"A" + struct.pack("<H", len(ext)))
        out += bytes([len(body), sum(body) & 0xFF]) + body + ext + data
    return out + b"\0"


def _adf(path: Path, label: str):
    subprocess.run([_tool("xdftool"), str(path), "create", "+", "format", label, "ffs"], check=True,
                   capture_output=True)


# ------------------------------------------------------------- archives


def test_level1_drawers_in_extended_headers(tmp_path):
    data = lha1_with_drawers([("Update3.2.3/ADFs/Update3.2.3.adf", b"adf"), ("Update3.2.3.info", b"icon")])
    assert fetch.lha_entries(data) == [("Update3.2.3/ADFs/Update3.2.3.adf", False), ("Update3.2.3.info", False)]
    (tmp_path / "u.lha").write_bytes(data)
    try:
        dest = Path(fetch.extract(str(tmp_path / "u.lha"), str(tmp_path / "u"), log=lambda m: None))
    except fetch.FetchError as e:
        pytest.skip(str(e))  # no extractor
    assert (dest / "Update3.2.3" / "ADFs" / "Update3.2.3.adf").read_bytes() == b"adf"


def test_url_takes_a_local_archive(tmp_path):
    (tmp_path / "media").mkdir()
    (tmp_path / "media" / "x.lha").write_bytes(lha1_with_drawers([("a/b", b"x")]))
    (tmp_path / "media" / "notes.txt").write_text("not an archive")
    assert fetch.archive("media/x.lha", str(tmp_path)) == str(tmp_path / "media" / "x.lha")
    with pytest.raises(fetch.FetchError, match="not an LHA or zip archive"):
        fetch.archive("media/notes.txt", str(tmp_path))
    with pytest.raises(fetch.FetchError, match="No such file"):
        fetch.archive("media/none.lha", str(tmp_path))
    assert fetch.is_url("https://aminet.net/x.lha") and fetch.is_url("file:///x.lha")
    assert not fetch.is_url("../media/x.lha") and not fetch.is_url("C:x")


# ------------------------------------------------------------------ ROMs


def _rom(kick=(47, 96), modules=(("exec.library", "exec 47.7 (12.11.2020)\r\n"), ("strap", "strap 45.1 (11.5.2018)"))):
    rom = bytearray(512 * 1024)
    base = 0xF80000
    struct.pack_into(">HH", rom, 12, *kick)
    off, strings = 0x100, 0x4000
    for name, ident in modules:
        n, i = strings, strings + 64
        rom[n:n + len(name)] = name.encode()
        rom[i:i + len(ident)] = ident.encode()
        struct.pack_into(">HIIBBBbII", rom, off, 0x4AFC, base + off, base + off + 26, 0, int(ident.split()[1].split(".")[0]),
                         9, 0, base + n, base + i)
        off, strings = off + 0x40, strings + 128
    return bytes(rom)


def test_read_rom_and_resolve(tmp_path):
    assert kickstart.read_rom(_rom()) == ("47.96", {"exec.library": "47.7", "strap": "45.1"})
    with pytest.raises(kickstart.RomError, match="encrypted"):
        kickstart.read_rom(b"AMIROMTYPE1" + bytes(100))
    with pytest.raises(kickstart.RomError, match="not a 256 or 512 KiB"):
        kickstart.read_rom(bytes(1000))
    # kickstart: alone: the measured 3.2 and 3.2.2 ROMs; others as before
    assert kickstart.resolve({"kickstart": "47.96"})["resident"]["exec.library"] == "47.7"
    assert kickstart.resolve({"kickstart": "47.111"})["resident"]["strap"] == "47.2"
    assert "resident" not in kickstart.resolve({"kickstart": "40.68"})
    # rom: gives the Kickstart too; resident: entries win
    (tmp_path / "k.rom").write_bytes(_rom(kick=(47, 111)))
    s = kickstart.resolve({"rom": "k.rom", "resident": {"strap": "47.2"}}, str(tmp_path))
    assert s["kickstart"] == "47.111" and s["resident"] == {"exec.library": "47.7", "strap": "47.2"}


def _job(tmp_path, script, system, volumes=()):
    (tmp_path / "s").write_text(script)
    return Job({"settings": {"script": str(tmp_path / "s")}, "system": system, "volume": list(volumes),
                "vamos": {"enabled": False}}, str(tmp_path)).run()


def test_version_res_and_getversion(tmp_path):
    it, res = _job(tmp_path, '(run "c:version res strap > ENV:StrapVer")\n'
                             '(set strap (getenv "StrapVer"))\n'
                             '(set rc (run "Version exec.library RES VERSION 47 REVISION 10"))\n'
                             '(set exec (getversion "exec.library" (resident)))\n', {"kickstart": "47.96"})
    assert res.status == "ok", res.message
    assert it.vars["strap"] == "strap 45.1\n" and it.vars["rc"] == 5  # exec 47.7 is older than 47.10
    assert it.vars["exec"] == (47 << 16) | 7


def test_only_rom_modules_are_resident(tmp_path):
    """AmiSSL and IBrowse tell AmigaOS 3 from 4, MorphOS and AROS by what is in
    memory, and the 68060 by its library: a name no Kickstart has isn't there."""
    it, res = _job(tmp_path, '(set icon (getversion "icon.library" (resident)))\n'
                             '(set newlib (getversion "newlib.library" (resident)))\n'
                             '(set mos (getversion "MorphOS" (resident)))\n'
                             '(set cpu (getversion "68060.library" (resident)))\n'
                             '(set rc (run "Version aros.library RES"))\n', {"kickstart": "40.68", "cpu": "68030"})
    assert res.status == "ok", res.message
    assert it.vars["icon"] == (40 << 16) | 68 and it.vars["rc"] == 20
    assert (it.vars["newlib"], it.vars["mos"], it.vars["cpu"]) == (0, 0, 0)
    it, res = _job(tmp_path, '(set cpu (getversion "68060.library" (resident)))\n', {"cpu": "68060"})
    assert it.vars["cpu"] != 0


def test_amigamodel_prints_what_the_real_one_does(tmp_path):
    it, res = _job(tmp_path, '(run "AmigaModel to ENV:M")\n(set m (getenv "M"))\n', {"model": "A4000"})
    assert res.status == "ok" and it.vars["m"] == "A4000D\n"


def test_dacontrol_info_columns(tmp_path):
    """The real DAControl's INFO table ("%-06s  %-7s  " "%-6s  %-10s  %s"): the
    3.2.3 update (like 3.2.2's) skips its 42-character header line, takes the
    device from the first 7 characters of a row and the image file from column 37."""
    (tmp_path / "media" / "ADFs").mkdir(parents=True)
    _adf(tmp_path / "media" / "ADFs" / "Update3.2.3.adf", "Update3.2.3")
    _adf(tmp_path / "media" / "ADFs" / "Locale3.2.3-EN.adf", "Locale3.2.3-EN")
    it, res = _job(tmp_path,
                   '(run "DAControl INFO > ENV:I1")\n'
                   '(run "DAControl LOAD \\"Media:ADFs/Locale3.2.3-EN.adf\\" WRITEPROTECTED=YES")\n'
                   '(set dev (getdevice "Locale3.2.3-EN:"))\n'
                   '(run "DAControl INFO > ENV:I2")\n'
                   '(run (cat "DAControl EJECT DEVICE " dev))\n'
                   '(run "DAControl INFO > ENV:I3")\n',
                   {}, [{"host": str(tmp_path / "media"), "name": "Media"},
                        {"image": "Media:ADFs/Update3.2.3.adf", "device": "DA0"}])
    assert res.status == "ok", res.message
    env = {k: it.vfs.read(f"ENV:{k}").decode() for k in ("I1", "I2", "I3")}
    header, *rows = env["I2"].splitlines(keepends=True)
    assert header == "Device  Type     Active  Access      File\n" and len(header) == 42
    assert [(r[:7].split(" ")[0], r[37:].rstrip("\n")) for r in rows] == [
        ("DA0", "Media:ADFs/Update3.2.3.adf"), ("DA1", "Media:ADFs/Locale3.2.3-EN.adf")]
    assert rows[0][8:15] == '3.5" DD' and rows[1][25:35] == "read-only "
    assert env["I3"] == env["I1"] and len(env["I1"].splitlines()) == 2  # DA1 ejected again


# --------------------------------------------------------- the real update


def _md5_list(path: Path) -> dict[str, str]:
    """Hyperion's InstallCheck list: "md5  SYS:path" lines -> {path: md5}."""
    out = {}
    for line in path.read_text("latin-1").splitlines():
        if line.strip():
            md5, name = line.split(None, 1)
            out[name.strip()] = md5
    return out


def test_install_32_and_update_323(tmp_path):
    """The os323 include on a new disk: 3.2 from the CD, then the 3.2.3
    update from the archive. The 3.2 ROM (exec 47.7, strap 45.1) gets the 3.2.3
    modules from the A4000D Modules ADF, which the script loads itself through
    DAControl. Every file is then checked against the MD5 lists the archive
    ships (Update3.2.3/InstallCheck)."""
    if not ISO.exists() or not UPDATE.exists():
        pytest.skip(f"{ISO} or {UPDATE} not found (set BUILDHDF_OS32_ISO, BUILDHDF_OS323_LHA)")
    import hashlib

    from buildhdf.amigafs import AmigaFSError
    from buildhdf.config import load

    from buildhdf import machine
    from buildhdf.search import BUILTIN_INCLUDES

    include = load(os.path.join(BUILTIN_INCLUDES, "os323.yaml"))
    steps = include["step"][:2]  # the OS; not what follows
    assert [s["name"] for s in steps] == ["AmigaOS 3.2", "AmigaOS 3.2.3"]
    steps[0]["volume"][0]["iso"] = str(ISO)  # the media, wherever the test variables put them
    steps[1]["volume"][0]["url"] = str(UPDATE)
    cfg = {
        "target": {"image": "t.hdf", "size": "200Mi", "partition": [{"name": "DH0", "label": "Workbench",
                                                                      "size": "rest", "bootable": True}]},
        "system": {"kickstart": "47.96", "model": "A4000", "cpu": "68040", "total-mem": 16777216},
        "options": machine.declared_options(include["options"])[0],  # the include's defaults: GlowIcons
        "step": steps,
    }
    results = Build(cfg, str(tmp_path)).run(log=lambda *a: None)
    assert [r.status for r in results] == ["ok", "ok"], [r.message for r in results]
    update = "\n".join(text for _, text in results[1].events)
    assert "OS323:Update3.2.3/ADFs/ModulesA4000D_3.2.3.adf mounted as DA1" in update

    check = Path(fetch.extract(str(UPDATE), str(tmp_path / "u"), log=lambda m: None)) / "Update3.2.3" / "InstallCheck"
    b = AdfsBackend(str(tmp_path / "t.hdf"), part="DH0")
    try:
        assert b.read(["Prefs", "Env-Archive", "Versions", "Release"]) == b"Release 3.2.3\n"
        assert [e.name for e in b.listdir(["Libs", "A4000D"])] == ["exec.library"]
        assert "LoadModule" in b.read(["S", "Startup-Sequence"]).decode("latin-1")

        def compare(listing):
            same, differ, missing = [], [], []
            for name, md5 in _md5_list(check / listing).items():
                try:
                    data = b.read(name.split(":", 1)[1].split("/"))
                except AmigaFSError:
                    missing.append(name)
                    continue
                (same if hashlib.md5(data).hexdigest() == md5 else differ).append(name)
            return same, differ, missing

        same, differ, missing = compare("AOS_FILES_MD5")
        assert len(same) > 300 and not differ, differ
        # no keymaps chosen (keymaps: install: []); PAL went to Devs/Monitors, as
        # it does on a PAL machine; T/ed-backup is a leftover on Hyperion's system
        assert [m for m in missing if not m.startswith("SYS:Devs/Keymaps/")] == [
            "SYS:Storage/Monitors/PAL", "SYS:T/ed-backup"], missing
        assert b.stat(["Devs", "Monitors", "PAL"]) is not None
        # the modules list covers every model; the A4000D's are the ones installed
        same, differ, _ = compare("AOS_MODULES_MD5")
        assert "SYS:Libs/A4000D/exec.library" in same and not differ, differ
    finally:
        b.close()
