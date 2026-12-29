"""Workbench icon (.info) support.

Default drawer icons for ``(makedir (infos))`` and ``(copyfiles (infos))`` are
copied from the system (ENVARC:Sys/def_drawer.info, else a drawer icon of SYS:,
else one on another mounted volume), see default_drawer_icon. Also icon
parsing/writing for tooltypes.

File layout (icon.library / workbench.h): DiskObject (78 bytes), DrawerData
(56 bytes) for drawers, the Image structure (20 bytes) and its planar data,
then (OS 2.x+ icons) DrawerData2 (6 bytes). Everything is big-endian.
"""

from __future__ import annotations

import struct

WB_DISK, WB_DRAWER, WB_TOOL, WB_PROJECT, WB_GARBAGE = 1, 2, 3, 4, 5
NO_ICON_POSITION = 0x80000000

# 32x16 drawer picture, two bitplanes; '.' colour 0, '1' colour 1 (black),
# '2' colour 2 (white), '3' colour 3 (blue)
_DRAWER_ART = [
    "................................",
    "..1111111111111111111111111111..",
    "..1222222222222222222222222221..",
    "..1233333333333333333333333321..",
    "..1232222222222222222222222321..",
    "..1232222221111111111222222321..",
    "..1232222221222222221222222321..",
    "..1232222221111111111222222321..",
    "..1232222222222222222222222321..",
    "..1233333333333333333333333321..",
    "..1232222222222222222222222321..",
    "..1232222221111111111222222321..",
    "..1232222221222222221222222321..",
    "..1232222221111111111222222321..",
    "..1222222222222222222222222221..",
    "..1111111111111111111111111111..",
]


def _planes(art: list[str], depth: int = 2) -> bytes:
    width = len(art[0])
    words = (width + 15) // 16
    out = bytearray()
    for plane in range(depth):
        for row in art:
            bits = 0
            for x, ch in enumerate(row):
                colour = 0 if ch == "." else int(ch)
                if colour & (1 << plane):
                    bits |= 1 << (words * 16 - 1 - x)
            out += bits.to_bytes(words * 2, "big")
    return bytes(out)


def build_drawer_icon(art: list[str] = _DRAWER_ART) -> bytes:
    width, height, depth = len(art[0]), len(art), 2
    gadget = struct.pack(
        ">IhhhhHHHIIIiIHI",
        0,  # NextGadget
        0, 0, width, height + 1,  # LeftEdge, TopEdge, Width, Height
        0x0004,  # Flags: GFLG_GADGIMAGE, complement highlight
        0x0003,  # Activation: RELVERIFY | GADGIMMEDIATE
        0x0001,  # GadgetType: BOOLGADGET
        1,  # GadgetRender (non-zero: an image follows)
        0,  # SelectRender
        0,  # GadgetText
        0,  # MutualExclude
        0,  # SpecialInfo
        0,  # GadgetID
        1,  # UserData: WB_DISKREVISION 1 (OS 2.x icon)
    )
    disk_object = (
        struct.pack(">HH", 0xE310, 1)
        + gadget
        + struct.pack(">BBIIIIIIi", WB_DRAWER, 0, 0, 0, NO_ICON_POSITION, NO_ICON_POSITION, 1, 0, 0)
    )
    assert len(disk_object) == 78, len(disk_object)
    new_window = struct.pack(
        ">hhhhBBIIIIIIIhhHHH",
        50, 50, 400, 120,  # Left, Top, Width, Height
        255, 255,  # DetailPen, BlockPen
        0, 0,  # IDCMPFlags, Flags
        0, 0, 0, 0, 0,  # FirstGadget, CheckMark, Title, Screen, BitMap
        90, 40, 0xFFFF, 0xFFFF,  # Min/Max size
        1,  # Type: WBENCHSCREEN
    )
    drawer_data = new_window + struct.pack(">ii", 0, 0)
    assert len(drawer_data) == 56, len(drawer_data)
    image = struct.pack(">hhhhhIBBI", 0, 0, width, height, depth, 1, (1 << depth) - 1, 0, 0)
    drawer_data2 = struct.pack(">IH", 0, 0)  # dd_Flags, dd_ViewModes: defaults
    return disk_object + drawer_data + image + _planes(art, depth) + drawer_data2


_CURRENT_X = 4 + 44 + 2 + 4 + 4  # do_CurrentX in DiskObject
_DRAWER_DATA_PTR = _CURRENT_X + 8
_DD_OFFSET = 78  # DrawerData follows the DiskObject


def set_positions(data: bytes, x=None, y=None, dx=None, dy=None, dw=None, dh=None) -> bytes:
    """Change an icon's position and its drawer window box (IconPos).
    x or y of -1 means NO_ICON_POSITION ("unsnapshot")."""
    buf = bytearray(data)
    if len(buf) < 78 or struct.unpack_from(">H", buf, 0)[0] != 0xE310:
        raise ValueError("not an icon")
    for value, off in ((x, _CURRENT_X), (y, _CURRENT_X + 4)):
        if value is not None:
            struct.pack_into(">I", buf, off, NO_ICON_POSITION if value == -1 else value & 0xFFFFFFFF)
    if any(v is not None for v in (dx, dy, dw, dh)):
        has_dd = struct.unpack_from(">I", buf, _DRAWER_DATA_PTR)[0] != 0
        if not has_dd or len(buf) < _DD_OFFSET + 56:
            raise ValueError("icon has no drawer window")
        for value, off in ((dx, 0), (dy, 2), (dw, 4), (dh, 6)):
            if value is not None:
                struct.pack_into(">h", buf, _DD_OFFSET + off, value)
    return bytes(buf)


def get_positions(data: bytes) -> dict:
    x, y = struct.unpack_from(">II", data, _CURRENT_X)
    out = {"x": x, "y": y}
    if struct.unpack_from(">I", data, _DRAWER_DATA_PTR)[0] and len(data) >= _DD_OFFSET + 8:
        out.update(zip(("dx", "dy", "dw", "dh"), struct.unpack_from(">hhhh", data, _DD_OFFSET)))
    return out


def parse_icon_header(data: bytes) -> dict:
    """Minimal reader for tests and checks: magic, type and image size."""
    magic, version = struct.unpack_from(">HH", data, 0)
    width, height = struct.unpack_from(">hh", data, 4 + 8)
    icon_type = data[48]
    return {"magic": magic, "version": version, "width": width, "height": height, "type": icon_type}


# Where a new drawer's icon comes from, first found wins: the system's default
# drawer icon (what Workbench uses; GlowIcons installs one), then a drawer icon
# of the system disk itself, then (default_drawer_icon) the SYS: ones on any
# other mounted volume. Only icons already on the disks are used; the built-in
# picture is the last resort (no Workbench disk mounted).
DRAWER_ICON_SOURCES = (
    "ENVARC:Sys/def_drawer.info",
    "SYS:Prefs/Env-Archive/Sys/def_drawer.info",
    "ENV:Sys/def_drawer.info",
    "SYS:Utilities.info",
    "SYS:Tools.info",
    "SYS:System.info",
    "SYS:Prefs.info",
)


def _as_new_drawer_icon(data: bytes) -> bytes | None:
    """A copy of a drawer icon for a new drawer: unsnapshotted, with a default
    window, or None if it isn't a drawer icon."""
    try:
        if parse_icon_header(data)["magic"] != 0xE310 or data[48] != WB_DRAWER:
            return None
        return set_positions(data, x=-1, y=-1, dx=50, dy=50, dw=400, dh=150)
    except (ValueError, IndexError, struct.error):
        return None


def as_disk_icon(data: bytes) -> bytes:
    """``data`` as a volume's icon (Disk.info): of type WB_DISK, with the drawer
    window a disk opens. A disk icon comes back as it is. Another (a drawer, a
    tool, a project) gets the type and, if it has none, a drawer window (and on an
    OS 2.x icon its DrawerData2); its default tool, a program or a project's
    tool, and a tool's window are dropped. Raises ValueError if it isn't an icon."""
    icon = Icon.parse(data)
    if icon.type == WB_DISK and icon.drawer_data is not None:
        return data
    icon.head[_OFF_TYPE] = WB_DISK
    if icon.drawer_data is None:
        icon.drawer_data = build_drawer_icon()[_DD_OFFSET:_DD_OFFSET + 56]
        struct.pack_into(">I", icon.head, _DRAWER_DATA_PTR, 1)
        if struct.unpack_from(">I", icon.head, _OFF_USERDATA)[0] & 0xFF:
            icon.drawer_data2 = struct.pack(">IH", 0, 0)  # dd_Flags, dd_ViewModes: defaults
    icon.default_tool = None
    icon.tool_window = None
    return icon.serialize()


def default_drawer_icon(it) -> tuple[bytes, str]:
    """The icon for a new drawer and where it came from (``settings: drawer-icon``
    names one; otherwise DRAWER_ICON_SOURCES, then the same icons on the other
    mounted volumes, then the built-in one)."""
    from .amigafs import AmigaFSError

    chosen = it.settings.get("drawer-icon")
    for src in ([str(chosen)] if chosen else []) + list(DRAWER_ICON_SOURCES):
        try:
            data = _as_new_drawer_icon(it.vfs.read(src, it.cwd))
        except AmigaFSError:
            data = None
        if data is not None:
            return data, src
        if chosen and src == str(chosen):
            it.emit("warning", f"drawer-icon {src}: not found or not a drawer icon; using the system's")
    # With no icon on the system, the real Installer gets icon.library's built-in
    # default drawer, the picture of the Workbench disk's own drawer icons (3.1's
    # ROM holds Utilities.info's image). During an OS install SYS: is the boot
    # floppy or CD, so the Workbench disk is another mounted volume: look there.
    names = [src[len("SYS:"):].split("/") for src in DRAWER_ICON_SOURCES if src.startswith("SYS:")]
    for backend in it.vfs.backends():
        for parts in names:
            try:
                data = _as_new_drawer_icon(bytes(backend.read(parts))) if backend.stat(parts) else None
            except AmigaFSError:
                data = None
            if data is not None:
                return data, f"{backend.label}:{'/'.join(parts)}"
    return build_drawer_icon(), "built-in"


def ensure_drawer_icon(it, path: str) -> bool:
    """Write a default drawer icon for ``path`` unless it already has one. A volume
    (or assign) itself has none: its icon is Disk.info."""
    path = path.rstrip("/")
    if path.endswith(":"):
        return False
    info = path + ".info"
    if it.vfs.stat(info, it.cwd) is not None:
        return False
    data, src = default_drawer_icon(it)
    it.fs_write(info, data)
    it.emit("action", f"created icon {info} (from {src})")
    return True


# ------------------------------------------------------------ full parser

from dataclasses import dataclass, field  # noqa: E402

_OFF_GADGET_RENDER = 4 + 18
_OFF_SELECT_RENDER = 4 + 22
_OFF_USERDATA = 4 + 40
_OFF_TYPE = 48
_OFF_DEFAULT_TOOL = 50
_OFF_TOOLTYPES = 54
_OFF_TOOLWINDOW = 70
_OFF_STACK = 74


def _read_string(data: bytes, pos: int) -> tuple[str, int]:
    n = struct.unpack_from(">I", data, pos)[0]
    raw = data[pos + 4 : pos + 4 + n]
    return raw.split(b"\0", 1)[0].decode("latin-1"), pos + 4 + n


def _string(s: str) -> bytes:
    raw = s.encode("latin-1") + b"\0"
    return struct.pack(">I", len(raw)) + raw


def _image_size(data: bytes, pos: int) -> int:
    w, h, depth = struct.unpack_from(">hhh", data, pos + 4)
    has_data = struct.unpack_from(">I", data, pos + 10)[0] != 0
    return 20 + (((w + 15) // 16) * 2 * h * depth if has_data else 0)


@dataclass
class Icon:
    head: bytearray
    drawer_data: bytes | None = None
    images: list = field(default_factory=list)
    default_tool: str | None = None
    tooltypes: list | None = None
    tool_window: str | None = None
    drawer_data2: bytes | None = None
    trailer: bytes = b""  # NewIcons / OS 3.5 IFF "FORM ICON" data, kept as is

    @classmethod
    def parse(cls, data: bytes) -> "Icon":
        if len(data) < 78 or struct.unpack_from(">H", data, 0)[0] != 0xE310:
            raise ValueError("not an icon")
        head = bytearray(data[:78])
        icon = cls(head)
        pos = 78
        ptr = lambda off: struct.unpack_from(">I", head, off)[0]  # noqa: E731
        if ptr(_DRAWER_DATA_PTR):
            icon.drawer_data = data[pos : pos + 56]
            pos += 56
        for off in (_OFF_GADGET_RENDER, _OFF_SELECT_RENDER):
            if ptr(off):
                size = _image_size(data, pos)
                icon.images.append(data[pos : pos + size])
                pos += size
        if ptr(_OFF_DEFAULT_TOOL):
            icon.default_tool, pos = _read_string(data, pos)
        if ptr(_OFF_TOOLTYPES):
            count = struct.unpack_from(">I", data, pos)[0] // 4 - 1
            pos += 4
            icon.tooltypes = []
            for _ in range(max(0, count)):
                s, pos = _read_string(data, pos)
                icon.tooltypes.append(s)
        if ptr(_OFF_TOOLWINDOW):
            icon.tool_window, pos = _read_string(data, pos)
        if icon.drawer_data is not None and (ptr(_OFF_USERDATA) & 0xFF) > 0 and pos + 6 <= len(data):
            icon.drawer_data2 = data[pos : pos + 6]
            pos += 6
        icon.trailer = data[pos:]
        return icon

    def serialize(self) -> bytes:
        head = bytearray(self.head)
        # the pointer fields only mean "present": keep existing non-zero values
        for off, present in ((_OFF_DEFAULT_TOOL, self.default_tool is not None),
                             (_OFF_TOOLTYPES, self.tooltypes is not None),
                             (_OFF_TOOLWINDOW, self.tool_window is not None)):
            old = struct.unpack_from(">I", head, off)[0]
            struct.pack_into(">I", head, off, (old or 1) if present else 0)
        out = bytearray(head)
        if self.drawer_data is not None:
            out += self.drawer_data
        for img in self.images:
            out += img
        if self.default_tool is not None:
            out += _string(self.default_tool)
        if self.tooltypes is not None:
            out += struct.pack(">I", (len(self.tooltypes) + 1) * 4)
            for t in self.tooltypes:
                out += _string(t)
        if self.tool_window is not None:
            out += _string(self.tool_window)
        if self.drawer_data2 is not None:
            out += self.drawer_data2
        out += self.trailer
        return bytes(out)

    @property
    def stack(self) -> int:
        return struct.unpack_from(">i", self.head, _OFF_STACK)[0]

    @stack.setter
    def stack(self, value: int):
        struct.pack_into(">i", self.head, _OFF_STACK, value)

    @property
    def position(self) -> tuple[int, int]:
        return struct.unpack_from(">ii", self.head, _CURRENT_X)

    @position.setter
    def position(self, xy):
        struct.pack_into(">II", self.head, _CURRENT_X, xy[0] & 0xFFFFFFFF, xy[1] & 0xFFFFFFFF)

    @property
    def type(self) -> int:
        """WB_DISK, WB_DRAWER, WB_TOOL, WB_PROJECT or WB_GARBAGE."""
        return self.head[_OFF_TYPE]

    def get_tooltype(self, name: str) -> str | None:
        for t in self.tooltypes or []:
            key, eq, value = t.partition("=")
            if key.strip().upper() == name.upper():
                return value if eq else ""
        return None

    def set_tooltype(self, name: str, value: str | None):
        """None removes the tool type; "" makes a bare NAME."""
        tts = list(self.tooltypes or [])
        idx = next((i for i, t in enumerate(tts) if t.partition("=")[0].strip().upper() == name.upper()), None)
        if value is None:
            if idx is not None:
                del tts[idx]
        else:
            entry = name if value == "" else f"{name}={value}"
            if idx is None:
                # a NewIcons icon keeps its image in tool types after its marker line
                # (and a blank one before it): a new tool type goes above them
                at = next((i for i, t in enumerate(tts) if t.startswith("*** DON'T EDIT")), len(tts))
                if 0 < at < len(tts) and not tts[at - 1].strip():
                    at -= 1
                tts.insert(at, entry)
            else:
                tts[idx] = entry
        self.tooltypes = tts
