"""Builds: create a target hardfile and run several install jobs on it in order.

Example (YAML)::

    target:
      image: a4000.hdf
      size: 1Gi
      overwrite: true
      # manifest: false      # no a4000.manifest.txt (what each step installed, and versions)
      partition:
        - name: DH0          # device name; also used in the jobs
          label: Workbench
          size: 300Mi        # or "50%"; the last one may be "rest"
          bootable: true
        - name: DH1
          label: Work
          size: rest
          dostype: PDS3      # PFS3 (pfs3aio); the format then defaults to "pfs3"
      filesystem:            # file system drivers in the RDB, needed to boot non-FFS partitions
        - dostype: PDS3
          image: media/workbench-322.hdf   # or: file: pfs3aio
          part: DH0
          path: L/pfs3aio

    volume:                  # mounted in every step, e.g. the downloaded packages
      - {host: downloads, name: Downloads}

    system:                  # merged into every step's system: (the build wins)
      model: A4000
      cpu: 68040

    step:
      - name: AmigaOS 3.2
        job: os32.yaml       # a job file (relative to this file) ...
      - name: MMULib         # ... or the job's sections inline ...
        settings: {script: "MMULib:Install/Install", sys: "DH0:"}
        volume: [{host: MMULib, name: MMULib}]
      - url: http://aminet.net/util/moni/xSysInfo.lha   # ... or just an archive:
        # downloaded and extracted; script, icon, app-name and user-level come
        # from its installer icon, and sys defaults to the first partition
      - base: {image: old.hdf}     # ... or an existing disk copied in, read-only (base.py)

A step (or an include: step) with ``when: {cpu: ">=68040"}`` runs only on a
machine that matches; ``{cpu}`` and CPU choices fill in its values (machine.py).
An included file may add to system: (merge_systems) and give options:
defaults the build's options: change (merge_options).

Every step gets the build's volume: list (a step's own volume with the same
name or device replaces an entry) and the target partitions as writable
volumes, which replace any volume the job declares with the same device name. A step that ends with an
error stops the build.

With the step cache (``run(step_cache=True)``, as ``buildhdf build`` does), the
image after each step is kept, and a rebuild restores it from the last unchanged
step instead of running the steps up to there (stepcache.py).
"""

from __future__ import annotations

import copy
import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field

from .amigafs import AmigaFSError
from .job import Job

STEP_JOB_KEYS = ("settings", "system", "options", "volume", "assigns", "answer", "vamos", "keymaps", "command",
                 "actions", "to", "from")


def _tool(name: str) -> str:
    cand = os.path.join(os.path.dirname(sys.executable), name)
    return cand if os.path.exists(cand) else name


OK_STATUSES = ("ok", "exit", "skipped")  # a step that doesn't stop the build


@dataclass
class StepResult:
    name: str
    status: str
    message: str
    events: list = field(default_factory=list)
    questions: list = field(default_factory=list)
    cached: bool = False  # restored from the step cache, not run


STEP_DIR = "_dir"  # where an included step came from: its relative paths start there
STEP_WHEN = "_when"  # the when: of the includes a step came from: all must hold


def _dos_long(value, what: str) -> str:
    """A partition's MaxTransfer or Mask (``0x1FE00``, quoted or not, or decimal)
    as rdbtool takes it."""
    try:
        n = value if isinstance(value, int) and not isinstance(value, bool) else int(str(value), 0)
    except ValueError:
        n = -1
    if not 0 < n <= 0xFFFFFFFF:
        raise ValueError(f"{what}: not a number from 1 to 0xFFFFFFFF")
    return f"{n:#x}"


def expand_includes(steps: list, base_dir: str, _chain: tuple = (), systems: list | None = None,
                    _when: tuple = (), options: list | None = None, build_dir: str | None = None) -> list:
    """Replace each ``- include: file.yaml`` (or a list of files) with that file's
    ``step:`` list, recursively; search.find_include finds the file, by its path
    or its name (``include: os323``). Paths inside included steps stay relative to
    the file they are written in. An include's ``when:`` goes on each of its steps. An
    included file's ``system:`` is appended to ``systems`` as (file, system), its
    ``rom:`` made absolute; its ``options:`` to ``options`` as (file, options,
    depth), depth 1 for a file the build includes."""
    from . import config
    from .search import find_include, is_media

    build_dir = build_dir or base_dir
    out = []
    for i, step in enumerate(steps or [], 1):
        if not isinstance(step, dict) or "include" not in step:
            if isinstance(step, dict) and _when:
                step = dict(step)
                step[STEP_WHEN] = list(_when) + list(step.get(STEP_WHEN, []))
            out.append(step)
            continue
        extra = set(step) - {"include", "when"}
        if extra:
            raise config.ConfigError(f"step {i}: an include: step has only include: and when: "
                                     f"(not {', '.join(sorted(extra))})")
        when = _when + ((step["when"],) if "when" in step else ())
        files = step["include"] if isinstance(step["include"], list) else [step["include"]]
        for f in files:
            try:
                path = find_include(str(f), base_dir, build_dir)
            except config.ConfigError as e:
                raise config.ConfigError(f"step {i}: {e}") from None
            if path in _chain:
                raise config.ConfigError(f"include loop: {' -> '.join(_chain + (path,))}")
            data = config.load(path)
            other = set(data) - {"step", "system", "options"}
            if other:
                raise config.ConfigError(f"{path}: an included file has only step:, system: and options: "
                                         f"(not {', '.join(sorted(other))})")
            sub_dir = os.path.dirname(path)
            if data.get("options"):
                from . import machine

                # defaults are declared, whether or not a when: runs the file's steps
                if options is None:
                    raise config.ConfigError(f"{path}: an included file's options: are for builds")
                defaults, decls = machine.declared_options(data["options"], f"{path}: options")
                options.append((path, defaults, len(_chain) + 1, decls))
            if data.get("system"):
                if when:
                    raise config.ConfigError(f"{path}: has a system:, so it can't be included with a when: "
                                             f"(the machine would depend on itself)")
                if systems is None:
                    raise config.ConfigError(f"{path}: an included file's system: is for builds")
                system = dict(data["system"])
                if system.get("rom") and not is_media(system["rom"]):
                    system["rom"] = os.path.join(sub_dir, os.path.expanduser(str(system["rom"])))
                systems.append((path, system))
            for sub in expand_includes(data.get("step") or [], sub_dir, _chain + (path,), systems, when, options,
                                       build_dir):
                if isinstance(sub, dict):
                    sub = dict(sub)
                    sub.setdefault(STEP_DIR, sub_dir)
                out.append(sub)
    return out


def merge_systems(build_system: dict, included: list, build_path: str = "the build") -> dict:
    """The build's system: with the included files' system: entries added. A key
    set to different values (by the build and an include, or by two includes) is
    an error: the machine is described once."""
    from . import config

    def same(a, b):
        if isinstance(a, (dict, list)) or isinstance(b, (dict, list)):
            return a == b
        return str(a).strip().lower() == str(b).strip().lower()

    out = dict(build_system)
    source = {k: build_path for k in out}
    for path, system in included:
        for key, value in system.items():
            if key in out and not same(out[key], value):
                raise config.ConfigError(f"system: {key}: {path} says {value!r}, but {source[key]} says "
                                         f"{out[key]!r}")
            out.setdefault(key, value)
            source.setdefault(key, path)
    return out


def merge_options(build_options: dict, included: list) -> dict:
    """The build's options: over the defaults of the files it includes. Of two
    included files, the one nearer the build wins (os323.yaml over the
    mmulib.yaml it includes); two at the same depth that differ are an error."""
    from . import config

    out = dict(build_options or {})
    chosen: dict = {}  # name: (depth, file, value)
    for path, opts, depth, *_ in included:
        for name, value in opts.items():
            if name in (build_options or {}):
                continue  # the build's own win
            if name not in chosen or depth < chosen[name][0]:
                chosen[name] = (depth, path, value)
            elif depth == chosen[name][0] and chosen[name][2] != value:
                raise config.ConfigError(f"options: {name}: {path} says {value!r}, but {chosen[name][1]} says "
                                         f"{chosen[name][2]!r}; set it in the build's options:")
    for name, (_, _, value) in chosen.items():
        out.setdefault(name, value)
    return out


class Build:
    def __init__(self, config: dict, base_dir: str, validate: bool = True):
        """``validate``: stop at an option value its include doesn't allow (check.py
        reports them instead)."""
        from . import machine
        from .config import ConfigError

        self.config = dict(config)
        self.base_dir = base_dir
        self.path = None  # the build file, when loaded from one (the step cache's name for it)
        self._manifest = None  # image.BuildManifest, while run() writes one
        build_options = machine.check_options(self.config.get("options"), "options")
        self.build_options = dict(build_options or {})  # the build file's own, without its includes'
        self.included_options: set = set()
        self.option_files: list = []  # (file, defaults, depth, declarations), for check and options
        if self.config.get("step"):
            systems: list = []
            options: list = []
            self.config["step"] = expand_includes(self.config["step"], base_dir, systems=systems, options=options)
            if systems:
                self.config["system"] = merge_systems(self.config.get("system") or {}, systems)
            if options:
                self.config["options"] = merge_options(build_options, options)
                self.included_options = {n for _, o, *_ in options for n in o}
            self.option_files = options
            if validate:
                problems = self.option_problems()
                if problems:
                    raise ConfigError("\n".join(problems))
        # a mistake in a step's when: shows before anything is written
        for i, step in enumerate(self.config.get("step") or [], 1):
            if isinstance(step, dict):
                m = machine.facts(self.system(step), self.options(step))
                for when in list(step.get(STEP_WHEN, [])) + ([step["when"]] if "when" in step else []):
                    machine.check(when, m, f"step {i}: when")  # kickstart from a rom: is checked later

    @classmethod
    def load(cls, path: str, validate: bool = True) -> "Build":
        from . import config

        build = cls(config.load(path), os.path.dirname(os.path.abspath(path)), validate)
        build.path = os.path.abspath(path)
        return build

    # ------------------------------------------------------------ target

    @property
    def target(self) -> dict:
        return self.config.get("target", {})

    def target_disk(self):
        """The checked ``target: disk:`` (realdisk.py), or None for an image."""
        if "disk" not in self.target:
            return None
        if getattr(self, "_disk", None) is None:
            from .realdisk import check

            if "image" in self.target:
                raise ValueError("target: give image: (a hardfile) or disk: (a whole disk), not both")
            if "size" in self.target:
                raise ValueError("target: disk: uses the whole disk; leave out size:")
            self._disk = check(self.target["disk"])
        return self._disk

    def image_path(self) -> str:
        disk = self.target_disk()
        if disk:
            return disk.path
        if "image" not in self.target:
            raise ValueError("target: needs image: (a hardfile to write) or disk: (a whole disk)")
        return os.path.join(self.base_dir, os.path.expanduser(self.target["image"]))

    def partitions(self) -> list[dict]:
        parts = self.target.get("partition") or [{"name": "DH0", "label": "Workbench", "size": "rest", "bootable": True}]
        return parts

    ENVARC_SYS = ["Prefs", "Env-Archive", "Sys"]  # where the OS keeps def_harddisk.info ...

    def disk_icons(self, log=print):
        """Give each partition its Disk.info, the icon Workbench shows for the volume.
        Without one Workbench shows def_disk.info, a floppy disk. A partition's
        ``icon:``:

        * ``auto`` (the default): a partition without a Disk.info gets the OS's own
          icon from ENVARC:Sys on the partition the OS is on (AmigaOS 3.2 has them):
          def_sys.info on that partition, def_work.info if its label is Work, else
          def_harddisk.info. One with a Disk.info, such as the one the OS installer
          wrote, keeps it. Without those icons (AmigaOS 3.1) nothing is written;
        * a name: ENVARC:Sys/def_<name>.info, ``harddisk``, ``work``, ``sys``, ``cd0`` ...;
        * a file: an icon on the host, relative to the build file or ``{media}/...``;
        * ``none``: nothing is written.

        A name or a file replaces a Disk.info that is there. What is written is a
        disk icon (icons.as_disk_icon): another kind gets the type WB_DISK."""
        from .amigafs.adfs import AdfsBackend
        from .icons import as_disk_icon

        image = self.image_path()
        parts = self.partitions()

        def backend(p, read_only=True):
            return AdfsBackend(image, part=p["name"], read_only=read_only)

        def read(p, path):
            b = backend(p)
            try:
                return b.read(path)
            except AmigaFSError:
                return None
            finally:
                b.close()

        def os_partition():  # where ENVARC:Sys is, a bootable one first
            for p in sorted(parts, key=lambda p: not p.get("bootable")):
                b = backend(p)
                try:
                    if b.stat(self.ENVARC_SYS):
                        return p
                except AmigaFSError:
                    pass
                finally:
                    b.close()
            return None

        system = os_partition()

        def default_icon(name):
            return read(system, self.ENVARC_SYS + [f"def_{name}.info"]) if system else None

        for p in parts:
            vol = f"{p['name']}: ({p.get('label', p['name'])})"
            icon = str(p.get("icon", "auto"))
            if icon == "none":
                continue
            if icon == "auto":
                if read(p, ["Disk.info"]) is not None:
                    continue
                name = ("sys" if p is system else
                        "work" if str(p.get("label", "")).lower() == "work" else "harddisk")
                data, what = default_icon(name), f"def_{name}.info"
                if data is None:
                    continue
            elif re.fullmatch(r"[A-Za-z0-9_-]+", icon):
                data, what = default_icon(icon), f"def_{icon}.info"
                if data is None:
                    log(f"warning: {vol}: icon: {icon}: no ENVARC:Sys/def_{icon}.info on the disk")
                    continue
            else:
                path = os.path.join(self.base_dir, os.path.expanduser(self.media(icon)))
                try:
                    with open(path, "rb") as f:
                        data, what = f.read(), icon
                except OSError as e:
                    log(f"warning: {vol}: icon: {e}")
                    continue
            try:
                data = as_disk_icon(data)  # Workbench opens a volume only by a disk icon
            except ValueError:
                log(f"warning: {vol}: icon: {what} is not an icon")
                continue
            b = backend(p, read_only=False)
            try:
                b.write(["Disk.info"], data)
            finally:
                b.close()
            log(f"{vol}: Disk.info from {what}")

    @staticmethod
    def _is_pfs(dostype: str) -> bool:
        d = str(dostype).upper()
        return d.startswith(("PFS", "PDS", "0X504653", "0X504453"))

    @classmethod
    def _format_for(cls, dostype: str) -> str:
        """xdftool's format for a partition's dostype: the boot block must agree with
        the RDB (Kickstart 1.3's FFS knows only DOS1, not the international DOS3)."""
        from amitools.fs import DosType

        if cls._is_pfs(dostype):
            return "pfs3"
        num = DosType.parse_dos_type_str(str(dostype))
        return DosType.num_to_tag_str(num) if num is not None and DosType.is_valid(num) else "ffs+intl"

    def _filesystem_files(self) -> list[tuple[str, dict]]:
        """target: filesystem: drivers to embed in the RDB, as (host file, spec).
        A driver comes from a host ``file``, or from ``image`` (+ ``part``) at Amiga
        ``path``, e.g. L/pfs3aio on an installed AmigaOS 3.2.2 hardfile."""
        import tempfile

        from .amigafs.adfs import AdfsBackend
        from .amigafs.vfs import split_parts

        out = []
        for spec in self.target.get("filesystem", []):
            if "file" in spec:
                out.append((os.path.join(self.base_dir, os.path.expanduser(self.media(spec["file"]))), spec))
                continue
            b = AdfsBackend(os.path.join(self.base_dir, os.path.expanduser(self.media(spec["image"]))),
                            part=spec.get("part"))
            try:
                data = b.read(split_parts(spec["path"]))
            finally:
                b.close()
            fd, tmp = tempfile.mkstemp(prefix="buildhdf-fs-")
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            out.append((tmp, spec))
        return out

    def _check_overwrite(self):
        """The target may be written: a disk, or an image that exists, needs overwrite: true."""
        disk = self.target_disk()
        if disk:
            if not self.target.get("overwrite", False):
                raise FileExistsError(f"{disk.description}: everything on it will be erased "
                                      "(set target: overwrite: true to do that)")
        elif os.path.exists(self.image_path()) and not self.target.get("overwrite", False):
            raise FileExistsError(f"{self.image_path()} exists (set target: overwrite: true to replace it)")

    def create_target(self, log=print):
        image = self.image_path()
        disk = self.target_disk()
        self._check_overwrite()
        if disk:
            log(f"erasing {disk.description}")
        elif os.path.exists(image):
            os.remove(image)
        filesystems = self._filesystem_files()
        # room in the RDB for the drivers: about one LSEG block per 492 bytes
        rdb_cyls = self.target.get("rdb-cyls")
        if rdb_cyls is None:
            blocks = 64 + sum(os.path.getsize(f) // 492 + 4 for f, _ in filesystems)
            rdb_cyls = max(2, -(-blocks // 32))  # 32 blocks per cylinder (rdbtool's geometry)
        if disk:  # init opens the disk and takes its geometry from its size
            from .realdisk import wipe_ends

            wipe_ends(disk)
            cmd = [_tool("rdbtool"), image, "init", "bs=512", f"rdb_cyls={rdb_cyls}"]
        else:
            cmd = [_tool("rdbtool"), image, "create", f"size={self.target.get('size', '500Mi')}", "+", "init",
                   f"rdb_cyls={rdb_cyls}"]
        parts = self.partitions()
        for i, p in enumerate(parts):
            size = str(p.get("size", "rest"))
            opts = [f"name={p['name']}", f"dostype={p.get('dostype', 'DOS3')}"]
            if p.get("bootable"):
                opts.append("bootable=true")
            if "boot-pri" in p:
                opts.append(f"pri={p['boot-pri']}")
            # DosEnvec fields; MaxTransfer 0x1FE00 (128 KiB less a block) suits every controller
            for key, env, default in (("max-transfer", "max_transfer", 0x1FE00), ("mask", "mask", None)):
                value = p.get(key, default)
                if value is not None:
                    opts.append(f"{env}={_dos_long(value, f'{value!r} ({p['name']}: {key})')}")
            if size == "rest":
                if i != len(parts) - 1:
                    raise ValueError("only the last partition can use size = 'rest'")
                cmd += ["+", "fill"] + opts
            else:
                if size[-2:] in ("Ki", "Mi", "Gi"):
                    size += "B"  # rdbtool's add wants "300MiB" (create accepts "1Gi")
                cmd += ["+", "add", f"size={size}"] + opts
        for path, spec in filesystems:
            cmd += ["+", "fsadd", path, f"dostype={spec['dostype']}"]
            if "version" in spec:
                cmd.append(f"version={spec['version']}")
        try:
            r = subprocess.run(cmd, capture_output=True, text=True)
        finally:
            for path, spec in filesystems:
                if "file" not in spec:
                    os.remove(path)
        if r.returncode != 0 or "ERROR" in r.stdout:
            raise RuntimeError(f"rdbtool failed: {(r.stdout + r.stderr).strip()}")
        for p in parts:
            fs = p.get("fs") or self._format_for(p.get("dostype", "DOS3"))
            r = subprocess.run([_tool("xdftool"), image, "open", f"part={p['name']}", "+", "format",
                                p.get("label", p["name"]), fs], capture_output=True, text=True)
            if r.returncode != 0:
                raise RuntimeError(f"xdftool format {p['name']} failed: {(r.stdout + r.stderr).strip()}")
        pfs = [p["name"] for p in parts if self._is_pfs(p.get("dostype", "DOS3"))]
        if pfs and not filesystems:
            log(f"warning: {', '.join(pfs)} use PFS3 but no target: filesystem: driver is in the RDB: "
                "Kickstart cannot mount them at boot")
        log(f"created {disk.description if disk else image}: " + ", ".join(
            f"{p['name']}: {p.get('label', p['name'])} ({p.get('dostype', 'DOS3')})" for p in parts)
            + (f"; RDB drivers: {', '.join(s['dostype'] for _, s in filesystems)}" if filesystems else ""))

    # ------------------------------------------------------------- steps

    def _step_config(self, step: dict) -> tuple[dict, str]:
        step_dir = step.get(STEP_DIR, self.base_dir)  # an included step: its own file's folder
        if "job" in step:
            from . import config

            path = os.path.join(step_dir, os.path.expanduser(step["job"]))
            cfg = config.load(path)
            base = os.path.dirname(os.path.abspath(path))
        else:
            cfg = {k: copy.deepcopy(step[k]) for k in STEP_JOB_KEYS if k in step}
            base = step_dir
        # inline sections in a step that also names a job file extend it
        for k in ("answer", "command"):
            if "job" in step and k in step:
                cfg.setdefault(k, []).extend(copy.deepcopy(step[k]))
        # shorthands: url: (archives) and host: (host directories or files) add the
        # step's package volumes; icon: beside one is its installer icon
        from .job import package_volumes

        vols = package_volumes(step)
        if vols:
            cfg.setdefault("volume", []).extend(vols)
        # an application step runs on the installed system: sys defaults to the
        # first target partition
        settings = cfg.setdefault("settings", {})
        settings.setdefault("sys", self.partitions()[0]["name"] + ":")
        # the build's machine profile wins; its rom: is relative to the build file
        cfg["system"] = {**cfg.get("system", {}), **self.system()}
        cfg["options"] = {**(cfg.get("options") or {}), **(self.config.get("options") or {})}
        # volumes common to all steps (build-level volume:), unless the step has its
        # own with the same name or device
        def ident(v):
            return {str(v[k]).lower() for k in ("name", "device") if v.get(k)}

        step_vols = list(cfg.get("volume", []))
        taken = set().union(*(ident(v) for v in step_vols)) if step_vols else set()
        common = [self._absolute(v) for v in self.config.get("volume", []) if not ident(v) & taken]
        # the target partitions replace volumes with the same device names
        devices = {p["name"].lower() for p in self.partitions()}
        vols = [v for v in common + step_vols if str(v.get("device", "")).lower() not in devices]
        image = self.image_path()
        targets = [{"image": image, "part": p["name"], "device": p["name"], "write": True} for p in self.partitions()]
        cfg["volume"] = vols + targets  # sources first: images inside them may be referenced
        return cfg, base

    def media_dirs(self) -> list[str]:
        """The folders ``{media}/...`` paths are looked for in (search.py)."""
        from .search import media_dirs

        return media_dirs(self.base_dir, self.config.get("media"))

    def media(self, value):
        """A ``{media}/...`` value as the host file it names; anything else as it is."""
        from .search import find_media, is_media

        return find_media(value, self.media_dirs()) if is_media(value) else value

    def system(self, step: dict | None = None) -> dict:
        """The build's system: (its rom: made absolute), over a step's own."""
        system = dict(self.config.get("system", {}))
        if system.get("rom"):
            system["rom"] = os.path.join(self.base_dir, os.path.expanduser(str(self.media(system["rom"]))))
        return {**((step or {}).get("system") or {}), **system}

    def options(self, step: dict | None = None) -> dict:
        """The build's options (with its includes' defaults), over a step's own."""
        return {**((step or {}).get("options") or {}), **(self.config.get("options") or {})}

    def machine(self, step: dict | None = None) -> dict:
        """The machine a step is for, as machine.facts gives it, with the options."""
        from . import machine
        from .kickstart import resolve

        return machine.facts(resolve(self.system(step), self.base_dir), self.options(step))

    def option_declarations(self) -> dict:
        """The options the build's includes offer: name -> {"default": the value the
        includes give, "choices": the values allowed (those every file that lists
        some allows) or None, "help": the text of the deepest file that has one (the
        file the option belongs to: cd.yaml, not the machine file that sets it),
        "files": the files that declare it}."""
        from . import machine

        nearest: dict = {}  # name: (depth, the default), as merge_options picks it; None for a tie
        for _, opts, depth, _ in self.option_files:
            for name, value in opts.items():
                if name not in nearest or depth < nearest[name][0]:
                    nearest[name] = (depth, value)
                elif depth == nearest[name][0] and nearest[name][1] != value:
                    nearest[name] = (depth, None)  # two files differ: the build settles it
        out: dict = {}
        for path, _, depth, decls in self.option_files:
            for name, decl in decls.items():
                d = out.setdefault(name, {"default": nearest[name][1], "choices": None, "help": "",
                                          "files": [], "_depth": -1, "_choice_files": []})
                if path not in d["files"]:
                    d["files"].append(path)
                if decl["choices"] is not None:
                    d["choices"] = decl["choices"] if d["choices"] is None else \
                        [c for c in d["choices"] if machine.option_allows(decl["choices"], c)]
                    d["_choice_files"].append(path)
                if decl["help"] and depth >= d["_depth"]:
                    d["help"], d["_depth"] = decl["help"], depth
        return out

    def option_problems(self) -> list[str]:
        """The options whose value (the build's, or an include's default over
        another's) isn't one of the choices an include allows."""
        from . import machine
        from .search import include_label

        problems = []
        options = self.config.get("options") or {}
        for name, d in self.option_declarations().items():
            if name not in options or d["choices"] is None or machine.option_allows(d["choices"], options[name]):
                continue
            where = "options" if name in self.build_options else "the includes' options"
            choices = ", ".join(machine._text(c) for c in d["choices"])
            files = ", ".join(include_label(f) for f in dict.fromkeys(d["_choice_files"]))
            problems.append(f"{where}: {name}: {machine._text(options[name])!r} is not one of {choices} ({files})")
        return problems

    def unused_options(self) -> list[str]:
        """The build's own options that no step uses and no included file
        declares: most likely a typo (glowicon for glowicons)."""
        from . import machine

        used = machine.used_options(self.config.get("step") or [])
        return sorted(n for n in (self.config.get("options") or {})
                      if n not in used and n not in self.included_options)

    _PATH_KEYS = ("url", "host", "iso", "image")

    def _option_paths(self, value, key=None):
        """A host path one of the build's options gives, as the whole of a url:,
        host:, iso: or image: (url: "{picasso96}" in an include, with options:
        picasso96: media/Picasso96.lha), is relative to the build file that set
        it, not to the include: made absolute here, before the placeholder is
        filled in. URLs and Amiga paths are left alone. A ``{media}/...`` path,
        there or in the option, becomes the media file it names."""
        from .fetch import is_url
        from .search import is_media

        if isinstance(value, dict):
            return {k: v if k in (STEP_DIR, "system", "options") else
                    self._option_paths(v, k if k in self._PATH_KEYS else None) for k, v in value.items()}
        if isinstance(value, list):
            return [self._option_paths(v, key) for v in value]
        if key and isinstance(value, str):
            if is_media(value):
                return self.media(value)
            m = re.fullmatch(r"\{([a-z][a-z0-9_-]*)\}", value.strip())
            if m and is_media((self.config.get("options") or {}).get(m.group(1))):
                return self.media(self.config["options"][m.group(1)])
            if m and isinstance(self.build_options.get(m.group(1)), str):
                path = os.path.expanduser(self.build_options[m.group(1)])
                if path and not is_url(path) and not (":" in path and not os.path.isabs(path)):
                    return os.path.join(self.base_dir, path)
        return value

    def _absolute(self, vol: dict) -> dict:
        """A build-level volume with host paths made absolute, so they mean the same
        in steps loaded from job files in other directories. Amiga paths (an image
        on another volume, "AmigaOS3.2CD:ADF/x.adf") are left alone."""
        vol = dict(vol)
        from .fetch import is_url

        for key in ("host", "iso", "image", "url"):
            value = vol.get(key)
            if not value or (key == "url" and is_url(str(value))):
                continue
            value = self.media(value)
            path = os.path.expanduser(str(value))
            if key in ("image", "url") and ":" in path and not os.path.isabs(path):
                continue  # on another volume
            vol[key] = os.path.join(self.base_dir, path)
        return vol

    def _base(self, step: dict, name: str, log) -> StepResult:
        """A base: step copies a read-only source disk into the target (base.py)."""
        from .base import BaseCopier, BaseError

        extra = set(step) - {"name", "base", STEP_DIR, STEP_WHEN}
        if extra:
            return StepResult(name, "error", f"a base step has only name: and base: (not {', '.join(sorted(extra))})")
        try:
            msg = BaseCopier(self.image_path(), [p["name"] for p in self.partitions()],
                             step.get(STEP_DIR, self.base_dir), log).run(step)
        except (BaseError, ValueError, OSError) as e:
            log(f"    error: {e}")
            return StepResult(name, "error", str(e))
        log("    ok")
        return StepResult(name, "ok", msg)

    def run(self, log=print, step_cache: bool = False, from_step: int | None = None,
            update_check: bool = True) -> list[StepResult]:
        """Create the target and run the steps. With ``step_cache`` the image after
        each step is kept (stepcache.py), and a rebuild restores it from the last
        unchanged step instead of running the steps up to there; ``from_step``
        runs every step from that one (counted from 1) again. Without
        ``update_check``, downloads already in the download cache are used as they
        are, without asking their servers for a newer file."""
        from . import fetch

        fetch.new_run(check=update_check)  # every URL is checked for a newer file, once in this build
        if not update_check:
            log("downloads in the download cache are used without checking for newer files")
        disk = self.target_disk()  # checked before anything is written
        cache = None
        if step_cache:
            if disk:
                log("the step cache is not used for a real disk: every step runs")
            elif not self.target.get("create", True):
                log("the step cache is not used for an existing image (target: create: false): every step runs")
            else:
                from .stepcache import StepCache

                cache = StepCache(self.path or os.path.join(self.base_dir, "<build>"))
        if self.target.get("create", True):
            if cache:
                self._check_overwrite()  # created, or restored from the cache, before the first step runs
            else:
                self.create_target(log)
        self._manifest = self._start_manifest(log)
        if self._manifest and not cache:
            self._manifest_start(log)  # with the cache, once the image is there (materialize)
        results: list[StepResult] = []
        try:
            results = self._run_steps(log, cache, from_step)
            if all(r.status in OK_STATUSES for r in results):
                self.disk_icons(log)
            return results
        finally:
            if self._manifest:
                try:
                    self._manifest.write(results, len(self.config.get("step", [])))
                    log(f"manifest: {self._manifest.path}")
                except (OSError, AmigaFSError) as e:
                    log(f"warning: manifest not written: {e}")
            if disk:
                os.sync()
                log(f"{disk.description}: finished; eject it with: {disk.eject}")
            if not update_check:
                fetch.new_run()  # what runs next in this process checks again

    def manifest_path(self) -> str | None:
        """Where target: manifest: puts the list of what each step installed: beside
        the image (a1200.manifest.txt), or for a real disk beside the build file;
        None with manifest: false."""
        value = self.target.get("manifest", True)
        if value is False:
            return None
        if isinstance(value, str):
            return os.path.join(self.base_dir, os.path.expanduser(value))
        disk = self.target_disk()
        if disk:
            return os.path.join(self.base_dir, os.path.basename(disk.path) + ".manifest.txt")
        return os.path.splitext(self.image_path())[0] + ".manifest.txt"

    def _start_manifest(self, log):
        path = self.manifest_path()
        if not path:
            return None
        from .image import BuildManifest

        try:
            return BuildManifest(self.image_path(), [p["name"] for p in self.partitions()], path)
        except (OSError, AmigaFSError) as e:
            log(f"warning: no manifest: {e}")
            return None

    def _manifest_start(self, log):
        try:
            self._manifest.start()
        except (OSError, AmigaFSError) as e:
            log(f"warning: no manifest: {e}")
            self._manifest = None

    def _manifest_step(self, results: list):
        if getattr(self, "_manifest", None):
            self._manifest.step(len(results) - 1)

    @staticmethod
    def step_name(step: dict, i: int) -> str:
        url_name = ""
        for key in ("url", "host"):
            pkg = step.get(key)
            first = pkg if isinstance(pkg, (str, dict)) else (pkg or [""])[0]
            first = first.get(key, "") if isinstance(first, dict) else first
            url_name = url_name or os.path.basename(str(first).split("?")[0].rstrip("/"))
        return str(step.get("name") or step.get("job") or url_name
                   or ("base" if "base" in step else "fail" if "fail" in step else f"step {i}"))

    @staticmethod
    def _cache_payload(cfg: dict, m: dict) -> dict:
        """What a job step's step-cache key covers: its settings and the machine,
        with only the options it uses (placeholders and when: keys left in a job
        file), so changing another option doesn't run it again."""
        from . import machine

        used = machine.used_options({k: v for k, v in cfg.items() if k != "options"})
        cfg = {**cfg, "options": {k: v for k, v in (cfg.get("options") or {}).items() if k in used}}
        m = {**m, "_options": {k: v for k, v in (m.get("_options") or {}).items() if k in used}}
        return {"job": cfg, "machine": m}

    def _on_machine(self, step: dict, i: int) -> tuple[dict | None, dict]:
        """(step ``i`` as it runs, the machine it is for): the machine decides its
        when: (the step's and its includes'), {cpu} and CPU choices in it. The
        step is None when its when: does not hold. A bad ROM or a CPU choice with
        nothing for this CPU raises ConfigError or ValueError."""
        from . import machine

        m = self.machine(step)
        whens = list(step.get(STEP_WHEN, [])) + ([step["when"]] if "when" in step else [])
        if not all(machine.check(w, m, f"step {i}: when") for w in whens):
            return None, m
        step = self._option_paths({k: v for k, v in step.items() if k not in ("when", STEP_WHEN)})
        return machine.apply(step, m, f"step {i}", skip=("system", "options", STEP_DIR)), m

    def _key_input(self, step: dict, m: dict) -> tuple[dict, str, dict | None]:
        """(what a step's cache key covers, where its relative paths start, the
        job settings it runs with: None for a base: step)."""
        if "base" in step:
            return {"base": step}, step.get(STEP_DIR, self.base_dir), None
        cfg, base = self._step_config(step)
        return self._cache_payload(cfg, m), base, cfg

    def _check_downloads(self, log):
        """With the step cache, each key covers the archives its step downloads,
        checked with their servers for a newer file: check every step's at once
        (fetch.check_all), as the steps run on this machine, up to one that stops
        the build, so the keys don't wait for one server after another."""
        from . import fetch
        from . import stepcache

        urls = stepcache.downloads(self.target.get("filesystem") or [])
        for i, step in enumerate(self.config.get("step", []), 1):
            try:
                ran, m = self._on_machine(step, i)
                if ran is None:
                    continue
                if "fail" in ran:
                    break
                payload, _, _ = self._key_input(ran, m)
            except Exception:  # the build stops at this step: it reports why
                break
            urls += stepcache.downloads(payload)
        urls = [u for u in dict.fromkeys(urls) if not fetch.is_current(u)]
        if not urls:
            return
        n = f"{len(urls)} download{'' if len(urls) == 1 else 's'}"
        log(f"checking {n} for newer files (step cache) ..." if fetch.checks_for_updates()
            else f"getting {n} not in the download cache (step cache) ...")
        start = time.monotonic()
        got = fetch.check_all(urls, log)
        msg = f"    done ({time.monotonic() - start:.1f}s)"
        if got:
            msg += ": downloaded " + ", ".join(os.path.basename(u.split("?", 1)[0]) or u for u in got)
        log(msg)

    def _run_steps(self, log, cache=None, from_step: int | None = None) -> list[StepResult]:
        from . import machine
        from . import stepcache
        from .config import ConfigError

        results = []
        carried: dict = {}  # assigns earlier steps made on the target (Job.carried_assigns)
        total = len(self.config.get("step", []))
        for name in self.unused_options():
            log(f"warning: options: {name} is not used by any step (a typo?)")
        # With the step cache, nothing runs while the steps are those of a cached
        # run: the image is restored from the last of them before the first step
        # that changed (or at the end).
        key = None
        if cache:
            self._check_downloads(log)  # what the keys need from servers, all at once
            try:
                key = stepcache.layout_key(self.target, self.base_dir, log)
            except (OSError, ValueError, RuntimeError) as e:
                log(f"warning: the step cache is not used: {e}")
                cache = None
        replay = cache is not None
        hit = None  # (key, step number) of the last step found in the cache
        chain: list[str] = []  # this run's keys, recorded for the next

        def materialize():
            nonlocal replay
            if not replay:
                return
            replay = False
            if hit:
                image = self.image_path()
                if os.path.exists(image):
                    os.remove(image)
                cache.restore(hit[0], image)
                log(f"    image restored from the step cache (after step {hit[1]})")
            else:
                self.create_target(log)
            if self._manifest:
                self._manifest_start(log)

        def step_key(payload, base):
            nonlocal cache
            try:
                return stepcache.step_key(key, payload, base, self.image_path(), log)
            except Exception as e:  # a download that fails: the step reports it when it runs
                log(f"    warning: the step cache is not used from here on: {e}")
                materialize()
                cache = None
                return None

        def cached(k, i, name) -> bool:
            nonlocal hit, carried, key
            if not (replay and k and cache.has(k) and (from_step is None or i < from_step)):
                return False
            hit = (k, i)
            carried = cache.state(k).get("carried") or {}
            key = k
            chain.append(k)
            log(f"[{i}/{total}] {name}: from the step cache")
            results.append(StepResult(name, "ok", "from the step cache", cached=True))
            if self._manifest:  # what the step changed, as stored with it
                self._manifest.record(len(results) - 1, cache.state(k).get("manifest"))
            return True

        def keep(k, name):
            nonlocal key
            if cache and k:
                state = {"carried": carried}
                if self._manifest:
                    state["manifest"] = self._manifest.steps.get(len(results) - 1)
                cache.store(k, self.image_path(), state, name)
                key = k
                chain.append(k)

        for i, step in enumerate(self.config.get("step", []), 1):
            try:
                ran, m = self._on_machine(step, i)
            except (ConfigError, ValueError) as e:  # a bad ROM or a CPU choice with nothing for this CPU
                materialize()
                name = self.step_name(step, i)
                log(f"[{i}/{total}] {name} ...\n    error: {e}")
                results.append(StepResult(name, "error", str(e)))
                log(f"build stopped at step {i} ({name})")
                break
            if ran is None:
                name = machine.substitute(self.step_name(step, i), m)
                log(f"[{i}/{total}] {name}: skipped (not for this machine)")
                results.append(StepResult(name, "skipped", "when: does not hold for this machine"))
                continue
            step = ran
            name = self.step_name(step, i)
            if "fail" in step:  # an include's check: when: says when this build can't go on
                materialize()
                log(f"[{i}/{total}] {name} ...")
                extra = set(step) - {"name", "fail", STEP_DIR}
                msg = (f"a fail: step has only name:, fail: and when: (not {', '.join(sorted(extra))})" if extra
                       else str(step["fail"]))
                log(f"    error: {msg}")
                results.append(StepResult(name, "error", msg))
                log(f"build stopped at step {i} ({name})")
                break
            if "base" in step:
                k = step_key(*self._key_input(step, m)[:2]) if cache else None
                if cached(k, i, name):
                    continue
                materialize()
                log(f"[{i}/{total}] {name} ...")
                results.append(self._base(step, name, log))
                self._manifest_step(results)
                if results[-1].status != "ok":
                    log(f"build stopped at step {i} ({name})")
                    break
                keep(k, name)
                continue
            payload, base, cfg = self._key_input(step, m)
            k = step_key(payload, base) if cache else None
            if cached(k, i, name):
                continue
            materialize()
            log(f"[{i}/{total}] {name} ...")
            if carried:
                cfg["_carried_assigns"] = copy.deepcopy(carried)
            job = Job(cfg, base)
            try:
                it, res = job.run()
            except (ValueError, OSError, AmigaFSError) as e:  # the step can't start: it fails
                msg = getattr(e, "msg", None) or str(e)
                log(f"    error: {msg}")
                results.append(StepResult(name, "error", msg))
                log(f"build stopped at step {i} ({name})")
                break
            results.append(StepResult(name, res.status, res.message, it.events, it.questions))
            self._manifest_step(results)
            carried = getattr(job, "carried_assigns", carried)
            for text in job.warnings:
                log(f"    warning: {text}")
            log(f"    {res.status}" + (f": {res.message.splitlines()[0]}" if res.message else ""))
            if res.status not in OK_STATUSES:
                log(f"build stopped at step {i} ({name})")
                break
            keep(k, name)
        materialize()  # every step came from the cache (or there were none)
        if cache is not None and chain:
            cache.record(chain)
        return results
