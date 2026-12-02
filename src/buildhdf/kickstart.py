"""The versions in a Kickstart ROM: its own, and its modules' (exec.library,
strap, …), for ``(getversion "exec.library" (resident))`` and ``Version RES``.

Install scripts tell ROMs apart by these, not by the Kickstart version: the 3.2.2
update installs ROM modules when exec.library is below 47.10 or strap below 47,
and the 3.2 ROM (Kickstart 47.96) has exec 47.7 and strap 45.1.

* ``system: rom: kick.rom`` reads them from a ROM image (and the Kickstart
  version, when ``kickstart:`` isn't given);
* ``system: kickstart:`` alone gives them for the Kickstarts in :data:`KNOWN`;
* otherwise every module reports the Kickstart version, as before.

``system: resident:`` entries win over both.
"""

from __future__ import annotations

import os
import re
import struct

# read from Hyperion's ROM images (kicka1200.rom and kicka4000.rom on the 3.2 CD;
# ROMs/A4000.47.111.rom in Update3.2.2.lha): the modules scripts ask about
KNOWN = {
    "47.96": {"exec.library": "47.7", "strap": "45.1", "dos.library": "47.23", "intuition.library": "47.51"},
    "47.111": {"exec.library": "47.10", "strap": "47.2", "dos.library": "47.30", "intuition.library": "47.52"},
}


class RomError(ValueError):
    pass


def _cstr(rom: bytes, base: int, ptr: int) -> str:
    off = ptr - base
    if not 0 <= off < len(rom):
        return ""
    end = rom.find(b"\0", off)
    return rom[off:end if end >= 0 else len(rom)].decode("latin-1").strip()


def read_rom(data: bytes, name: str = "ROM") -> tuple[str, dict[str, str]]:
    """(Kickstart version, {module name: version}) of a 256 or 512 KiB ROM image,
    from its header and its modules' RomTags."""
    if data[:11] == b"AMIROMTYPE1":
        raise RomError(f"{name}: an encrypted Cloanto ROM; use a decrypted image")
    if len(data) not in (256 * 1024, 512 * 1024):
        raise RomError(f"{name}: not a 256 or 512 KiB Kickstart ROM image ({len(data)} bytes)")
    base = 0x1000000 - len(data)  # $F80000 or $FC0000
    version, revision = struct.unpack_from(">HH", data, 12)
    modules = {}
    for off in range(0, len(data) - 26, 2):
        if data[off:off + 2] != b"\x4a\xfc" or struct.unpack_from(">I", data, off + 2)[0] != base + off:
            continue  # RT_MATCHWORD, and RT_MATCHTAG pointing at itself
        mod = _cstr(data, base, struct.unpack_from(">I", data, off + 14)[0])
        ident = _cstr(data, base, struct.unpack_from(">I", data, off + 18)[0])
        m = re.search(r"(\d+)\.(\d+)", ident)
        if mod:
            modules.setdefault(mod, f"{int(m[1])}.{int(m[2])}" if m else f"{data[off + 11]}.0")
    if not modules:
        raise RomError(f"{name}: no Kickstart modules found")
    return f"{version}.{revision}", modules


def resolve(system: dict, base_dir: str = ".") -> dict:
    """``system`` with ``kickstart`` and ``resident`` filled in from ``rom`` or
    :data:`KNOWN` (see the module notes)."""
    system = dict(system)
    rom = system.get("rom")
    found: dict[str, str] = {}
    if rom:
        path = os.path.join(base_dir, os.path.expanduser(str(rom)))
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError as e:
            raise RomError(f"system: rom: {rom}: {e.strerror}") from None
        kickstart, found = read_rom(data, str(rom))
        system.setdefault("kickstart", kickstart)
    elif str(system.get("kickstart", "")) in KNOWN:
        found = dict(KNOWN[str(system["kickstart"])])
    if found:
        system["resident"] = {**found, **(system.get("resident") or {})}
    return system
