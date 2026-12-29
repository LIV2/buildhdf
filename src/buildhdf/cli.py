"""Command-line interface."""

from __future__ import annotations

import argparse
import os
import logging
import sys

from .amigafs import AmigaFSError
from .errors import ParseError
from .interp import Interpreter, load_script
from .job import Job


def _cmd_parse(args) -> int:
    nodes = load_script(args.script)
    it = Interpreter(nodes)
    print(f"{args.script}: {len(nodes)} top-level statements, {len(it.procs)} procedures")
    for name, proc in sorted(it.procs.items()):
        print(f"  procedure {name} {' '.join(proc.params)}".rstrip())
    return 0


def _print_events(it, kinds):
    for kind, text in it.events:
        if kinds is None or kind in kinds:
            print(f"[{kind}] {text}")


def _cmd_run(args) -> int:
    if args.config:
        job = Job.load(args.config)
    else:
        if not args.script:
            print("buildhdf run: give a script or --config", file=sys.stderr)
            return 2
        job = Job({}, ".")
    overrides = {}
    if args.user_level is not None:
        overrides["user_level"] = args.user_level
    if args.pretend:
        overrides["pretend"] = True
    if args.language:
        overrides["language"] = args.language
    if args.strict:
        overrides["strict"] = True
    if args.icon:
        overrides["icon"] = args.icon
    it, result = job.run(args.script, **overrides)

    if args.list_questions:
        for q in it.questions:
            shown = "" if q.shown else " (not shown)"
            print(f"line {q.line}: {q.function}{shown}")
            print(f"  prompt : {q.prompt.strip()!r}")
            if q.choices:
                print(f"  choices: {q.choices}")
            print(f"  default: {q.default!r}  answer: {q.answer!r} [{q.source}]")
    if args.log:
        _print_events(it, None)
    else:
        _print_events(it, {"error", "warning", "skipped", "message", "exit"})
    print(f"result: {result.status}" + (f" - {result.message}" if result.message else ""))
    return 0 if result.status in ("ok", "exit") else 1


def _read_script_bytes(args) -> bytes:
    """A host file, or a path inside an image with --image (ADF/HDF/ISO)."""
    if not args.image:
        with open(args.script, "rb") as f:
            return f.read()
    from .amigafs.vfs import split_parts

    if args.image.lower().endswith(".iso"):
        from .amigafs.iso import IsoBackend

        b = IsoBackend(args.image)
    else:
        from .amigafs.adfs import AdfsBackend

        b = AdfsBackend(args.image, part=args.part)
    try:
        path = args.script.split(":", 1)[1] if ":" in args.script else args.script
        return b.read(split_parts(path))
    finally:
        b.close()


def _script_from_url(args) -> bytes:
    """Download and extract an archive, and read its installer script."""
    import tempfile

    from . import fetch

    archive = fetch.archive(args.url)  # a URL, or a local archive
    with tempfile.TemporaryDirectory(prefix="buildhdf-") as tmp:
        fetch.extract(archive, tmp, log=lambda m: print(m, file=sys.stderr))
        if args.script:
            path = os.path.join(tmp, args.script.split(":", 1)[-1])
        elif args.icon:
            from .icons import Icon

            icon = args.icon if args.icon.lower().endswith(".info") else args.icon + ".info"
            parsed = Icon.parse(open(os.path.join(tmp, icon), "rb").read())
            fetch.check_installer_icon(parsed, icon)
            tt = fetch._tooltypes(parsed)
            path = os.path.join(tmp, os.path.dirname(icon), tt.get("SCRIPT") or os.path.basename(icon)[:-5])
            if not os.path.isfile(path):
                raise ValueError(f"installer icon {icon}: its script {os.path.relpath(path, tmp)} is not in "
                                 f"the archive (default tool {parsed.default_tool}); give the script's path")
            print(f"# {args.url}: installer {os.path.relpath(path, tmp)} (icon {icon})", file=sys.stderr)
        else:
            hit = fetch.find_installer(tmp)
            if not hit:
                raise ValueError(f"{args.url}: no installer icon found; give the script's path in the archive")
            path = os.path.join(tmp, hit[0])
            print(f"# {args.url}: installer {hit[0]} (icon {hit[1]})", file=sys.stderr)
        with open(path, "rb") as f:
            return f.read()


def _cmd_questions(args) -> int:
    from .parser import parse_bytes
    from .questions import format_text, format_yaml, scan

    if not args.script and not args.url:
        print("buildhdf questions: give a script or --url", file=sys.stderr)
        return 2
    data = _script_from_url(args) if args.url else _read_script_bytes(args)
    questions = scan(parse_bytes(data), language=args.language)
    if args.yaml:
        print(format_yaml(questions), end="")
    else:
        print(format_text(questions), end="")
        print(f"{len(questions)} questions (static scan: what the script can ask; "
              "a run asks those on the path it takes)")
    return 0


def _cmd_build(args) -> int:
    from .build import OK_STATUSES, Build

    build = Build.load(args.build)
    results = build.run(step_cache=not args.no_cache, from_step=args.from_step,
                        update_check=not args.no_update_check)
    if args.log:
        for r in results:
            print(f"===== {r.name}")
            for kind, text in r.events:
                print(f"[{kind}] {text}")
    failed = [r for r in results if r.status not in OK_STATUSES]
    skipped = sum(r.status == "skipped" for r in results)
    cached = sum(r.cached for r in results)
    done = len(results) - len(failed) - skipped
    print(f"build: {done}/{len(build.config.get('step', []))} steps completed"
          + (f" ({cached} from the step cache)" if cached else "")
          + (f", {skipped} skipped (not for this machine)" if skipped else "")
          + (f", failed: {failed[0].name}: {failed[0].message}" if failed else ""))
    return 1 if failed or len(results) < len(build.config.get("step", [])) else 0


def _size(n: int) -> str:
    for unit in ("bytes", "KiB", "MiB", "GiB"):
        if n < 1024 or unit == "GiB":
            return f"{n} {unit}" if unit == "bytes" else f"{n:.1f} {unit}"
        n /= 1024
    return str(n)


def _cmd_cache(args) -> int:
    from . import stepcache

    if args.action == "clean":
        stepcache.clean()
        print(f"emptied the step cache ({stepcache.cache_root()})")
        return 0
    cache = stepcache.StepCache("")
    entries = cache.entries()
    print(f"step cache: {stepcache.cache_root()}")
    print(f"  {len(entries)} images, {_size(sum(entries.values()))} "
          f"(limit {os.environ.get('BUILDHDF_STEP_CACHE_MAX') or stepcache.DEFAULT_MAX}, BUILDHDF_STEP_CACHE_MAX)")
    for build, chain in cache.builds():
        print(f"  {build}: {len(chain)} steps, {_size(sum(entries.get(k, 0) for k in chain))}")
    return 0


def _cmd_check(args) -> int:
    from .check import check_build

    rep = check_build(args.build, offline=args.offline)
    for line in rep.lines:
        print(line)
    for kind, items in (("problems", rep.problems), ("warnings", rep.warnings)):
        if items:
            print(f"{kind}:")
            for item in items:
                print(f"  {item}")
    print(f"check: {len(rep.problems)} problem{'s' * (len(rep.problems) != 1)}, "
          f"{len(rep.warnings)} warning{'s' * (len(rep.warnings) != 1)}")
    return 1 if rep.problems else 0


def _cmd_options(args) -> int:
    from .check import load_for_options, options_text, options_yaml

    if not args.files:
        print("buildhdf options: give a build file or include names", file=sys.stderr)
        return 2
    b = load_for_options(args.files)
    print(options_yaml(b) if args.yaml else options_text(b), end="")
    return 0


def _cmd_includes(args) -> int:
    from .search import list_includes

    build_dir = os.path.dirname(os.path.abspath(args.build)) if args.build else None
    rows = list_includes(build_dir)
    width = max((len(name) for name, _, _ in rows), default=0)
    for name, path, summary in rows:
        print(f"{name:<{width}}  {path if args.paths else summary}")
    return 0


def _cmd_ls(args) -> int:
    from .image import Image, entry_line, partition_lines, walk

    with Image(args.image) as img:
        if not args.path:
            print("\n".join(partition_lines(img)))
            return 0
        for n, path in enumerate(args.path):
            vol, parts, e = img.stat(path)
            if not e.is_dir:
                print(entry_line(e, f"{vol.name}:{'/'.join(parts)}", args.long))
                continue
            if len(args.path) > 1:
                print(("\n" if n else "") + f"{vol.name}:{'/'.join(parts)}:")
            b = img.backend(vol)
            if args.recursive:
                for p, sub in walk(b, parts):
                    print(entry_line(sub, "/".join(p[len(parts):]), args.long))
            else:
                for sub in sorted(b.listdir(parts), key=lambda x: x.name.lower()):
                    print(entry_line(sub, sub.name, args.long))
    return 0


def _cmd_cat(args) -> int:
    from .image import Image

    with Image(args.image) as img:
        for path in args.path:
            vol, parts, _ = img.stat(path)
            sys.stdout.buffer.write(img.backend(vol).read(parts))
    sys.stdout.flush()
    return 0


def _cmd_screenmodes(args) -> int:
    from .amigafs import AmigaFSError
    from .image import Image
    from .screenmode import ScreenModeError, mode_lines, parse_formats

    settings = None
    with Image(args.image) as img:
        try:
            vol, parts, _ = img.stat(args.settings)
            settings = img.backend(vol).read(parts)
        except AmigaFSError:
            print(f"(no {args.settings}: the native modes only)", file=sys.stderr)
    try:
        print("\n".join(mode_lines(settings, parse_formats(args.formats))))
    except ScreenModeError as e:
        print(f"screenmodes: {e}", file=sys.stderr)
        return 1
    return 0


def _cmd_get(args) -> int:
    from .image import Image, walk

    with Image(args.image) as img:
        vol, parts, e = img.stat(args.path)
        b = img.backend(vol)
        name = parts[-1] if parts else (vol.label or vol.name)
        dest = args.dest
        if os.path.isdir(dest):
            dest = os.path.join(dest, name)
        if not e.is_dir:
            with open(dest, "wb") as f:
                f.write(b.read(parts))
            os.utime(dest, (e.date, e.date))
            return 0
        if not args.recursive:
            print(f"buildhdf get: {vol.name}:{'/'.join(parts)} is a drawer (use -R to copy it)", file=sys.stderr)
            return 2
        os.makedirs(dest, exist_ok=True)
        drawers = [(dest, e)]
        for p, sub in walk(b, parts):
            host = os.path.join(dest, *p[len(parts):])
            if sub.is_dir:
                os.makedirs(host, exist_ok=True)
                drawers.append((host, sub))
            else:
                with open(host, "wb") as f:
                    f.write(b.read(p))
                os.utime(host, (sub.date, sub.date))
        for host, sub in reversed(drawers):  # after their contents, which change them
            if sub.date:
                os.utime(host, (sub.date, sub.date))
    return 0


def _cmd_diff(args) -> int:
    from .image import Image, diff

    with Image(args.a) as a, Image(args.b) as b:
        lines = diff(a, b, dates=args.dates, text=args.text)
    if lines:
        print("\n".join(lines))
    return 1 if lines else 0


def _cmd_manifest(args) -> int:
    from .image import Image, version_lines, versions

    with Image(args.image) as img:
        found = versions(img)
    if found:
        print("\n".join(version_lines(found)))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="buildhdf", description="Run Amiga Installer scripts")
    ap.add_argument("-v", "--verbose", action="store_true", help="log every event while running")
    sub = ap.add_subparsers(dest="command", required=True)

    p = sub.add_parser("parse", help="syntax-check a script")
    p.add_argument("script")
    p.set_defaults(fn=_cmd_parse)

    r = sub.add_parser("run", help="run a script")
    r.add_argument("script", nargs="?", help="host file or Amiga path (default: settings: script)")
    r.add_argument("-c", "--config", "--answers", dest="config", help="YAML job file (volumes, settings, answers)")
    r.add_argument("--user-level", type=int, choices=[0, 1, 2])
    r.add_argument("--language")
    r.add_argument("--icon", help="value for @icon")
    r.add_argument("--pretend", action="store_true", help="dry run: change nothing")
    r.add_argument("--strict", action="store_true", help="strict error checking")
    r.add_argument("--list-questions", action="store_true", help="print every question asked")
    r.add_argument("--log", action="store_true", help="print the full event log")
    r.set_defaults(fn=_cmd_run)

    q = sub.add_parser("questions", help="list every question a script can ask, without running it")
    q.add_argument("script", nargs="?", help="script file, or a path inside --image or --url")
    q.add_argument("--url", help="download and extract this LHA or zip archive and use its installer")
    q.add_argument("--icon", help="with --url: the installer icon's path inside the archive")
    q.add_argument("--image", help="read the script from this .adf/.hdf/.iso")
    q.add_argument("--part", help="partition of an RDB --image (e.g. DH0)")
    q.add_argument("--language", default="english", help="the @language whose strings to use (default english)")
    q.add_argument("--yaml", action="store_true", help="print an answer: list with the defaults, for a job file")
    q.set_defaults(fn=_cmd_questions)

    b = sub.add_parser("build", help="create a hardfile and run several install jobs on it")
    b.add_argument("build", help="YAML build file (target, system, step)")
    b.add_argument("--log", action="store_true", help="print every step's event log")
    b.add_argument("--no-cache", action="store_true",
                   help="run every step, without the step cache (the image after each step, for rebuilds)")
    b.add_argument("--from-step", type=int, metavar="N",
                   help="run the steps from step N (counted from 1) again, even if they are in the step cache")
    b.add_argument("--no-update-check", action="store_true",
                   help="use downloads already in the download cache without asking their servers for a "
                        "newer file (a cached step is used as it is; only missing downloads are fetched)")
    b.set_defaults(fn=_cmd_build)

    c = sub.add_parser("cache", help="show the step cache's size, or empty it")
    c.add_argument("action", nargs="?", choices=["show", "clean"], default="show")
    c.set_defaults(fn=_cmd_cache)

    ck = sub.add_parser("check", help="what a build would do, and what would stop it, without writing anything")
    ck.add_argument("build", help="YAML build file")
    ck.add_argument("--offline", action="store_true", help="don't try the URLs; list those not in the download cache")
    ck.set_defaults(fn=_cmd_check)

    o = sub.add_parser("options", help="the options a build's includes offer, with defaults, choices and help")
    o.add_argument("files", nargs="*", metavar="BUILD|INCLUDE", help="a build file, and/or include names (os323 ...)")
    o.add_argument("--yaml", action="store_true", help="print the commented options: block for a build file")
    o.set_defaults(fn=_cmd_options)

    i = sub.add_parser("includes", help="list the include files a build can use, with what each is for")
    i.add_argument("build", nargs="?", help="a build file: its folder's includes too")
    i.add_argument("--paths", action="store_true", help="print each file's path instead")
    i.set_defaults(fn=_cmd_includes)

    ls = sub.add_parser("ls", help="list the partitions of an image, or the files at Amiga paths in it")
    ls.add_argument("image", help=".hdf, .adf or .iso")
    ls.add_argument("path", nargs="*", help="DH0:C, Workbench:S/Startup-Sequence, ... (none: the partitions)")
    ls.add_argument("-l", "--long", action="store_true", help="protection bits, size and date")
    ls.add_argument("-R", "--recursive", action="store_true", help="drawers' contents too")
    ls.set_defaults(fn=_cmd_ls)

    c = sub.add_parser("cat", help="print files from an image")
    c.add_argument("image", help=".hdf, .adf or .iso")
    c.add_argument("path", nargs="+", help="DH0:S/Startup-Sequence, ...")
    c.set_defaults(fn=_cmd_cat)

    sm = sub.add_parser("screenmodes", help="the screen modes screenmode: takes, from an image's Picasso96 settings")
    sm.add_argument("image", help=".hdf or .adf")
    sm.add_argument("--settings", default="Devs/Picasso96Settings",
                    help="the settings file (default: Devs/Picasso96Settings on the first volume)")
    sm.add_argument("--formats", default="",
                    help="the card's pixel formats, for the IDs: 16=R5G6B5,32=B8G8R8A8 (as screenmode-formats)")
    sm.set_defaults(fn=_cmd_screenmodes)

    g = sub.add_parser("get", help="copy a file or drawer out of an image")
    g.add_argument("image", help=".hdf, .adf or .iso")
    g.add_argument("path", help="DH0:Prefs/Env-Archive, ...")
    g.add_argument("dest", nargs="?", default=".", help="host file or folder (default: the current folder)")
    g.add_argument("-R", "--recursive", action="store_true", help="copy a drawer with everything in it")
    g.set_defaults(fn=_cmd_get)

    d = sub.add_parser("diff", help="compare the files of two images (exit status 1 when they differ)")
    d.add_argument("a", help="the first .hdf, .adf or .iso")
    d.add_argument("b", help="the second")
    d.add_argument("--dates", action="store_true", help="report files whose dates differ too")
    d.add_argument("--text", action="store_true", help="show the changes in text files (S:Startup-Sequence ...)")
    d.set_defaults(fn=_cmd_diff)

    m = sub.add_parser("manifest", help="list the versions of the commands, libraries, devices, handlers, "
                                        "datatypes and classes on an image")
    m.add_argument("image", help=".hdf, .adf or .iso")
    m.set_defaults(fn=_cmd_manifest)

    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING, format="%(message)s")
    try:
        return args.fn(args)
    except ParseError as e:
        print(f"parse error: {e}", file=sys.stderr)
        return 2
    except (OSError, ValueError, RuntimeError, AmigaFSError) as e:
        print(f"buildhdf: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
