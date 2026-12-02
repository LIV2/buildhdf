"""Run external m68k AmigaDOS commands under vamos (amitools >= 0.10.0).

For each command the whole buildhdf name space is handed to vamos:

* writable images: buildhdf closes its handle (``suspend``), vamos opens the
  image itself, and buildhdf reopens it afterwards. The two never have the
  same image open at once, which would corrupt it.
* read-only images and host directories: vamos has no read-only volumes,
  so a temporary snapshot is mounted instead (made once per run). The
  originals can never be written.
* ``RAM:``: exported to a temporary host directory before the command and read
  back afterwards (protection bits and comments of RAM files are not kept).
* devices (``DH0:``) and assigns become vamos assigns.

The command's output is captured, and its return code becomes the vamos exit
status. Redirection was already parsed by :mod:`buildhdf.amigados`.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile

from .amigafs.adfs import AdfsBackend
from .amigafs.backend import HostDirBackend, RamBackend
from .amigados import RETURN_FAIL, CommandLine


def find_vamos() -> list[str] | None:
    """The command to start vamos: through buildhdf's launcher (which fixes
    known amitools 0.10.0 bugs in-process) when amitools is importable here."""
    try:
        import amitools.tools.vamos  # noqa: F401
        import machine68k  # noqa: F401

        return [sys.executable, "-m", "buildhdf.vamos_launcher"]
    except ImportError:
        pass
    exe = shutil.which("vamos")
    return [exe] if exe else None


def _quote(a: str) -> str:
    return '"' + a.replace("*", "**").replace('"', '*"').replace("\n", "*n") + '"'


def quote_arg(a: str) -> str:
    """Quote an argument for an AmigaDOS command line. KEY=value keeps the
    keyword outside the quotes (KEY="a b"): a quoted "KEY=value" would be a
    plain argument to ReadArgs (ERROR_TOO_MANY_ARGS)."""
    key, eq, value = a.partition("=")
    if eq and key and key.replace("_", "").isalnum():
        return f"{key}={_quote(value)}" if (value == "" or any(c in value for c in ' \t"*;<>')) else a
    if a == "" or any(c in a for c in ' \t"*;=<>'):
        return _quote(a)
    return a


class VamosRunner:
    def __init__(self, exe, timeout: int = 600, extra_args=(), path: str = "C:"):
        self.exe = [exe] if isinstance(exe, str) else list(exe)
        self.timeout = timeout
        self.extra_args = list(extra_args)
        self.path = path
        self.tmp = tempfile.mkdtemp(prefix="buildhdf-vamos-")
        self.snapshots: dict[int, str] = {}
        self.calls = 0

    def close(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ------------------------------------------------------------ volumes

    def _snapshot_image(self, b: AdfsBackend) -> str:
        if id(b) not in self.snapshots:
            dst = os.path.join(self.tmp, f"ro{len(self.snapshots)}_" + os.path.basename(b.image))
            shutil.copyfile(b.image, dst)
            self.snapshots[id(b)] = dst
        return self.snapshots[id(b)]

    def _snapshot_host(self, b: HostDirBackend) -> str:
        if id(b) not in self.snapshots:
            dst = os.path.join(self.tmp, f"ro{len(self.snapshots)}_dir")
            shutil.copytree(b.path, dst, symlinks=True)
            self.snapshots[id(b)] = dst
        return self.snapshots[id(b)]

    @staticmethod
    def _export_ram(ram: RamBackend, host: str):
        shutil.rmtree(host, ignore_errors=True)
        os.makedirs(host)

        def walk(node, path):
            for child in node.children.values():
                p = os.path.join(path, child.name)
                if child.is_dir:
                    os.mkdir(p)
                    walk(child, p)
                else:
                    with open(p, "wb") as f:
                        f.write(child.data)
                    os.utime(p, (child.date, child.date))

        walk(ram.root, host)

    @staticmethod
    def _import_ram(ram: RamBackend, host: str):
        from .amigafs.backend import _RamNode

        def build(node, path, old):
            node.children = {}
            for name in sorted(os.listdir(path)):
                p = os.path.join(path, name)
                prev = old.get(name.lower()) if old else None
                if os.path.isdir(p):
                    child = _RamNode(name, True, date=os.path.getmtime(p))
                    if prev and prev.is_dir:
                        child.protect, child.comment = prev.protect, prev.comment
                    build(child, p, prev.children if prev and prev.is_dir else None)
                else:
                    with open(p, "rb") as f:
                        data = f.read()
                    child = _RamNode(name, False, data, date=os.path.getmtime(p))
                    if prev and not prev.is_dir and prev.data == data:
                        child.protect, child.comment, child.date = prev.protect, prev.comment, prev.date
                node.children[name.lower()] = child

        build(ram.root, host, ram.root.children)

    # ------------------------------------------------------------ running

    def resolve_command(self, it, cl: CommandLine) -> str | None:
        cmd = cl.command
        if ":" in cmd or "/" in cmd:
            return cmd if it.vfs.exists(cmd, it.cwd) == 1 else None
        resident = it.residents.get(cl.name)
        if resident:
            return resident
        for d in [p for p in self.path.split(",") if p]:
            cand = d + cmd if d.endswith((":", "/")) else d + "/" + cmd
            try:
                if it.vfs.exists(cand, it.cwd) == 1:
                    return cand
            except Exception:
                continue
        if it.vfs.exists(cmd, it.cwd) == 1:
            return cmd
        return None

    @staticmethod
    def _volume_path(vfs, arg: str, label_of: dict) -> str:
        """Rewrite an argument that starts with an assign ("SYS:S/Startup-Sequence")
        to the volume path ("Workbench:S/Startup-Sequence"). vamos 0.10.0's
        MatchFirst returns a wrong parent lock for paths through assigns, so
        programs that use it (MMULib's Sed) cannot open the file. Other
        arguments (patterns, "{1}SYS:x") are left alone."""
        name, sep, rest = arg.partition(":")
        if not sep or not name or name.lower() not in vfs.assigns or any(c in name for c in " {}()#?|*\"'"):
            return arg
        try:
            loc = vfs.resolve_create(arg)
        except Exception:
            return arg
        label = label_of.get(id(loc.backend))
        if label is None:
            return arg
        existing = []
        for i in range(len(loc.parts)):
            e = loc.backend.stat(loc.parts[: i + 1])
            existing.append(e.name if e else loc.parts[i])
        return f"{label}:" + "/".join(existing)

    # ---------------------------------------------- global variables (ENV:)

    def _vars_handoff(self, it):
        """ENV: variables for the launcher (vamos keeps globals only in memory)."""
        import json

        values = {}

        def walk(path, prefix):
            try:
                entries = it.vfs.listdir(path)
            except Exception:
                return
            for e in entries:
                name = prefix + e.name
                if e.is_dir:
                    walk(path.rstrip("/") + ("/" if not path.endswith(":") else "") + e.name, name + "/")
                elif e.size < 64 * 1024:
                    try:
                        values[name] = it.vfs.read(path + ("" if path.endswith(":") else "/") + e.name).decode("latin-1")
                    except Exception:
                        pass

        walk("ENV:", "")
        vars_in = os.path.join(self.tmp, "vars-in.json")
        vars_out = os.path.join(self.tmp, "vars-out.json")
        with open(vars_in, "w", encoding="utf-8") as f:
            json.dump(values, f)
        if os.path.exists(vars_out):
            os.remove(vars_out)
        env = dict(os.environ, BUILDHDF_VARS_IN=vars_in, BUILDHDF_VARS_OUT=vars_out)
        return env, vars_out

    @staticmethod
    def _apply_vars(it, vars_out):
        """Write the program's SetVar/DeleteVar of global variables to ENV:
        (and ENVARC: for GVF_SAVE_VAR)."""
        import json

        if not os.path.exists(vars_out):
            return
        with open(vars_out, encoding="utf-8") as f:
            changes = json.load(f)
        for name, (value, saved) in changes.items():
            for root in ["ENV:"] + (["ENVARC:"] if saved else []):
                path = root + name
                try:
                    if value is None:
                        if it.vfs.exists(path):
                            it.vfs.delete(path)
                    else:
                        if "/" in name:
                            it.vfs.mkdir(root + name.rsplit("/", 1)[0], parents=True)
                        it.vfs.write(path, value.encode("latin-1"))
                except Exception as e:
                    it.emit("warning", f"variable {path}: {e}")
            it.emit("vamos-var", f"{name} = {value!r}" + (" (saved)" if saved else ""))

    def __call__(self, it, cl: CommandLine, line: str, data_in: bytes | None):
        vfs = it.vfs
        command = self.resolve_command(it, cl)
        if command is None:
            it.emit("warning", f"{cl.command}: unknown command")
            return RETURN_FAIL, f"{cl.command}: Unknown command\n".encode()
        # vamos needs its auto "root" volume to set up the current directory;
        # its own "ram" volume is replaced by buildhdf's RAM: below
        args = self.exe + ["-S", "-q", "--display-backend", "null", "-A", "off", "--auto-volumes", "root"]
        # the CPU of the machine being installed for (system: cpu); vamos knows
        # three, and programs built for 68020+ stop with an alert on a 68000
        cpu = str(it.system.get("cpu", "68020"))
        args += ["-C", {"68000": "68000", "68010": "68000", "68020": "68020", "68030": "68020"}.get(cpu, "68040")]
        suspended = []
        ram_host = None
        ram = None
        # the volume names vamos will see, and the command line rewritten with
        # them, worked out while every backend is still open
        visible = {id(b): ("RAM" if isinstance(b, RamBackend) else b.label)
                   for b in vfs.backends() if isinstance(b, (RamBackend, AdfsBackend, HostDirBackend))}
        cmdline = " ".join([quote_arg(self._volume_path(vfs, command, visible))]
                           + [quote_arg(self._volume_path(vfs, a, visible)) for a in cl.args])
        cwd = ""
        if it.cwd:
            try:
                loc = vfs.resolve(it.cwd)
                if id(loc.backend) in visible:
                    cwd = f"{visible[id(loc.backend)]}:" + "/".join(loc.backend.real_parts(loc.parts))
            except Exception:
                cwd = ""
        label_of = {}
        for b in vfs.backends():
            label = b.label
            if isinstance(b, RamBackend):
                ram, ram_host = b, os.path.join(self.tmp, "ram")
                self._export_ram(b, ram_host)
                label = "RAM"
                args += ["-V", f"RAM:{ram_host}"]
            elif isinstance(b, AdfsBackend):
                if b.read_only:
                    src = self._snapshot_image(b)
                else:
                    b.flush()
                    b.suspend()
                    suspended.append(b)
                    src = b.image
                spec = f"{label}:{src}" + (f"?part={b.part}" if b.part is not None else "")
                args += ["-V", spec]
            elif isinstance(b, HostDirBackend):
                src = self._snapshot_host(b) if b.read_only else b.path
                args += ["-V", f"{label}:{src}"]
            else:
                continue
            label_of[id(b)] = label
        for b in vfs.backends():
            dev = vfs.device_of(b)
            if dev and id(b) in label_of and dev.lower() != label_of[id(b)].lower():
                args += ["-a", f"{dev}:{label_of[id(b)]}:"]
        passed_assigns = set()
        for key, targets in vfs.assigns.items():
            name = vfs.assign_names.get(key, key)
            # targets are stored expanded ("Label:path"); RAM's label differs in vamos
            t = targets[0]
            vol, _, rest = t.partition(":")
            target_backend = vfs.volumes.get(vol.lower())
            if target_backend is None or id(target_backend) not in label_of:
                continue  # e.g. an assign into an ISO volume, which vamos cannot see
            if target_backend is ram:
                t = "RAM:" + rest
            args += ["-a", f"{name}:{t}"]
            passed_assigns.add(key)
        if "c" not in passed_assigns:
            # vamos's default command path is C:, which must exist; commands are
            # resolved to full paths above, so an empty stand-in is enough
            args += ["-a", "C:RAM:"]
        if cwd:
            args += ["--cwd", cwd]
        # only search-path entries vamos can resolve (e.g. not C: on an ISO)
        usable = []
        for d in [p for p in self.path.split(",") if p]:
            vol = d.split(":", 1)[0]
            b = vfs.find_backend(vol) if vol else None
            if b is not None and id(b) in label_of:
                usable.append(d)
            elif vol.lower() in vfs.assigns:
                t = vfs.assigns[vol.lower()][0].split(":", 1)[0]
                tb = vfs.volumes.get(t.lower())
                if tb is not None and id(tb) in label_of:
                    usable.append(d)
        if usable:
            args += ["-p", ",".join(usable)]
        args += self.extra_args
        args += ["-R", "--", cmdline]
        self.calls += 1
        env, vars_out = self._vars_handoff(it)
        try:
            proc = subprocess.run(args, input=data_in or b"", capture_output=True, timeout=self.timeout, env=env)
            rc, out = proc.returncode, proc.stdout
            err = proc.stderr.decode("latin-1", "replace").strip()
            if "Traceback (most recent call last)" in err:
                it.emit("warning", f"vamos crashed running '{line.strip()}': {err.splitlines()[-1]}")
                rc = RETURN_FAIL
            elif err:
                it.emit("vamos", err[-2000:])
        except subprocess.TimeoutExpired:
            it.emit("warning", f"vamos: '{line.strip()}' timed out after {self.timeout}s")
            rc, out = RETURN_FAIL, b""
        finally:
            for b in suspended:
                b.resume()
            if ram is not None:
                self._import_ram(ram, ram_host)
            self._apply_vars(it, vars_out)
        it.emit("vamos-run", f"{cmdline} -> {rc}")
        return rc, out
