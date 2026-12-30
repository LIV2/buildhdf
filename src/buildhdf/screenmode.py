"""The Workbench's screen mode: ENVARC:Sys/screenmode.prefs, with the display ID
of a native mode (by the name ScreenMode shows) or of a Picasso96 mode, worked
out from the image's DEVS:Picasso96Settings.

A Picasso96 mode's ID: its resolution's, which the settings file keeps (in the
RSHD chunk, Picasso96Mode's "ID": 0x50061000), ORed with a word for the card's
pixel format from rtg.library's table (FORMAT_BITS). rtg.library makes a mode
for every format the card has for a depth. Checked against what ScreenMode saved:
in WinUAE with uaegfx, its 320x200 (0x50001000) in 8 bit 0x50001000, 16 bit
R5G6B5PC 0x50001100 and 32 bit B8G8R8A8 0x50001303 (saved with depth 24); on an
A4000 with a ZZ9000, its 1024x768 (0x50061000) in 16 bit R5G6B5 0x50061102.
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field

# graphics/modeid.h: the monitor's ID ORed with the mode's key, under the names the
# OS's ScreenMode prefs list them by. Other modes (DblPAL, Euro72 ...) by their hex ID.
_MONITORS = {"PAL": 0x00021000, "NTSC": 0x00011000}
_KEYS = {  # name: (key, the most bitplanes without AGA)
    "Low Res": (0x0000, 6), "Low Res Laced": (0x0004, 6),
    "High Res": (0x8000, 4), "High Res Laced": (0x8004, 4),
    "Super-High Res": (0x8020, 2), "Super-High Res Laced": (0x8024, 2),
}
NATIVE: dict[str, tuple[int, int]] = {f"{mon}:{name}": (mid | key, most)
                                      for mon, mid in _MONITORS.items() for name, (key, most) in _KEYS.items()}
NATIVE.update({
    "Multiscan:Low Res": (0x00039004, 4), "Multiscan:Low Res Laced": (0x00039005, 4),
    "Multiscan:Productivity": (0x00039024, 2), "Multiscan:Productivity Laced": (0x00039025, 2),
})

# What rtg.library (Picasso96 3.7.0) ORs into a resolution's ID for each pixel
# format: its word table indexed by RGBFTYPE (at 0x26762 in its code hunk). Note the
# B5G6R5PC and B5G5R5PC words: 0x202 and 0x203, not the next ones after R5G5B5.
FORMAT_BITS = {
    "CLUT": 0x000,
    "R5G6B5PC": 0x100, "R5G5B5PC": 0x101, "R5G6B5": 0x102, "R5G5B5": 0x103,
    "B5G6R5PC": 0x202, "B5G5R5PC": 0x203,
    "R8G8B8": 0x200, "B8G8R8": 0x201,
    "A8R8G8B8": 0x300, "A8B8G8R8": 0x301, "R8G8B8A8": 0x302, "B8G8R8A8": 0x303,
}
# The formats of each depth, in RGBFTYPE order
FORMATS = {
    8: ["CLUT"],
    15: ["R5G5B5PC", "R5G5B5", "B5G5R5PC"],
    16: ["R5G6B5PC", "R5G6B5", "B5G6R5PC"],
    24: ["R8G8B8", "B8G8R8"],
    32: ["A8R8G8B8", "A8B8G8R8", "R8G8B8A8", "B8G8R8A8"],
}
_SAVED_DEPTH = {8: 8, 15: 15, 16: 16, 24: 24, 32: 24}  # what ScreenMode writes for each


class ScreenModeError(Exception):
    pass


@dataclass
class P96Resolution:
    name: str  # ZZ9000:1280x720
    width: int
    height: int
    id: int  # the resolution's ID: its upper half counts
    depths: dict = field(default_factory=dict)  # bits: switched on


def _norm(name: str) -> str:
    return re.sub(r"[\s_-]", "", name).lower()


def p96_resolutions(data: bytes) -> list[P96Resolution]:
    """The resolutions of a Picasso96Settings file (FORM P96S), with their depths."""
    if len(data) < 12 or data[:4] != b"FORM" or data[8:12] != b"P96S":
        raise ScreenModeError("not a Picasso96 settings file (FORM P96S)")
    out: list[P96Resolution] = []
    pos, end = 12, min(len(data), 8 + struct.unpack(">I", data[4:8])[0])
    while pos + 8 <= end:
        cid, size = data[pos:pos + 4], struct.unpack(">I", data[pos + 4:pos + 8])[0]
        body = data[pos + 8:pos + 8 + size]
        if cid == b"RSHD" and len(body) >= 14:
            rid, w, h = struct.unpack(">IHH", body[:8])
            name = body[14:].split(b"\0", 1)[0].decode("latin-1")
            out.append(P96Resolution(name, w, h, rid))
        elif cid == b"MIHD" and len(body) >= 9 and out:
            out[-1].depths[body[8]] = bool(struct.unpack(">I", body[:4])[0] & 1)
        pos += 8 + size + (size & 1)
    return out


def _rtg_id(res: P96Resolution, bits: int, formats: dict) -> int:
    if bits not in FORMATS:
        raise ScreenModeError(f"{bits} bit: Picasso96 has 8, 15, 16, 24 and 32 bit modes")
    fmt = "CLUT" if bits == 8 else formats.get(bits)
    if not fmt:
        known = ", ".join(f"{d}={f}" for d, f in sorted(formats.items())) or "none"
        raise ScreenModeError(f"which pixel format the card uses for {bits} bit isn't known "
                              f"(screenmode-formats: {known}); give it, e.g. {bits}=" + FORMATS[bits][-1])
    if fmt.upper() not in FORMATS[bits]:
        raise ScreenModeError(f"{fmt} is not a {bits}-bit Picasso96 format ({', '.join(FORMATS[bits])})")
    return (res.id & 0xFFFF0000) | 0x1000 | FORMAT_BITS[fmt.upper()]


def parse_formats(text: str) -> dict:
    """'15=R5G5B5,16=R5G6B5,32=B8G8R8A8' as {15: 'R5G5B5', ...}."""
    out = {}
    for item in filter(None, (s.strip() for s in str(text or "").split(","))):
        bits, _, fmt = item.partition("=")
        if not bits.strip().isdigit() or not fmt.strip():
            raise ScreenModeError(f"screenmode-formats: {item!r}: expected BITS=FORMAT, e.g. 16=R5G6B5PC")
        out[int(bits)] = fmt.strip()
    return out


_RTG = re.compile(r"^(?:(?P<board>[^:]+):)?(?P<w>\d+)\s*x\s*(?P<h>\d+)\s*x\s*(?P<d>\d+)$", re.I)


def resolve(spec: str, depth="auto", chiprev: str = "", settings: bytes | None = None,
            formats: dict | None = None) -> tuple[int, int]:
    """The display ID and depth screenmode.prefs gets for a mode: a native one by
    name ("PAL:High Res Laced"), a Picasso96 one as [BOARD:]WIDTHxHEIGHTxBITS
    ("1280x720x16", "ZZ9000:1280x720x16") from settings, or a hex ID ("0x000a8004")."""
    spec = str(spec).strip()
    want = None if str(depth).lower() in ("auto", "") else int(depth)
    aga = str(chiprev).upper() == "AGA"
    if re.fullmatch(r"0x[0-9a-fA-F]{1,8}", spec):
        return int(spec, 16), want or 4
    for name, (mid, most) in NATIVE.items():
        if _norm(name) == _norm(spec):
            most = 8 if aga else most
            d = want or min(4, most)
            if not 1 <= d <= most:
                raise ScreenModeError(f"{name}: {d} bitplanes; it has 1 to {most}"
                                      + ("" if aga else " without the AGA chips"))
            return mid, d
    m = _RTG.match(spec)
    if not m:
        raise ScreenModeError(f"screenmode {spec!r}: not a mode: a native one ("
                              + ", ".join(NATIVE) + "), a graphics card's WIDTHxHEIGHTxBITS "
                              "(1280x720x16), or a hex display ID (0x000a8004)")
    if want is not None:
        raise ScreenModeError(f"screenmode {spec!r}: a graphics card mode has its depth in it; "
                              "leave screenmode-depth at auto")
    if settings is None:
        raise ScreenModeError(f"screenmode {spec!r}: no DEVS:Picasso96Settings (the graphics card's "
                              "driver installs it: include screenmode after it), or give the hex ID")
    w, h, bits, board = int(m["w"]), int(m["h"]), int(m["d"]), m["board"]
    found = [r for r in p96_resolutions(settings) if (r.width, r.height) == (w, h)
             and (board is None or _norm(r.name.split(":", 1)[0]) == _norm(board))]
    if not found:
        raise ScreenModeError(f"screenmode {spec!r}: DEVS:Picasso96Settings has no {w}x{h}"
                              + (f" for {board}" if board else "") + "; it has: "
                              + ", ".join(sorted({r.name for r in p96_resolutions(settings)})))
    boards = {r.name.split(":", 1)[0] for r in found}
    if len(boards) > 1:
        raise ScreenModeError(f"screenmode {spec!r}: {w}x{h} is there for {', '.join(sorted(boards))}: "
                              "name the board, e.g. " + sorted(boards)[0] + f":{w}x{h}x{bits}")
    res = found[0]
    if bits not in res.depths:
        raise ScreenModeError(f"screenmode {spec!r}: {res.name} has "
                              + ", ".join(f"{d} bit" for d in sorted(res.depths)) + f", not {bits} bit")
    if not res.depths[bits]:
        raise ScreenModeError(f"screenmode {spec!r}: {res.name} in {bits} bit is switched off in "
                              "Picasso96Mode")
    return _rtg_id(res, bits, formats or {}), _SAVED_DEPTH[bits]


def prefs_bytes(display_id: int, depth: int, autoscroll: bool = True) -> bytes:
    """ENVARC:Sys/screenmode.prefs: the mode's own width and height (-1), the
    depth, and autoscroll."""
    scrm = bytes(16) + struct.pack(">IHHHH", display_id, 0xFFFF, 0xFFFF, depth, 1 if autoscroll else 0)
    body = b"PREF" + b"PRHD" + struct.pack(">I", 6) + bytes(6) + b"SCRM" + struct.pack(">I", len(scrm)) + scrm
    return b"FORM" + struct.pack(">I", len(body)) + body


def mode_lines(settings: bytes | None, formats: dict | None = None) -> list[str]:
    """The modes screenmode: takes, for buildhdf screenmodes: the native ones, then
    each Picasso96 resolution's depths with their IDs (where the format is known)."""
    lines = [f"{name:32} 0x{mid:08x}" for name, (mid, _) in NATIVE.items()]
    for r in p96_resolutions(settings) if settings else []:
        for bits, on in sorted(r.depths.items()):
            board = r.name.split(":", 1)[0]
            try:
                mid = f"0x{_rtg_id(r, bits, formats or {}):08x}"
            except ScreenModeError:
                mid = f"0x{r.id >> 16:04x}1???"  # the format isn't known
            name = f"{board}:{r.width}x{r.height}x{bits}"
            lines.append(f"{name:32} {mid}" + ("" if on else "  (switched off)"))
    return lines
