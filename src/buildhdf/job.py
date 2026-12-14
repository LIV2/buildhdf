"""A job: volumes + answers + settings from one YAML file, and running it.

Sections: ``settings``, ``system``, ``volume`` (a list), ``assigns``, ``answer`` (a
list, see answers.py), ``command`` (a list), ``vamos`` and ``keymaps`` (keymaps.py).
See ``examples/os31.yaml``.

``vamos``::

    vamos:
      enabled: true    # default: true when vamos is installed
      path: "C:"       # command search path (comma-separated Amiga paths)
      timeout: 600     # seconds per command
      args: []         # extra vamos arguments
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from . import parser as P
from .amigafs import VFS, AmigaFSError, build_vfs
from .answers import Answers
from .errors import ERR_DOS
from .interp import Interpreter, Result


def package_volumes(step: dict) -> list[dict]:
    """The package shorthands of a job or build step as volumes: ``url:`` (LHA
    archives, downloaded) and ``host:`` (host directories or files), each one or a
    list, a string or a mapping with volume options. ``icon:`` beside a single
    package is its installer icon."""
    out = []
    for key in ("url", "host"):
        items = step.get(key)
        if not items:
            continue
        items = [items] if isinstance(items, (str, dict)) else list(items)
        for item in items:
            vol = dict(item) if isinstance(item, dict) else {key: item}
            if key == "host":
                vol["package"] = True
            out.append(vol)
    if "icon" in step and len(out) == 1 and isinstance(step["icon"], str) and ":" not in step["icon"]:
        out[0].setdefault("icon", step["icon"])
    return out


@dataclass
class Job:
    config: dict
    base_dir: str

    def __post_init__(self):
        # a job fills in settings and volumes as it runs: never change the caller's data
        import copy

        self.config = copy.deepcopy(self.config)

    @classmethod
    def load(cls, path: str) -> "Job":
        from . import config

        return cls(config.load(path), os.path.dirname(os.path.abspath(path)))

    @property
    def warnings(self) -> list[str]:
        """Warnings found before the script runs (e.g. a flat archive's to:)."""
        if not hasattr(self, "_warnings"):
            self._warnings = []
        return self._warnings

    @property
    def settings(self) -> dict:
        return self.config.setdefault("settings", {})

    def installer_from_icon(self, vfs: VFS, icon: str) -> str:
        """The script an installer icon starts (its SCRIPT tooltype, or the icon's
        own name), with its tooltypes filling app-name and user-level."""
        from . import fetch
        from .builtins_core import pathonly, tackon
        from .icons import Icon

        if not icon.lower().endswith(".info"):
            icon += ".info"
        try:
            parsed = Icon.parse(vfs.read(icon))
        except (AmigaFSError, ValueError) as e:
            raise ValueError(f"installer icon {icon}: {getattr(e, 'msg', e)}") from None
        fetch.check_installer_icon(parsed, icon)
        tt = fetch._tooltypes(parsed)
        for key, value in fetch.settings_from_tooltypes(tt).items():
            self.settings.setdefault(key, value)
        self.settings["icon"] = icon
        return tackon(pathonly(icon), tt["SCRIPT"]) if tt.get("SCRIPT") else icon[:-5]

    def find_installer(self, vfs: VFS):
        """No settings: script. In order: the icon in settings: icon (an Amiga
        path, or a path inside the url:/host: package); the icon a url: volume names (icon:, a path inside the archive); the
        installer icon found in a downloaded archive. Other host directories are not
        searched: a shared downloads folder holds many packages."""
        from . import fetch
        from .amigafs.backend import HostDirBackend

        hosts = [b for b in vfs.backends() if isinstance(b, HostDirBackend) and getattr(b, "is_package", False)]
        if self.settings.get("icon"):
            icon = str(self.settings["icon"])
            if ":" not in icon:  # a path inside the package, as icon: beside url:/host: is
                if not hosts:
                    raise ValueError(f"settings: icon {icon!r} is a relative path, but the job has no url: or "
                                     f"host: package; give an Amiga path (Volume:Drawer/Install.info)")
                icon = f"{hosts[0].label}:{icon.lstrip('/')}"
            return self.installer_from_icon(vfs, icon)
        for b in hosts:
            if getattr(b, "installer_icon", None):
                return self.installer_from_icon(vfs, f"{b.label}:{b.installer_icon.lstrip('/')}")
        for b in hosts:
            hit = fetch.find_installer(b.path)
            if hit:
                return self.installer_from_icon(vfs, f"{b.label}:{hit[1]}")
        return None

    def package(self, vfs: VFS):
        """The package volume for to:/actions: (from: a volume name, else the first
        url: archive): (label, host directory or None)."""
        from .amigafs.backend import HostDirBackend

        if self.config.get("from"):
            b = vfs.find_backend(str(self.config["from"]))
            if b is None:
                raise ValueError(f"from: {self.config['from']}: no such volume")
            return b.label, getattr(b, "path", None)
        for b in vfs.backends():
            if isinstance(b, HostDirBackend) and getattr(b, "is_package", False):
                return b.label, b.path
        return None, None

    def actions_script(self, vfs: VFS):
        """to:/actions: as an Installer script, for packages without one."""
        from .actions import ActionError, build_script

        label, root = self.package(vfs)
        try:
            text = build_script(self.config, label, root, self.warnings)
        except ActionError as e:
            raise ValueError(f"actions: {e}") from None
        if label:
            self.settings.setdefault("cwd", f"{label}:")
            self.settings.setdefault("app-name", label)
        return P.parse(text), f"<to:/actions: for {label or 'the job'}>"

    def read_script(self, vfs: VFS, script: str | None) -> tuple[list, str]:
        if not script and not self.settings.get("script") and (self.config.get("actions") or self.config.get("to")):
            return self.actions_script(vfs)
        script = script or self.settings.get("script") or self.find_installer(vfs)
        if not script:
            raise ValueError("no script given (settings: script), no installer icon found in the url: archive, "
                             "and no to: or actions: to install it with")
        host = os.path.join(self.base_dir, os.path.expanduser(script))
        if os.path.isfile(host):
            with open(host, "rb") as f:
                return P.parse_bytes(f.read()), host
        if ":" not in script:  # a path inside the url:/host: package, as settings: icon is
            label, _ = self.package(vfs)
            if not label:
                raise ValueError(f"script {script}: no such host file, and the job has no url: or host: "
                                 f"package; give an Amiga path (Volume:Drawer/Install)")
            script = f"{label}:{script.lstrip('/')}"
        try:
            return P.parse_bytes(vfs.read(script)), script
        except AmigaFSError as e:
            raise ValueError(f"cannot read script {script}: {e.msg}") from None

    def make_runner(self):
        cfg = self.config.get("vamos", {})
        from .vamos import VamosRunner, find_vamos

        exe = cfg.get("exe") or find_vamos()
        if not cfg.get("enabled", exe is not None):
            return None
        if exe is None:
            raise ValueError("vamos: enabled but the vamos command was not found")
        return VamosRunner(exe, timeout=int(cfg.get("timeout", 600)), extra_args=cfg.get("args", []),
                           path=str(cfg.get("path", "C:")))

    def is_amiga_path(self, name: str) -> bool:
        """True for a script read from a volume ("Vol:dir/Install"), not a host file."""
        return ":" in name and not os.path.isfile(name)

    def apply_machine(self):
        """when:, {cpu} and CPU choices (machine.py), for the job's system:."""
        from . import machine
        from .kickstart import resolve

        m = machine.facts(resolve(self.config.get("system") or {}, self.base_dir), self.config.get("options"))
        self.config = machine.apply(self.config, m, "job")

    def run(self, script: str | None = None, **overrides) -> tuple[Interpreter, Result]:
        self.apply_machine()
        vols = package_volumes(self.config)
        for k in ("url", "host"):
            self.config.pop(k, None)
        self.config.setdefault("volume", []).extend(vols) if vols else None
        vfs = build_vfs(self.config, self.base_dir)
        start = {k: list(v) for k, v in vfs.assigns.items()}
        runner = None
        try:
            nodes, name = self.read_script(vfs, script)
            runner = self.make_runner()
            answers = Answers.from_dict(self.config)
            from .kickstart import resolve

            answers.system = resolve(answers.system, self.base_dir)  # system: rom:, known Kickstarts
            answers.settings["_command_rules"] = list(self.config.get("command", []))
            # @icon defaults to the script's own icon (SCRIPT.info), as when the
            # script is started from an icon next to it; settings: icon overrides
            # it (the 3.1/3.2 installers start from per-language icons)
            if not overrides.get("icon") and not answers.settings.get("icon") and self.is_amiga_path(name):
                answers.settings["icon"] = name + ".info"
            it = Interpreter(nodes, answers=answers, vfs=vfs, script_name=name, external_runner=runner, **overrides)
            for w in self.warnings:
                it.emit("warning", w)
            result = it.run()
            if result.status in ("ok", "exit") and "keymaps" in self.config:
                from .keymaps import apply_keymaps

                try:
                    apply_keymaps(it, self.config["keymaps"])
                except (AmigaFSError, ValueError) as e:
                    msg = getattr(e, "msg", str(e))
                    it.emit("error", f"keymaps: {msg}")
                    result = Result("error", f"keymaps: {msg}", ERR_DOS)
            self.carried_assigns = self._disk_assigns(vfs, start)
            return it, result
        finally:
            if runner is not None:
                runner.close()
            vfs.close()

    def _disk_assigns(self, vfs: VFS, start: dict) -> dict[str, list[str]]:
        """The assigns the job made (or was given in _carried_assigns and kept)
        that point into the disks it writes to (a build's target partitions): MUI:
        from Zune68's installer, AmiSSL:Libs added to LIBS:. A build keeps them for
        its later steps, as they would be until the Amiga is restarted (and after
        it, from the lines the installer added to S:User-Startup)."""
        given = {k.lower(): v for k, v in (self.config.get("_carried_assigns") or {}).items()}
        labels = set()
        for spec in self.config.get("volume", []):
            if spec.get("write") and "image" in spec and spec.get("device"):
                b = vfs.devices.get(str(spec["device"]).lower())
                if b is not None:
                    labels.add(b.label.lower())
        out = {}
        for key, targets in vfs.assigns.items():
            keep = [t for t in targets if t.split(":", 1)[0].lower() in labels
                    and (t not in start.get(key, []) or t in given.get(key, []))]
            if keep:
                out[vfs.assign_names.get(key, key)] = keep
        return out
