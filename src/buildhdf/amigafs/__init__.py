"""Virtual Amiga filesystem: volumes on images, host directories and RAM."""

from .backend import AmigaFSError, Backend, Entry, HostDirBackend, RamBackend
from .vfs import VFS, Location

__all__ = ["AmigaFSError", "Backend", "Entry", "HostDirBackend", "RamBackend", "VFS", "Location", "build_vfs"]

# Standard assigns of a booted system, made when the directory exists on SYS:
STANDARD_ASSIGNS = {
    "C": "C",
    "S": "S",
    "L": "L",
    "LIBS": "Libs",
    "DEVS": "Devs",
    "FONTS": "Fonts",
    "LOCALE": "Locale",
    "KEYMAPS": "Devs/Keymaps",
    "PRINTERS": "Devs/Printers",
    "REXX": "S",
    "HELP": "Locale/Help",
    "ENVARC": "Prefs/Env-Archive",
}


def build_vfs(config: dict, base_dir: str = ".") -> VFS:
    """Build the name space from the ``volume:``, ``settings:`` and
    ``assigns:`` sections of a job file.

    ``volume:`` entries: ``image`` (.adf/.hdf, optional ``part``), ``iso``
    (an ISO 9660 CD image, read-only), ``host`` (a directory, or a file: a volume
    holding just that file; ``package: true`` makes it the job's package, like a
    url: archive, with an optional installer ``icon``) or ``url`` (an LHA or
    zip archive, downloaded and extracted: see fetch.py; or an Amiga path to an
    archive on a volume listed earlier, e.g. "Roadshow:Roadshow-1.15.lha"; optional ``sha256``,
    ``cache: false``, ``icon`` = the installer icon's path inside the archive; the
    volume name defaults to the archive's name), plus optional
    ``name`` (default: the volume label), ``device`` (e.g. "DH0") and ``write``
    (default false). ``image`` can also be an Amiga path on a volume listed
    earlier, e.g. "AmigaOS3.2CD:ADF/Install3.2.adf". Such an image is copied to a
    temporary file first, so it is never written back.
    """
    import os

    from .adfs import AdfsBackend

    vfs = VFS()
    for i, spec in enumerate(config.get("volume", [])):
        write = bool(spec.get("write", False))
        if "url" in spec:
            from .. import fetch

            url = str(spec["url"])
            if (not fetch.is_url(url) and ":" in url and not os.path.isabs(url)
                    and not os.path.isfile(os.path.join(base_dir, os.path.expanduser(url)))):
                # an archive on a volume listed earlier ("Roadshow:Roadshow-1.15.lha",
                # inside the archive a product comes in): copied out first
                host = vfs.host_image(url, base_dir=base_dir)
                archive = fetch.archive(host, base_dir, sha256=spec.get("sha256"))
                stem = os.path.splitext(url.replace(":", "/").rsplit("/", 1)[-1])[0]
            else:
                archive = fetch.archive(url, base_dir, use_cache=spec.get("cache", True), sha256=spec.get("sha256"))
                stem = os.path.splitext(fetch.display_name(archive))[0]  # without the cache key
            dest = os.path.join(vfs.tempdir(), f"url{i}")
            fetch.extract(archive, dest)
            backend = HostDirBackend(dest, label=spec.get("name") or stem, read_only=True)
            backend.source_url = spec["url"]
            backend.is_package = True
            backend.installer_icon = spec.get("icon")  # path inside the archive, optional
        elif "iso" in spec:
            from .iso import IsoBackend

            backend = IsoBackend(os.path.join(base_dir, os.path.expanduser(spec["iso"])))
        elif "image" in spec:
            path = vfs.host_image(spec["image"], base_dir=base_dir)
            backend = AdfsBackend(path, part=spec.get("part"), read_only=not write)
            host = os.path.join(base_dir, os.path.expanduser(str(spec["image"])))
            # the image file as DAControl INFO shows it: an Amiga path stays one
            backend.source = os.path.abspath(host) if os.path.exists(host) else str(spec["image"])
        elif "host" in spec:
            path = os.path.join(base_dir, os.path.expanduser(str(spec["host"])))
            if os.path.isfile(path):  # a single host file: a volume holding just it
                import shutil

                dest = os.path.join(vfs.tempdir(), f"host{i}")
                os.makedirs(dest)
                shutil.copy2(path, dest)
                backend = HostDirBackend(dest, label=spec.get("name") or os.path.basename(path).split(".")[0],
                                         read_only=True)
            else:
                backend = HostDirBackend(path, label=spec.get("name"), read_only=not write)
            if spec.get("package"):  # the step's host: package (like a url: archive)
                backend.is_package = True
                backend.installer_icon = spec.get("icon")
        else:
            raise ValueError(f"volume #{i + 1}: needs 'image' or 'host'")
        if spec.get("name"):
            backend.label = spec["name"]
        vfs.mount(backend, spec.get("device"))

    settings = config.get("settings", {})
    ram = RamBackend()
    vfs.mount(ram, "RAM")
    ram.mkdir(["ENV"])
    ram.mkdir(["T"])
    ram.mkdir(["Clipboards"])
    vfs.assign("ENV", "RAM:ENV")
    vfs.assign("T", "RAM:T")
    vfs.assign("CLIPS", "RAM:Clipboards")

    sys_path = settings.get("sys")
    if sys_path:
        vfs.assign("SYS", sys_path)
        for name, sub in STANDARD_ASSIGNS.items():
            if vfs.exists(f"SYS:{sub}") == 2:
                vfs.assign(name, f"SYS:{sub}")

    for name, target in config.get("assigns", {}).items():
        vfs.assign(name, target)
    if sys_path:
        startup_assigns(vfs)
    # a build's earlier steps' assigns (Build: the job's carried_assigns), as in one
    # session on the Amiga: added to what is assigned already, never replacing it
    for name, targets in (config.get("_carried_assigns") or {}).items():
        have = vfs.assigns.get(name.lower(), [])
        new = [t for t in targets if t not in have and vfs.is_mounted(t.split(":", 1)[0])]
        if new:
            vfs.assign(name, new, add=True)
    return vfs


_ASSIGN_SWITCHES = {"ADD", "DEFER", "PATH", "REMOVE", "EXISTS", "DISMOUNT", "LIST", "VOLS", "DIRS", "DEVICES"}


def startup_assigns(vfs: VFS):
    """The system booted from SYS: has the assigns of its S:User-Startup: MUI: from
    a MUI on a base: image, AmiSSL: from AmiSSL's installer. Each plain ``Assign
    NAME: TARGET [ADD]`` line whose targets exist is made, in order (one inside an
    If EXISTS block too); it never replaces an assign that is there already, or
    hides a volume."""
    from ..amigados import tokenize

    try:
        text = vfs.read("S:User-Startup").decode("latin-1")
    except AmigaFSError:
        return
    for line in text.splitlines():
        words = [w for w, _ in tokenize(line)]
        if len(words) < 3 or words[0].lower() not in ("assign", "c:assign") or not words[1].endswith(":"):
            continue
        switches = {w.upper() for w in words[2:]} & _ASSIGN_SWITCHES
        if switches - {"ADD", "DEFER", "PATH"}:
            continue
        name = words[1][:-1]
        if name.lower() in vfs.volumes or name.lower() in vfs.devices:
            continue  # a volume's name: not shadowed by an assign
        have = vfs.assigns.get(name.lower())
        if have is not None and "ADD" not in switches:
            continue
        new = []
        for target in (w for w in words[2:] if w.upper() not in _ASSIGN_SWITCHES):
            try:
                if vfs.exists(target) == 2:
                    path = vfs.expand(target)
                    if path not in (have or []) and path not in new:
                        new.append(path)
            except AmigaFSError:
                pass
        if new:
            vfs.assign(name, new, add=True)
