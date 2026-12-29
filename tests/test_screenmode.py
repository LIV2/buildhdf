"""screenmode: the Workbench's screen mode, native or from Picasso96's settings."""

import struct

import pytest

from buildhdf.screenmode import (P96Resolution, ScreenModeError, _rtg_id, mode_lines, p96_resolutions,
                                 parse_formats, prefs_bytes, resolve)


def _chunk(cid: bytes, body: bytes) -> bytes:
    return cid + struct.pack(">I", len(body)) + body + (b"\0" if len(body) & 1 else b"")


def _rshd(rid, w, h, name):
    return _chunk(b"RSHD", struct.pack(">IHHHHH", rid, w, h, 1, 2, 2) + name.encode().ljust(22, b"\0"))


def _mihd(w, h, bits, on=True):
    return _chunk(b"MIHD", struct.pack(">IHHBB", 1 if on else 0, w, h, bits, 0x18) + bytes(24))


def settings(*resolutions):
    """A Picasso96Settings file: (id, w, h, name, {bits: on}) per resolution."""
    body = b"P96S" + _chunk(b"BDNM", b"ZZ9000".ljust(32, b"\0"))
    for rid, w, h, name, depths in resolutions:
        body += _rshd(rid, w, h, name) + b"".join(_mihd(w, h, b, on) for b, on in depths.items())
    return b"FORM" + struct.pack(">I", len(body)) + body


ZZ = settings((0x50001000, 1280, 720, "ZZ9000:1280x720", {8: True, 16: True, 32: True}),
              (0x50021000, 320, 200, "ZZ9000:320x200", {8: True, 16: False, 32: True}))
ZZ_FORMATS = parse_formats("15=R5G5B5,16=R5G6B5,32=B8G8R8A8")


def test_the_ids_measured_with_uaegfx():
    """WinUAE, Picasso96 3.7.0, uaegfx's 320x200 (0x5000): ScreenMode saved these."""
    r = P96Resolution("UAE:320x200", 320, 200, 0x50001000, {8: True, 16: True, 32: True})
    uae = {16: "R5G6B5PC", 32: "B8G8R8A8"}
    assert [_rtg_id(r, b, uae) for b in (8, 16, 32)] == [0x50001000, 0x50001100, 0x50001303]


def test_the_ids_ScreenMode_saved_on_an_A4000_with_a_ZZ9000():
    """ENVARC:Sys/screenmode.prefs from an A4000's CF card, saved by ScreenMode for
    ZZ9000:1024x768 in 16 bit; its settings have that resolution as 0x50061000."""
    saved = bytes.fromhex("464f524d000000365052454650524844000000060000000000005343524d0000001c"
                          "0000000000000000000000000000000050061102ffffffff00100001")
    zz = settings((0x50061000, 1024, 768, "ZZ9000:1024x768", {8: True, 16: True, 32: True}))
    assert prefs_bytes(*resolve("1024x768x16", settings=zz, formats=ZZ_FORMATS)) == saved


def test_rtg_librarys_format_words():
    """rtg.library's table: the B5..PC formats take 0x202 and 0x203; a format of
    another depth is refused."""
    r = P96Resolution("X:640x480", 640, 480, 0x50001000, {15: True, 16: True, 24: True})
    assert _rtg_id(r, 16, {16: "B5G6R5PC"}) == 0x50001202
    assert _rtg_id(r, 15, {15: "B5G5R5PC"}) == 0x50001203
    assert _rtg_id(r, 15, {15: "R5G5B5"}) == 0x50001103
    assert _rtg_id(r, 24, {24: "B8G8R8"}) == 0x50001201
    with pytest.raises(ScreenModeError, match="R5G5B5 is not a 16-bit Picasso96 format"):
        _rtg_id(r, 16, {16: "R5G5B5"})


def test_picasso96_settings_and_modes():
    rs = p96_resolutions(ZZ)
    assert [(r.name, r.width, r.height, r.id, r.depths) for r in rs] == [
        ("ZZ9000:1280x720", 1280, 720, 0x50001000, {8: True, 16: True, 32: True}),
        ("ZZ9000:320x200", 320, 200, 0x50021000, {8: True, 16: False, 32: True})]
    assert resolve("1280x720x8", settings=ZZ, formats=ZZ_FORMATS) == (0x50001000, 8)
    assert resolve("1280x720x16", settings=ZZ, formats=ZZ_FORMATS) == (0x50001102, 16)
    assert resolve("zz9000:320x200x32", settings=ZZ, formats=ZZ_FORMATS) == (0x50021303, 24)
    with pytest.raises(ScreenModeError, match="has 8 bit, 16 bit, 32 bit, not 24 bit"):
        resolve("1280x720x24", settings=ZZ, formats=ZZ_FORMATS)
    with pytest.raises(ScreenModeError, match="switched off"):
        resolve("320x200x16", settings=ZZ, formats=ZZ_FORMATS)
    with pytest.raises(ScreenModeError, match="no 800x600.*it has: ZZ9000:1280x720, ZZ9000:320x200"):
        resolve("800x600x8", settings=ZZ, formats=ZZ_FORMATS)
    with pytest.raises(ScreenModeError, match="pixel format the card uses for 16 bit"):
        resolve("1280x720x16", settings=ZZ, formats={})
    with pytest.raises(ScreenModeError, match="no DEVS:Picasso96Settings"):
        resolve("1280x720x16", formats=ZZ_FORMATS)
    with pytest.raises(ScreenModeError, match="has its depth in it"):
        resolve("1280x720x16", depth=8, settings=ZZ, formats=ZZ_FORMATS)
    two = settings((0x50001000, 640, 480, "ZZ9000:640x480", {8: True}), (0x50011000, 640, 480, "UAE:640x480", {8: True}))
    with pytest.raises(ScreenModeError, match="there for UAE, ZZ9000: name the board"):
        resolve("640x480x8", settings=two)
    assert resolve("UAE:640x480x8", settings=two) == (0x50011000, 8)
    assert "ZZ9000:320x200x16".ljust(32) + " 0x50021102  (switched off)" in mode_lines(ZZ, ZZ_FORMATS)


def test_native_modes_and_depths():
    assert resolve("PAL:High Res") == (0x00029000, 4)
    assert resolve("pal:highreslaced", depth=8, chiprev="AGA") == (0x00029004, 8)
    assert resolve("NTSC:Super-High Res Laced", chiprev="AGA") == (0x00019024, 4)
    assert resolve("Multiscan:Productivity", chiprev="ECS") == (0x00039024, 2)
    with pytest.raises(ScreenModeError, match="1 to 4 without the AGA chips"):
        resolve("PAL:High Res", depth=8, chiprev="ECS")
    assert resolve("0x000a8004") == (0x000A8004, 4)
    with pytest.raises(ScreenModeError, match="not a mode"):
        resolve("PAL:Hires Interlaced")


def test_prefs_bytes_are_what_screenmode_saves():
    """The file ScreenMode saved in WinUAE for UAE: 320x200 16bit PC."""
    saved = bytes.fromhex("464f524d000000365052454650524844000000060000000000005343524d0000001c"
                          "0000000000000000000000000000000050001100ffffffff00100001")
    assert prefs_bytes(0x50001100, 16) == saved


def test_screenmode_action(tmp_path):
    """screenmode: on an image: the ID from its DEVS:Picasso96Settings, into
    ENVARC:Sys/screenmode.prefs; a mode that isn't there stops the job."""
    from test_fetch import _system
    from buildhdf.amigafs.adfs import AdfsBackend
    from buildhdf.job import Job

    hdf, target = _system(tmp_path)
    b = AdfsBackend(str(hdf), part="DH0", read_only=False)
    for d in (["Devs"], ["Prefs"], ["Prefs", "Env-Archive"], ["Prefs", "Env-Archive", "Sys"]):
        b.mkdir(d)
    b.write(["Devs", "Picasso96Settings"], ZZ)
    b.close()

    def run(action):
        return Job({"actions": [action], "settings": {"sys": "DH0:"}, "volume": target}, str(tmp_path)).run()[1]

    assert run({"screenmode": "1280x720x16", "formats": {16: "R5G6B5", 32: "B8G8R8A8"}}).status == "ok"
    b = AdfsBackend(str(hdf), part="DH0")
    try:
        data = b.read(["Prefs", "Env-Archive", "Sys", "screenmode.prefs"])
    finally:
        b.close()
    assert data == prefs_bytes(0x50001102, 16)
    result = run({"screenmode": "1280x720x24", "formats": "32=B8G8R8A8"})
    assert result.status in ("error", "abort") and "not 24 bit" in result.message
    with pytest.raises(ValueError, match="BITS=FORMAT"):
        run({"screenmode": "1280x720x16", "formats": "16:R5G6B5"})


def test_screenmode_include_takes_the_cards_formats(tmp_path):
    """screenmode.yaml: the formats of the graphics-card it knows, or the option."""
    import os

    import yaml

    from buildhdf import machine
    from buildhdf.search import BUILTIN_INCLUDES

    with open(os.path.join(BUILTIN_INCLUDES, "screenmode.yaml")) as f:
        data = yaml.safe_load(f)
    defaults, _ = machine.declared_options(data["options"])
    step = next(s for s in data["step"] if s.get("actions"))
    step = {k: v for k, v in step.items() if k != "when"}

    def formats(**options):
        m = machine.facts({"chiprev": "AGA"}, {**defaults, "graphics-card": "none", "screenmode": "x", **options})
        return [a["formats"] for a in machine.apply(step, m)["actions"]]

    assert formats(**{"graphics-card": "zz9000"}) == ["15=R5G5B5,16=R5G6B5,32=B8G8R8A8"]
    assert formats(**{"graphics-card": "uae"}) == ["15=R5G5B5PC,16=R5G6B5PC,32=B8G8R8A8"]
    assert formats(**{"graphics-card": "picasso4"}) == [""]
    assert formats(**{"graphics-card": "zz9000", "screenmode-formats": "16=R5G6B5PC"}) == ["16=R5G6B5PC"]
