"""Post-install step: which keymaps are installed and which one is active.

Job file::

    keymaps:
      install: [gb, d]          # files kept/installed in DEVS:Keymaps (default: none)
      active: gb                # the boot keymap (default usa, built into Kickstart)
      sources: ["Storage3.1:Keymaps", "Workbench3.1:Devs/Keymaps"]
      mount: ["AmigaOS3.2CD:ADF/Storage3.2.adf"]   # optional: images to mount for this step
      target: "DH0:"            # default: @default-dest after the script ran

``DEVS:Keymaps`` on the target is pruned to the ``install`` list (plus the
active keymap), and missing keymaps are copied from ``sources``. A
non-US active keymap is written to ``Prefs/Env-Archive/Sys/input.prefs``,
which IPrefs applies at boot. Its timing values are taken from the target's
``Devs/system-configuration`` (Commodore's defaults), so only the keymap differs
from a fresh system.
"""

from __future__ import annotations

import struct

from .amigafs import AmigaFSError
from .builtins_core import tackon
from .values import to_str

US = "usa"

# Kickstart 3.1 defaults, as in Devs/system-configuration on the 3.1 floppies
DEFAULT_TIMINGS = {"pointer_ticks": 1, "double_click": (1, 20000), "key_rpt_delay": (0, 600000),
                   "key_rpt_speed": (0, 50000), "mouse_accel": 1}


def timings_from_system_configuration(data: bytes) -> dict:
    """struct Preferences: KeyRptSpeed@4, KeyRptDelay@12, DoubleClick@20, PointerTicks@108."""
    if len(data) < 110:
        return dict(DEFAULT_TIMINGS)
    t = dict(DEFAULT_TIMINGS)
    t["key_rpt_speed"] = struct.unpack_from(">II", data, 4)
    t["key_rpt_delay"] = struct.unpack_from(">II", data, 12)
    t["double_click"] = struct.unpack_from(">II", data, 20)
    t["pointer_ticks"] = struct.unpack_from(">H", data, 108)[0] or 1
    return t


def build_input_prefs(keymap: str, timings: dict | None = None) -> bytes:
    """IFF FORM PREF with PRHD and a V39 INPT chunk (struct InputPrefs, 44 bytes)."""
    t = timings or DEFAULT_TIMINGS
    name = keymap.encode("latin-1")[:15].ljust(16, b"\0")
    inpt = name + struct.pack(
        ">HIIIIIIh",
        t["pointer_ticks"],
        *t["double_click"],
        *t["key_rpt_delay"],
        *t["key_rpt_speed"],
        t["mouse_accel"],
    )
    assert len(inpt) == 44
    prhd = struct.pack(">BBI", 0, 0, 0)
    body = b"PREF" + b"PRHD" + struct.pack(">I", len(prhd)) + prhd + b"INPT" + struct.pack(">I", len(inpt)) + inpt
    return b"FORM" + struct.pack(">I", len(body)) + body


def parse_input_prefs(data: bytes) -> dict:
    assert data[:4] == b"FORM" and data[8:12] == b"PREF"
    pos = 12
    while pos < len(data):
        cid, size = data[pos : pos + 4], struct.unpack_from(">I", data, pos + 4)[0]
        if cid == b"INPT":
            c = data[pos + 8 : pos + 8 + size]
            ticks, dcs, dcm, kds, kdm, kss, ksm, accel = struct.unpack_from(">HIIIIIIh", c, 16)
            return {"keymap": c[:16].split(b"\0")[0].decode("latin-1"), "pointer_ticks": ticks,
                    "double_click": (dcs, dcm), "key_rpt_delay": (kds, kdm), "key_rpt_speed": (kss, ksm),
                    "mouse_accel": accel}
        pos += 8 + size + (size & 1)
    raise ValueError("no INPT chunk")


def apply_keymaps(it, cfg: dict) -> None:
    vfs = it.vfs
    target = str(cfg.get("target") or to_str(it.vars.get("@default-dest")))
    if not target:
        raise ValueError("keymaps: no target (set target or let the script set @default-dest)")
    kdir = tackon(target, "Devs/Keymaps")
    active = str(cfg.get("active", US)).lower()
    wanted = {str(n).lower() for n in cfg.get("install", [])}
    if active != US:
        wanted.add(active)
    wanted.discard(US)  # US is in ROM; there is no file to install
    sources = [str(s) for s in cfg.get("sources", [])]

    if it.pretend:
        it.emit("pretend", f"keymaps: keep {sorted(wanted) or 'none'} in {kdir}, active {active}")
        return

    # images the sources live on, if the script has already ejected them
    # (AmigaOS 3.2: "AmigaOS3.2CD:ADF/Storage3.2.adf")
    from .amigafs.adfs import AdfsBackend

    mounted = []
    for image in cfg.get("mount", []):
        b = AdfsBackend(vfs.host_image(str(image), it.cwd), read_only=True)
        if vfs.find_backend(b.label) is None:
            vfs.mount(b)
            mounted.append(b)
        else:
            b.close()
    try:
        _apply(it, vfs, target, kdir, active, wanted, sources)
    finally:
        for b in mounted:
            vfs.unmount(b)


def _apply(it, vfs, target, kdir, active, wanted, sources):
    if vfs.exists(kdir, it.cwd) != 2:
        vfs.mkdir(kdir, it.cwd, parents=True)
    for e in vfs.listdir(kdir, it.cwd):
        base = e.name[:-5] if e.name.lower().endswith(".info") else e.name
        if base.lower() not in wanted:
            it.fs_delete(tackon(kdir, e.name), recursive=e.is_dir, force=True)
    for name in sorted(wanted):
        if vfs.exists(tackon(kdir, name), it.cwd) == 1:
            continue
        for src in sources:
            s = tackon(src, name)
            if vfs.exists(s, it.cwd) == 1:
                for suffix in ("", ".info"):
                    if vfs.exists(s + suffix, it.cwd) == 1:
                        vfs.copy_entry(vfs.resolve(s + suffix, it.cwd), vfs.resolve_create(tackon(kdir, name + suffix), it.cwd))
                it.emit("action", f"keymaps: installed {name} from {src}")
                break
        else:
            raise AmigaFSError(205, f"keymap {name} not found in {sources or 'any source'}")
    it.emit("action", f"keymaps: {kdir} has {sorted(wanted) or 'none (US from ROM)'}")

    prefs = tackon(target, "Prefs/Env-Archive/Sys/input.prefs")
    if active == US:
        if vfs.exists(prefs, it.cwd) == 1:
            it.emit("action", f"keymaps: active keymap US; existing {prefs} left unchanged")
        return
    try:
        timings = timings_from_system_configuration(vfs.read(tackon(target, "Devs/system-configuration"), it.cwd))
    except AmigaFSError:
        timings = dict(DEFAULT_TIMINGS)
    vfs.mkdir(tackon(target, "Prefs/Env-Archive/Sys"), it.cwd, parents=True)
    vfs.write(prefs, build_input_prefs(active, timings), it.cwd)
    it.emit("action", f"keymaps: active keymap {active} written to {prefs}")
