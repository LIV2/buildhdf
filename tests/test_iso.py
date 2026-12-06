"""ISO 9660 volumes: Rock Ridge names, Latin-1 names and the Amiga "AS" system use
records (protection bits and comments) that the AmigaOS 3.9 CD carries."""

import io
import os
from pathlib import Path

import pycdlib
import pytest

from buildhdf.amigafs import iso
from buildhdf.amigafs.iso import IsoBackend, parse_amiga_records, take_amiga_records

ROOT = Path(__file__).resolve().parent.parent
OS39_ISO = Path(os.environ.get("BUILDHDF_OS39_ISO", ROOT / "media" / "AmigaOS39.iso"))


def _su(sig: bytes, data: bytes, version: int = 1) -> bytes:
    """One system use entry: SIG(2) LEN(1) VERSION(1) DATA."""
    return sig + bytes([4 + len(data), version]) + data


def _as(protection=None, comment=None, more=False) -> bytes:
    flags = (1 if protection is not None else 0) | (2 if comment is not None else 0) | (4 if more else 0)
    data = bytes([flags])
    if protection is not None:
        data += protection.to_bytes(4, "big")
    if comment is not None:
        data += bytes([len(comment) + 1]) + comment
    return _su(b"AS", data)


def test_amiga_records_are_taken_out_and_read():
    """As on the 3.9 CD: 'AS' LEN 1 FLAGS, then the protection (big-endian, HSPARWED
    in the low byte) and a comment whose length byte counts itself; FLAGS bit 2
    continues the comment in the next AS entry."""
    rr, nm = _su(b"RR", b"\x01"), _su(b"NM", b"\x00Startup-Sequence")
    a1 = _as(0x42, b"first half, ", more=True)
    a2 = _as(comment=b"second half")
    area = rr + a1 + nm + a2 + b"\0"  # a pad byte at the end stays
    rest, found = take_amiga_records(area)
    assert rest == rr + nm + b"\0" and found == [a1, a2]
    assert parse_amiga_records(found) == (0x42, "first half, second half")
    assert parse_amiga_records([_as(0)]) == (0, "")
    # bytes_to_skip: the start is left alone; an ST entry ends the scan
    st = _su(b"ST", b"")
    assert take_amiga_records(b"XX" + a1 + st + a2, 2) == (b"XX" + st + a2, [a1])


def test_pycdlib_parses_an_area_with_amiga_records():
    """pycdlib refuses system use records it doesn't know ("Unknown SUSP record");
    with the patch the AS entries are skipped and collected for the open ISO."""
    from pycdlib import rockridge

    iso._patch_pycdlib()
    iso._patch_pycdlib()  # only once
    area = _su(b"RR", b"\x09") + _su(b"NM", b"\x00.backdrop") + _as(0x02)
    rr = rockridge.RockRidge()
    iso._collecting = {}
    try:
        rr.parse(area, False, 0, False, b".BACKDROP;1")
        assert rr.name() == b".backdrop"
        assert iso._collecting[id(rr)][1] == [_as(0x02)]
    finally:
        iso._collecting = None


def _make_iso(path: Path):
    """A Rock Ridge ISO: upper-case ISO names, the real ones in NM records, and a
    drawer whose name becomes Latin-1 "español" (pycdlib writes only UTF-8, so the
    bytes are patched afterwards, as an Amiga CD has them)."""
    cd = pycdlib.PyCdlib()
    cd.new(interchange_level=3, rock_ridge="1.09", vol_ident="TestCD")
    cd.add_directory("/CATALOGS", rr_name="Catalogs")
    cd.add_directory("/CATALOGS/ESPAXOL", rr_name="espaxol")
    cd.add_fp(io.BytesIO(b"hola"), 4, "/CATALOGS/ESPAXOL/AHI.CAT;1", rr_name="ahi.catalog")
    cd.add_fp(io.BytesIO(b"x" * 5000), 5000, "/README.TXT;1", rr_name="ReadMe.txt")
    cd.write(str(path))
    cd.close()
    data = path.read_bytes()
    data = data.replace(b"ESPAXOL", b"ESPA\xd1OL").replace(b"espaxol", b"espa\xf1ol")
    path.write_bytes(data)


def test_rock_ridge_and_latin1_names(tmp_path):
    _make_iso(tmp_path / "t.iso")
    b = IsoBackend(str(tmp_path / "t.iso"))
    try:
        assert b.label == "TestCD"
        assert sorted(e.name for e in b.listdir([])) == ["Catalogs", "ReadMe.txt"]
        # pycdlib's own path lookup encodes names as UTF-8 and can't find this one
        assert [e.name for e in b.listdir(["catalogs", "ESPAÑOL"])] == ["ahi.catalog"]
        assert b.read(["Catalogs", "español", "AHI.catalog"]) == b"hola"
        assert b.read(["readme.txt"]) == b"x" * 5000
        e = b.stat(["ReadMe.txt"])
        assert (e.name, e.is_dir, e.size, e.protect, e.comment) == ("ReadMe.txt", False, 5000, 0, "")
        assert b.stat(["Catalogs", "nope"]) is None
    finally:
        b.close()


def test_amigaos39_cd():
    """The AmigaOS 3.9 CD (MakeCD): Rock Ridge names, AS protection bits and
    comments, Latin-1 drawer names."""
    if not OS39_ISO.exists():
        pytest.skip(f"{OS39_ISO} not found (set BUILDHDF_OS39_ISO)")
    b = IsoBackend(str(OS39_ISO))
    try:
        assert b.label == "AmigaOS3.9"
        names = {e.name for e in b.listdir([])}
        assert {".backdrop", "OS-Version3.9", "Contribution"} <= names
        assert "OS3.9Install" in {e.name for e in b.listdir(["OS-Version3.9"])}
        seq = b.stat(["OS-Version3.9", "Workbench3.5", "S", "Startup-Sequence"])
        assert seq.protect & 0x40  # the script bit
        assert [e.name for e in b.listdir(["Contribution", "AHI5", "User", "Catalogs", "español"])]
        cached = b.stat(["OS-Version3.9", "Internet", "AWeb3SE", "Cache", "AWCD09", "00000049"])
        assert cached.comment == "http://www.haage-partner.com"
        assert b.read([".backdrop"]).startswith(b"AmigaOS3.9:")
    finally:
        b.close()
