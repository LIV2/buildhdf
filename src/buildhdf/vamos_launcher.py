"""Start vamos with fixes for bugs found in amitools 0.10.0, and two things
buildhdf needs that vamos does not do.

Run as ``python -m buildhdf.vamos_launcher [vamos args...]``. The installed
amitools package is not modified: everything is applied in this process only,
each one only if the function it replaces is still there.

The bug fixes are applied only for versions known to have the bugs (<= 0.10.0):

1. ``dos.library SameLock()`` returned DOSTRUE/DOSFALSE instead of
   LOCK_SAME (0) / LOCK_SAME_VOLUME (1) / LOCK_DIFFERENT (-1). ``C:Copy ALL``
   then saw every subdirectory as itself: *Infinite loop in "sub"*.
2. ``MatchNext()`` during recursion (APF_DODIR) put the lock of the directory
   where the scan started in ``ap_Current->an_Lock``, not the directory holding
   the entry. ``C:Copy ALL`` then could not open files below the first level.
3. ``utility.library ToUpper()`` used Python's ``str.upper()``, which turns
   Latin-1 ``ß`` into ``"SS"`` and crashes (``ÿ`` gives a character above 255).
   MMULib's Sed hits this on MMU.guide.
4. vamos's image handler opens only OFS/FFS volumes; amitools can read and
   write PFS3 too.

(Paths through assigns in MatchFirst are worked around in vamos.py by
passing volume paths, so that is not patched here.)

Whatever the version:

- Global variables (``SetVar`` with GVF_GLOBAL_ONLY) live only in vamos's
  memory. buildhdf seeds them from the target's ENV: and writes the changes
  back to it.
- vamos opens a ``-V`` source as an image only when it is a regular file; a
  disk (``target: disk:``) is a device, so devices count too.
- vamos's icon.library (0.10.1) reads and writes ``.info`` files through their
  host path, which a volume on an image doesn't have: every icon there was
  "not found" (MagicWB's IconUpdate). They go through the volume's DOS handler
  instead, as ``Open()`` does.
- A colon right after the volume's (``Workbench::T/x``) is that volume's root,
  as in AmigaDOS. C:Edit names its work file that way ("Can't open
  Workbench::T/E00-WK1").
"""

from __future__ import annotations

import sys

FIXED_IN = None  # set to the first amitools version with upstream fixes


def _version_tuple(v: str):
    out = []
    for part in v.split("."):
        num = "".join(ch for ch in part if ch.isdigit())
        out.append(int(num) if num else 0)
    return tuple(out)


def needs_patches() -> bool:
    from importlib.metadata import version

    v = _version_tuple(version("amitools"))
    return v <= (0, 10, 0) if FIXED_IN is None else v < _version_tuple(FIXED_IN)


def _patch_same_lock():
    import amitools.vamos.lib.dos.Lock as L

    if not hasattr(L, "same_lock"):
        return

    def same_lock(dos, ctx, lock1_b_addr, lock2_b_addr):
        lock1 = dos.lock_mgr.get_by_b_addr(lock1_b_addr)
        lock2 = dos.lock_mgr.get_by_b_addr(lock2_b_addr)
        if lock1 is None or lock2 is None:
            return 0xFFFFFFFF  # LOCK_DIFFERENT
        if lock1 is lock2:
            return 0  # LOCK_SAME
        if (
            lock1.handler is not None
            and lock1.handler is lock2.handler
            and lock1.handler_lock is not None
            and lock2.handler_lock is not None
        ):
            same = lock1.handler.same_lock(lock1.handler_lock, lock2.handler_lock)
            return 0 if same else 1  # LOCK_SAME_VOLUME
        if lock1.handler is None and lock2.handler is None:
            return 0 if lock1.key == lock2.key else 0xFFFFFFFF
        return 0xFFFFFFFF

    L.same_lock = same_lock


def _patch_match_next():
    from amitools.vamos.lib.dos.MatchFirstNext import MatchFirstNext as M

    if not all(hasattr(M, a) for a in ("_push_dodir", "_get_dodir", "_fill_parent_lock", "_fill_fib")):
        return

    def _next(self, ctx):
        flags = self.anchor.ap_Flags.val
        org_flags = flags
        if flags & self.DODIR == self.DODIR:
            self.anchor.ap_Flags.val = flags & ~self.DODIR
            self._push_dodir(self.name, self.path)
        name, path, flags = self._get_dodir(flags)
        if flags != org_flags:
            self.anchor.ap_Flags.val = flags
        if path is None:
            path = next(self.matcher)
            if path is None:
                from amitools.vamos.lib.dos.Error import ERROR_NO_MORE_ENTRIES

                return ERROR_NO_MORE_ENTRIES
            name = self.path_mgr.ami_name_of_path(self.lock, path)
        self.path = path
        self.name = name
        # report the directory that holds the entry, as AmigaOS does
        self._fill_parent_lock(path)
        return self._fill_fib(ctx, path)

    M.next = _next


def _patch_to_upper():
    from amitools.vamos.lib.UtilityLibrary import UtilityLibrary as U
    from amitools.vamos.machine.regs import REG_D0

    def ToUpper(self, ctx):
        v = ctx.cpu.r_reg(REG_D0) & 0xFF
        if 97 <= v <= 122 or (224 <= v <= 254 and v != 247):
            return v - 32
        return v

    U.ToUpper = ToUpper


GVF_GLOBAL_ONLY = 0x100
GVF_SAVE_VAR = 0x1000


def _patch_global_vars():
    """AmigaDOS keeps global variables as files in ENV: (and ENVARC: with
    GVF_SAVE_VAR); vamos keeps them in a dict that is lost on exit. buildhdf
    passes ENV: in (BUILDHDF_VARS_IN, JSON name -> latin-1 text) and reads the
    program's changes back (BUILDHDF_VARS_OUT, name -> [value or null, saved]).
    Found with PrismRTG's PrismSetup DETECT, which reports through ENV: variables."""
    import atexit
    import json
    import os

    vars_in, vars_out = os.environ.get("BUILDHDF_VARS_IN"), os.environ.get("BUILDHDF_VARS_OUT")
    if not vars_in or not vars_out:
        return
    import amitools.vamos.lib.dos.Var as V

    with open(vars_in, encoding="utf-8") as f:
        env = {k.lower(): v for k, v in json.load(f).items()}
    changes: dict[str, list] = {}
    orig_get, orig_set, orig_del = V.get_var, V.set_var, V.delete_var

    def seed(dos):
        if not getattr(dos, "_buildhdf_seeded", False):
            for name, value in env.items():
                dos.global_vars.setdefault((name, 0), value)  # text variables (LV_VAR)
            dos._buildhdf_seeded = True

    def get_var(dos, ctx, name_ptr, buff_ptr, size, flags):
        seed(dos)
        return orig_get(dos, ctx, name_ptr, buff_ptr, size, flags)

    def set_var(dos, ctx, name_ptr, buff_ptr, size, flags):
        seed(dos)
        rc = orig_set(dos, ctx, name_ptr, buff_ptr, size, flags)
        if flags & GVF_GLOBAL_ONLY:
            name = ctx.mem.r_cstr(name_ptr)
            value = dos.global_vars.get((name.lower(), flags & 0xFF))
            if isinstance(value, (bytes, bytearray)):
                value = bytes(value).decode("latin-1")
            changes[name] = [value, bool(flags & GVF_SAVE_VAR)]
        return rc

    def delete_var(dos, ctx, name_ptr, flags):
        seed(dos)
        rc = orig_del(dos, ctx, name_ptr, flags)
        if flags & GVF_GLOBAL_ONLY:
            changes[ctx.mem.r_cstr(name_ptr)] = [None, bool(flags & GVF_SAVE_VAR)]
        return rc

    V.get_var, V.set_var, V.delete_var = get_var, set_var, delete_var

    def dump():
        with open(vars_out, "w", encoding="utf-8") as f:
            json.dump(changes, f)

    atexit.register(dump)


def _patch_pfs3_volumes():
    """vamos's image handler only opens OFS/FFS (ADFSVolume). amitools can read and
    write PFS3 too (VolumeFactory): use it, and key locks by the PFS3 anode
    (OFS/FFS nodes are keyed by their header block)."""
    import amitools.vamos.handler.adfs as H
    from amitools.fs.pfs3 import is_pfs3_blkdev
    from amitools.fs.pfs3.PFS3Volume import PFS3Volume
    from amitools.vamos.handler.base import HandlerLock

    if not hasattr(H, "ADFSVolume") or not hasattr(H, "AdfsLock"):
        return
    ffs_volume = H.ADFSVolume

    def volume_for(blkdev):
        return PFS3Volume(blkdev) if is_pfs3_blkdev(blkdev) else ffs_volume(blkdev)

    def lock_init(self, node, rel_path):
        block = getattr(node, "block", None)
        key = block.blk_num if block is not None else ("pfs3", node.anode)
        HandlerLock.__init__(self, key=key)
        self.node = node
        self.rel_path = rel_path
        self._entries = None

    H.ADFSVolume = volume_for
    H.AdfsLock.__init__ = lock_init


def _apply(fns):
    for fn in fns:
        try:
            fn()
        except Exception as e:  # pragma: no cover - a changed amitools layout
            print(f"buildhdf: vamos fix {fn.__name__} not applied: {e}", file=sys.stderr)


def apply_patches():
    """The bug fixes; only for amitools versions that have the bugs."""
    _apply((_patch_same_lock, _patch_match_next, _patch_to_upper, _patch_pfs3_volumes))


def apply_additions():
    """What buildhdf needs and vamos does not do; for every version."""
    _apply((_patch_global_vars, _patch_device_images, _patch_icon_files, _patch_double_colon))


def _patch_device_images():
    """A -V source that is a block or character device is an image, as a file is."""
    import os
    import stat

    from amitools.vamos.path.syspath import HostFileSystem

    is_file = HostFileSystem.is_file

    def is_file_or_disk(self, sys_path):
        if is_file(self, sys_path):
            return True
        try:
            mode = os.stat(sys_path).st_mode
        except OSError:
            return False
        return stat.S_ISBLK(mode) or stat.S_ISCHR(mode)

    HostFileSystem.is_file = is_file_or_disk


def _patch_icon_files():
    """GetDiskObject, PutDiskObject and DeleteDiskObject (and the calls built on
    them) through the DOS handler of the icon's volume, not its host path."""
    import struct

    from amitools.vamos.lib.IconLibrary import IconLibrary as Icon

    if not all(hasattr(Icon, n) for n in ("_path", "_import", "_export", "_error")):
        return

    def open_info(ctx, name, f_mode):
        dos = ctx.dos_lib
        return dos.file_mgr.open(dos.get_current_dir(ctx), ctx.mem.r_cstr(name) + ".info", f_mode)

    def read_info(ctx, name):
        fh = open_info(ctx, name, "rb")
        if fh is None:
            return None
        chunks = []
        try:
            while True:
                data = fh.read(65536)
                if data == -1:
                    return None
                if not data:
                    return b"".join(chunks)
                chunks.append(bytes(data))
        finally:
            ctx.dos_lib.file_mgr.close(fh)

    def get_disk_object(self, ctx, name):
        if not name:
            return 0
        raw = read_info(ctx, name)
        if raw is None:
            return self._error(ctx, 205)  # ERROR_OBJECT_NOT_FOUND
        try:
            return self._import(ctx, raw)
        except MemoryError:
            return self._error(ctx, 103)  # ERROR_NO_FREE_STORE
        except (ValueError, IndexError, struct.error):
            return self._error(ctx, 212)  # ERROR_OBJECT_WRONG_TYPE

    def put_disk_object(self, ctx, name, obj):
        if not name or not obj:
            return 0
        try:
            data = self._export(ctx, obj)
        except ValueError:
            return self._error(ctx, 212)
        fh = open_info(ctx, name, "wb")
        if fh is None:
            return self._error(ctx, 205)
        try:
            written = fh.write(data)
        finally:
            ctx.dos_lib.file_mgr.close(fh)
        return 1 if written == len(data) else self._error(ctx, 221)  # ERROR_DISK_FULL

    def delete_disk_object(self, ctx, name):
        if not name:
            return self._error(ctx, 205)
        dos = ctx.dos_lib
        code = dos.file_mgr.delete(dos.get_current_dir(ctx), ctx.mem.r_cstr(name) + ".info")
        return 1 if code == 0 else self._error(ctx, code)

    Icon.GetDiskObject = get_disk_object
    Icon.PutDiskObject = put_disk_object
    Icon.DeleteDiskObject = delete_disk_object


def _patch_double_colon():
    """"vol::a/b" is "vol:a/b": after the volume, ':' means its root, which it is."""
    from amitools.vamos.path.amipath import AmiPath

    init = AmiPath.__init__

    def init_root(self, pstr=""):
        if isinstance(pstr, str):
            pos = pstr.find(":")
            while pos >= 0 and pstr[pos + 1 : pos + 2] == ":":
                pstr = pstr[: pos + 1] + pstr[pos + 2 :]
        init(self, pstr)

    AmiPath.__init__ = init_root


def main(argv=None) -> int:
    if needs_patches():
        apply_patches()
    apply_additions()
    from amitools.tools.vamos import main as vamos_main

    return vamos_main(argv if argv is not None else sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main())
