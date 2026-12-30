"""url: volumes: download (served locally), LHA and zip extraction, installer detection."""

import functools
import http.server
import io
import os
import shutil
import struct
import sys
import threading
import time
import zipfile
from pathlib import Path

import pytest

from buildhdf import fetch

DOWNLOADS = Path(__file__).resolve().parent.parent / "downloads"


def need(name):
    p = DOWNLOADS / name
    if not p.exists():
        pytest.skip(f"{p} not found")
    return p


def _crc16(data: bytes) -> int:
    crc = 0
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def lha_archive(files) -> bytes:
    """An LHA archive of stored (-lh0-) files, [(name, bytes)], with level-1 Amiga
    headers and the names in Latin-1, as Amiga LhA writes them."""
    out = b""
    for name, data in files:
        name = name.encode("latin-1")
        body = (b"-lh0-" + struct.pack("<IIIBBB", len(data), len(data), 0x00210000, 0x20, 1, len(name))
                + name + struct.pack("<H", _crc16(data)) + b"A" + b"\0\0")
        out += bytes([len(body), sum(body) & 0xFF]) + body + data
    return out + b"\0"


class _RawName(zipfile.ZipInfo):
    """A name written as it is given, as bytes, without the UTF-8 flag (zipfile
    itself writes every non-ASCII name as flagged UTF-8)."""

    raw = b""

    def _encodeFilenameFlags(self):
        return self.raw, self.flag_bits & ~0x800  # Python 3.15 sets it before writing


def zip_archive(files, encoding="latin-1", create_system=1) -> bytes:
    """A zip archive of [(name, bytes)]; a name ending in / is a drawer. Names are
    encoded with ``encoding`` and not flagged as UTF-8, as Amiga zip writes them
    (Latin-1, made on an Amiga: ``create_system`` 1); encoding None lets zipfile
    flag them as UTF-8."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files:
            if encoding is None:
                info = zipfile.ZipInfo(name, date_time=(1996, 5, 4, 12, 30, 0))
            else:
                info = _RawName(name, date_time=(1996, 5, 4, 12, 30, 0))
                info.raw = name.encode(encoding)
            info.create_system = create_system
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, data)
    return buf.getvalue()


@pytest.fixture
def server(tmp_path):
    """Serve tmp_path/www over HTTP; the cache goes to tmp_path/cache."""
    www = tmp_path / "www"
    www.mkdir()
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(www))
    handler.log_message = lambda *a, **k: None
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    old = os.environ.get("XDG_CACHE_HOME")
    os.environ["XDG_CACHE_HOME"] = str(tmp_path / "cache")
    try:
        yield www, f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()
        if old is None:
            os.environ.pop("XDG_CACHE_HOME", None)
        else:
            os.environ["XDG_CACHE_HOME"] = old


def test_download_cache_and_html_rejection(server, tmp_path):
    www, base = server
    shutil.copy(need("xSysInfo.lha"), www / "xSysInfo.lha")
    (www / "error.lha").write_text("<!DOCTYPE html><html><title>503 Backend fetch failed</title></html>")
    path = fetch.download(f"{base}/xSysInfo.lha")
    assert os.path.getsize(path) == os.path.getsize(www / "xSysInfo.lha")
    (www / "xSysInfo.lha").unlink()
    assert fetch.download(f"{base}/xSysInfo.lha") == path  # from the cache
    with pytest.raises(fetch.FetchError, match="web page"):
        fetch.download(f"{base}/error.lha")
    with pytest.raises(fetch.FetchError, match="SHA-256"):
        fetch.download(f"{base}/xSysInfo.lha", sha256="00" * 32)


def _program(text: bytes) -> bytes:
    return b"\0\0\x03\xf3" + text  # enough of a hunk file for fetch


def test_download_is_checked_once_per_run(server, tmp_path):
    """A cached download is checked with the server once per run: an unchanged file
    (304) is kept, a newer one replaces it; in one run the URL is asked once."""
    www, base = server
    codes = []
    orig = http.server.SimpleHTTPRequestHandler.send_response
    http.server.SimpleHTTPRequestHandler.send_response = lambda self, code, *a: (codes.append(code), orig(self, code, *a))[1]
    try:
        tool = www / "tool"
        tool.write_bytes(_program(b"v1"))
        os.utime(tool, (1_000_000_000, 1_000_000_000))
        fetch.new_run()
        path = fetch.download(f"{base}/tool")
        assert open(path, "rb").read() == _program(b"v1") and codes == [200]
        assert fetch.download(f"{base}/tool") == path and codes == [200]  # this run: not asked again
        fetch.new_run()
        assert open(fetch.download(f"{base}/tool"), "rb").read() == _program(b"v1") and codes == [200, 304]
        tool.write_bytes(_program(b"v2"))  # a newer release
        os.utime(tool, (1_000_000_100, 1_000_000_100))
        assert open(fetch.download(f"{base}/tool"), "rb").read() == _program(b"v1")  # same run
        fetch.new_run()
        assert open(fetch.download(f"{base}/tool"), "rb").read() == _program(b"v2") and codes[-1] == 200
    finally:
        http.server.SimpleHTTPRequestHandler.send_response = orig


def test_download_offline_uses_the_cache(server, tmp_path):
    www, base = server
    (www / "tool").write_bytes(_program(b"v1"))
    fetch.new_run()
    path = fetch.download(f"{base}/tool")
    warnings = []
    # the same cache entry, but the server is gone: a closed port
    import socket

    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    fetch.new_run()
    url = f"http://127.0.0.1:{port}/tool"
    import hashlib

    target = os.path.join(fetch.cache_dir(), hashlib.sha1(url.encode()).hexdigest()[:12] + "-tool")
    shutil.copy(path, target)
    assert fetch.download(url, log=warnings.append) == target
    assert warnings and "using the cached copy" in warnings[0]
    os.remove(target)
    with pytest.raises(fetch.FetchError, match="cannot download"):
        fetch.download(url)


def test_header_scan():
    data = lha_archive([("Libs/x.library\0a file comment", b"x"), ("Catalogs/español/x.catalog", b"es")])
    assert fetch.lha_entries(data) == [("Libs/x.library", False), ("Catalogs/español/x.catalog", False)]
    entries = fetch.lha_entries(need("Picasso96.lha").read_bytes())
    assert len(entries) == 118 and sum(1 for n, _ in entries if not n) == 2
    entries = fetch.lha_entries(need("xSysInfo.lha").read_bytes())
    assert sum(1 for n, d in entries if n and not d) == 19


def test_extract_with_lhasa_and_fallback(tmp_path):
    if not shutil.which("lha"):
        pytest.skip("lha (Lhasa) not installed")
    logs = []
    dest = fetch.extract(str(need("PrismRTG-1.4.1.lha")), str(tmp_path / "prism"), log=logs.append)
    assert (Path(dest) / "PrismRTG" / "Install_PrismRTG").is_file() and logs == []
    # Lhasa stops at Picasso96.lha's nameless headers: the fallback must take over
    pytest.importorskip("lhafile")
    dest = fetch.extract(str(need("Picasso96.lha")), str(tmp_path / "p96"), log=logs.append)
    files = [f for _, _, fs in os.walk(dest) for f in fs]
    assert len(files) == 116
    assert (Path(dest) / "Picasso96Install" / "Prefs" / "Picasso96Mode").is_file()
    assert (Path(dest) / "Picasso96Install" / "Documentation" / "Picasso96_français.guide").is_file()
    assert any("lha stopped after 98" in m for m in logs)


def test_lhasa_latin1_names_are_fixed(tmp_path):
    if not shutil.which("lha"):
        pytest.skip("lha (Lhasa) not installed")
    import subprocess

    d = tmp_path / "x"
    d.mkdir()
    subprocess.run(["lha", "xq", str(need("Picasso96.lha"))], cwd=d, check=True)
    fetch._fix_names(str(d))
    assert (d / "Picasso96Install" / "Documentation" / "Picasso96_français.guide").is_file()


def test_decomposed_names_are_composed(tmp_path):
    """LHa for UNIX, told the names are Latin-1, writes them decomposed on macOS
    ("n" and a combining tilde), which has no Latin-1 spelling for the Amiga."""
    import unicodedata

    (tmp_path / unicodedata.normalize("NFD", "español")).mkdir()
    (tmp_path / unicodedata.normalize("NFD", "español") / unicodedata.normalize("NFD", "français.catalog")).write_bytes(b"fr")
    fetch._fix_names(str(tmp_path))
    assert os.listdir(tmp_path) == ["español"] and os.listdir(tmp_path / "español") == ["français.catalog"]
    assert all(n.encode("latin-1") for n in os.listdir(tmp_path) + os.listdir(tmp_path / "español"))


@pytest.mark.parametrize("names", [
    ["Catalogs/español/x.catalog"],  # macOS's lha: extracted, but misspelled
    ["Catalogs/español/x.catalog", "Catalogs/türkçe/x.catalog"],  # macOS's lha: fails
])
def test_extract_latin1_names(tmp_path, names):
    """xSysInfo.lha's catalog drawers. Lhasa writes the names as Latin-1 bytes
    (renamed here); macOS's lha reads them as Shift-JIS, so lhafile takes over."""
    if not shutil.which("lha"):
        pytest.importorskip("lhafile")
    archive = tmp_path / "x.lha"
    archive.write_bytes(lha_archive([(n, n.encode()) for n in names]))
    try:
        dest = Path(fetch.extract(str(archive), str(tmp_path / "x"), log=lambda m: None))
    except fetch.FetchError as e:
        if "install the lhafile" in str(e):
            pytest.skip(f"lha can't extract these names here and lhafile isn't installed: {e}")
        raise
    assert sorted(os.listdir(dest)) == ["Catalogs"]
    assert sorted(os.listdir(dest / "Catalogs")) == sorted(n.split("/")[1] for n in names)
    for n in names:
        assert (dest / n).read_bytes() == n.encode()


def test_extract_falls_back_when_lha_fails(tmp_path, monkeypatch):
    fake = tmp_path / "lha"
    fake.write_text("#!/bin/sh\necho 'LHa: Error: Cannot make directory \"Catalogs/t?rk?e\"' >&2\nexit 1\n")
    fake.chmod(0o755)
    monkeypatch.setattr(fetch.shutil, "which", lambda name: str(fake))
    archive = tmp_path / "x.lha"
    archive.write_bytes(lha_archive([("Catalogs/türkçe/x.catalog", b"tr")]))
    with monkeypatch.context() as m:
        m.setitem(sys.modules, "lhafile", None)  # not installed
        with pytest.raises(fetch.FetchError, match=r"(?s)Cannot make directory.*install the lhafile"):
            fetch.extract(str(archive), str(tmp_path / "a"))
    pytest.importorskip("lhafile")
    logs = []
    dest = Path(fetch.extract(str(archive), str(tmp_path / "b"), log=logs.append))
    assert (dest / "Catalogs" / "türkçe" / "x.catalog").read_bytes() == b"tr"
    assert logs == ['x.lha: extracted 1 files with lhafile (lha failed: LHa: Error: Cannot make directory "Catalogs/t?rk?e")']


def test_lha_is_told_the_names_are_latin1(tmp_path):
    """LHa for UNIX reads names as Shift-JIS on macOS unless told: one that lists
    latin1 among its kanji codes gets the options; Lhasa gets none."""
    def lha(name, help_text):
        fake = tmp_path / name
        fake.write_text(f"#!/bin/sh\ncat <<'EOF'\n{help_text}\nEOF\n")
        fake.chmod(0o755)
        return str(fake)
    assert fetch._lha_options(lha("ac", "  long options: --system-kanji-code={euc,sjis,utf8,latin1,cap}\n"
                                        "                --archive-kanji-code={euc,sjis,utf8,latin1,cap}")) == \
        ("--archive-kanji-code=latin1", "--system-kanji-code=utf8")
    assert fetch._lha_options(lha("old", "  long options: --archive-kanji-code={euc,sjis,utf8,cap}")) == ()
    assert fetch._lha_options(lha("lhasa", "Usage: lha <command>[<options>] <archive> [<files>...]")) == ()
    assert fetch._lha_options(str(tmp_path / "missing")) == ()

    real = shutil.which("lha")
    if not real or not fetch._lha_options(real):
        pytest.skip("the installed lha has no --archive-kanji-code=latin1")
    archive = tmp_path / "x.lha"
    names = ["Catalogs/español/x.catalog", "Catalogs/türkçe/x.catalog"]
    archive.write_bytes(lha_archive([(n, n.encode()) for n in names]))
    logs = []
    dest = Path(fetch.extract(str(archive), str(tmp_path / "x"), log=logs.append))
    assert logs == []  # lha alone, no lhafile
    for n in names:
        assert (dest / n).read_bytes() == n.encode()


def test_an_entry_lhafile_rejects_comes_from_lha(tmp_path, monkeypatch):
    """lhafile rejects Neptune-6.5-060.lha's WBStartup/USBEject ("crc is not
    matched"), which lha decodes with the right CRC; when lhafile takes over for
    the misspelled names, that file is lha's copy."""
    lhafile = pytest.importorskip("lhafile")
    fake = tmp_path / "lha"
    fake.write_text("#!/bin/sh\n[ \"$1\" = --help ] && exit 0\n"
                    "mkdir -p C Catalogs/espa_ol && printf tool > C/Tool && printf es > Catalogs/espa_ol/x.catalog\n")
    fake.chmod(0o755)
    monkeypatch.setattr(fetch.shutil, "which", lambda name: str(fake))
    read = lhafile.Lhafile.read

    def reject_the_tool(self, name):
        if name == "C/Tool":
            raise lhafile.BadLhafile("crc is not matched")
        return read(self, name)
    monkeypatch.setattr(lhafile.Lhafile, "read", reject_the_tool)
    archive = tmp_path / "x.lha"
    archive.write_bytes(lha_archive([("C/Tool", b"tool"), ("Catalogs/español/x.catalog", b"es")]))
    logs = []
    dest = Path(fetch.extract(str(archive), str(tmp_path / "x"), log=logs.append))
    assert (dest / "C" / "Tool").read_bytes() == b"tool"
    assert (dest / "Catalogs" / "español" / "x.catalog").read_bytes() == b"es"
    assert sorted(os.listdir(dest / "Catalogs")) == ["español"] and sorted(os.listdir(tmp_path)) == ["lha", "x", "x.lha"]
    assert logs[0] == "x.lha: C/Tool: lhafile: crc is not matched; lha's copy is used"
    # without lha's copy it is an error, not a missing file
    fake.write_text("#!/bin/sh\n[ \"$1\" = --help ] && exit 0\nmkdir -p C Catalogs/espa_ol\n")
    with pytest.raises(fetch.FetchError, match="C/Tool: crc is not matched"):
        fetch.extract(str(archive), str(tmp_path / "y"))


def test_bytes_after_the_archive(tmp_path, monkeypatch):
    """Picasso96-3.6.2.lha ends in "1185\\n" after its end marker: lhafile, which
    the fallback uses, read that as a broken header."""
    data = lha_archive([("P96/Catalogs/español/x.catalog", b"es")])
    assert fetch.lha_length(data) == len(data)
    assert fetch.lha_length(data + b"1185\n") == len(data)
    pytest.importorskip("lhafile")
    monkeypatch.setattr(fetch.shutil, "which", lambda name: None)  # no lha: lhafile alone
    archive = tmp_path / "x.lha"
    archive.write_bytes(data + b"1185\n")
    dest = Path(fetch.extract(str(archive), str(tmp_path / "x")))
    assert (dest / "P96" / "Catalogs" / "español" / "x.catalog").read_bytes() == b"es"


def test_missing_names(tmp_path):
    (tmp_path / "Catalogs" / "espal").mkdir(parents=True)  # español as macOS's lha spells it
    (tmp_path / "Catalogs" / "deutsch").mkdir()
    utf8 = "Catalogs/dansk-æ".encode().decode("latin-1")  # a header written on a UTF-8 system
    entries = [("Catalogs/", True), ("Catalogs/deutsch/", True), ("Catalogs/español/", True),
               (utf8 + "/", True), ("", False)]  # a nameless header isn't looked for
    assert fetch._missing(str(tmp_path), entries) == ["Catalogs/español", utf8]
    (tmp_path / "Catalogs" / "dansk-æ").mkdir()  # Lhasa keeps a UTF-8 name as it is
    assert fetch._missing(str(tmp_path), entries) == ["Catalogs/español"]


def test_zip_extract(tmp_path):
    data = zip_archive([
        ("Tool/", b""),
        ("Tool/Install", b"script"),
        ("Tool\\Docs\\Readme", b"readme"),  # a Windows zip program's separators
        ("Catalogs/español/x.catalog", b"es"),  # Latin-1, as Amiga zip writes it
        ("Catalogs/dansk-æ".encode().decode("latin-1") + "/x.catalog", b"da"),  # UTF-8, unflagged
        ("Empty/", b""),
        ("__MACOSX/Tool/._Install", b"finder"),
        ("Tool/.DS_Store", b"finder"),
    ])
    archive = tmp_path / "Tool.zip"
    archive.write_bytes(data)
    dest = Path(fetch.extract(str(archive), str(tmp_path / "x")))
    assert (dest / "Tool" / "Install").read_bytes() == b"script"
    assert (dest / "Tool" / "Docs" / "Readme").read_bytes() == b"readme"
    assert (dest / "Catalogs" / "español" / "x.catalog").read_bytes() == b"es"
    assert (dest / "Catalogs" / "dansk-æ" / "x.catalog").read_bytes() == b"da"
    assert (dest / "Empty").is_dir()
    assert not (dest / "__MACOSX").exists() and not (dest / "Tool" / ".DS_Store").exists()
    assert os.path.getmtime(dest / "Tool" / "Install") == time.mktime((1996, 5, 4, 12, 30, 0, 0, 0, -1))
    # flagged UTF-8, and CP437 from an MS-DOS zip program
    for encoding, system in ((None, 3), ("cp437", 0)):
        archive.write_bytes(zip_archive([("Catalogs/français/x.catalog", b"fr")], encoding, system))
        dest = Path(fetch.extract(str(archive), str(tmp_path / f"{encoding}")))
        assert (dest / "Catalogs" / "français" / "x.catalog").read_bytes() == b"fr"


@pytest.mark.parametrize("name", ["../evil", "/etc/evil", "Tool/../../evil", "C:\\evil", "Work:evil"])
def test_zip_unsafe_paths(tmp_path, name):
    archive = tmp_path / "x.zip"
    archive.write_bytes(zip_archive([("Tool/Install", b"ok"), (name, b"evil")]))
    with pytest.raises(fetch.FetchError, match="unsafe path"):
        fetch.extract(str(archive), str(tmp_path / "x"))
    assert not (tmp_path / "x").exists()  # checked before anything is written


def test_zip_unsupported_method(tmp_path):
    archive = tmp_path / "x.zip"
    archive.write_bytes(zip_archive([("Tool/Install", b"ok")]))
    data = bytearray(archive.read_bytes())
    for magic in (b"PK\x03\x04", b"PK\x01\x02"):  # local header and central directory
        at = data.index(magic)
        compress_at = at + (8 if magic == b"PK\x03\x04" else 10)
        data[compress_at:compress_at + 2] = struct.pack("<H", 6)  # implode, PKZIP 1.x
    archive.write_bytes(bytes(data))
    with pytest.raises(fetch.FetchError, match="x.zip: cannot extract Tool/Install"):
        fetch.extract(str(archive), str(tmp_path / "x"))


def test_zip_download_and_volume(server, tmp_path):
    from buildhdf.amigafs import build_vfs

    www, base = server
    (www / "Tool.zip").write_bytes(zip_archive([("Tool/Install", b"script")]))
    (www / "error.zip").write_text("<!DOCTYPE html><html><title>404</title></html>")
    assert Path(fetch.download(f"{base}/Tool.zip")).read_bytes() == (www / "Tool.zip").read_bytes()
    with pytest.raises(fetch.FetchError, match="not an LHA or zip archive.*web page"):
        fetch.download(f"{base}/error.zip")
    with pytest.raises(fetch.FetchError, match="not an LHA or zip archive"):
        fetch.archive("error.zip", str(www))
    for url in (f"{base}/Tool.zip", "www/Tool.zip"):  # downloaded, and a local file
        vfs = build_vfs({"volume": [{"url": url}]}, str(tmp_path))
        try:
            assert vfs.read("Tool:Tool/Install") == b"script"  # the volume is named after the zip
        finally:
            vfs.close()


def test_a_single_program_is_a_volume(server, tmp_path):
    """url: a bare Amiga program (a GitHub release's executable): the volume holds
    just it, under its own name; any other file is still refused."""
    from buildhdf.amigafs import build_vfs

    www, base = server
    program = b"\0\0\x03\xf3" + bytes(28)  # HUNK_HEADER
    (www / "sdmac").write_bytes(program)
    (www / "notes").write_bytes(b"not a program")
    for url in (f"{base}/sdmac", "www/sdmac"):  # downloaded, and a local file
        vfs = build_vfs({"volume": [{"url": url}]}, str(tmp_path))
        try:
            assert vfs.read("sdmac:sdmac") == program
        finally:
            vfs.close()
    with pytest.raises(fetch.FetchError, match="or an Amiga program"):
        fetch.download(f"{base}/notes")

def test_find_installer(tmp_path):
    if not (DOWNLOADS / "picasso96").exists() or not (DOWNLOADS / "MMULib").exists():
        pytest.skip("extracted packages not in downloads/")
    script, icon, tt = fetch.find_installer(str(DOWNLOADS / "picasso96"))
    # Setup.info, not one of the driver installers deeper down
    assert (script, icon) == ("Picasso96Install/InstallPicasso96", "Picasso96Install/Setup.info")
    assert fetch.settings_from_tooltypes(tt) == {"app-name": "Picasso96", "user-level": 1}
    script, icon, tt = fetch.find_installer(str(DOWNLOADS / "MMULib"))
    assert script == "Install/Install" and fetch.settings_from_tooltypes(tt) == {"app-name": "MuLib"}


def test_job_with_only_a_url(server, tmp_path):
    """A job that names just the archive's URL and the system to install onto."""
    if not shutil.which("lha"):
        pytest.skip("lha (Lhasa) not installed")
    from test_apps import make_rdb
    from buildhdf.amigafs.adfs import AdfsBackend
    from buildhdf.job import Job

    www, base = server
    shutil.copy(need("xSysInfo.lha"), www / "xSysInfo.lha")
    hdf = tmp_path / "sys.hdf"
    make_rdb(hdf, "10Mi", "System")
    b = AdfsBackend(str(hdf), part="DH0", read_only=False)
    for d in (["Libs"], ["Utilities"]):
        b.mkdir(d)
    b.close()
    config = {"url": f"{base}/xSysInfo.lha", "settings": {"sys": "DH0:"},
              "volume": [{"image": str(hdf), "part": "DH0", "device": "DH0", "write": True}]}
    it, result = Job(config, str(tmp_path)).run()
    assert result.status == "exit" and result.message.startswith("Installation complete"), result.message
    assert it.vars["@app-name"] == "xSysInfo"  # from the icon's APPNAME tooltype
    b = AdfsBackend(str(hdf), part="DH0")
    try:
        assert b.stat(["Utilities", "xSysInfo", "xSysInfo"]) is not None
        assert b.stat(["Libs", "identify.library"]) is not None
    finally:
        b.close()


def test_installer_icon_can_be_chosen(server, tmp_path):
    """Picasso96.lha has sub-installers for application drivers; the icon picks one."""
    if not shutil.which("lha"):
        pytest.skip("lha (Lhasa) not installed")
    pytest.importorskip("lhafile")
    from buildhdf.amigafs import build_vfs
    from buildhdf.build import Build
    from buildhdf.job import Job

    www, base = server
    shutil.copy(need("Picasso96.lha"), www / "Picasso96.lha")
    url = f"{base}/Picasso96.lha"
    icon = "Picasso96Install/Drivers/ADPro/Install_English"  # .info is optional

    def chosen(config):
        job = Job(config, str(tmp_path))
        vfs = build_vfs(job.config, str(tmp_path))
        try:
            return job.find_installer(vfs), job.settings
        finally:
            vfs.close()

    # on the url volume
    script, settings = chosen({"volume": [{"url": url, "icon": icon}]})
    assert script == "Picasso96:Picasso96Install/Drivers/ADPro/InstallADPro"
    assert settings["icon"] == "Picasso96:" + icon + ".info"
    assert settings["app-name"] == "Picasso96 Treiber für ADPro"  # that icon's APPNAME
    assert "user-level" not in settings  # its MINUSER is disabled: (MINUSER=AVERAGE)
    # without one: the main installer
    script, settings = chosen({"volume": [{"url": url}]})
    assert script == "Picasso96:Picasso96Install/InstallPicasso96" and settings["user-level"] == 1
    # as an Amiga path in settings: icon
    script, _ = chosen({"volume": [{"url": url, "name": "P96"}],
                        "settings": {"icon": "P96:Picasso96Install/Drivers/XiPaint/Install_English.info"}})
    assert script == "P96:Picasso96Install/Drivers/XiPaint/InstallXiPaint"
    # icon: next to url: in a build step
    build = Build({"target": {"image": "t.hdf", "partition": [{"name": "DH0"}]},
                   "step": [{"url": url, "icon": icon}]}, str(tmp_path))
    cfg, _ = build._step_config(build.config["step"][0])
    assert cfg["volume"][0] == {"url": url, "icon": icon}


def test_drawer_icon_is_not_an_installer(tmp_path, capsys):
    """An icon naming a drawer's icon (ViNCEd's Install.info, the Install drawer)
    says so, rather than reading the drawer as the script; so does an icon whose
    script isn't there (ViNCEd's English.info starts CLICon, not Installer)."""
    from buildhdf.amigafs import build_vfs
    from buildhdf.cli import main
    from buildhdf.icons import WB_PROJECT, Icon, build_drawer_icon
    from buildhdf.job import Job

    project = Icon.parse(build_drawer_icon())
    project.head[48] = WB_PROJECT
    project.default_tool = "/Extras/CLICon"
    pkg = tmp_path / "Pkg.zip"
    pkg.write_bytes(zip_archive([("Pkg/Install.info", build_drawer_icon()),
                                 ("Pkg/Install/English.info", project.serialize()),
                                 ("Pkg/Install/Install_Pkg", b"(exit (quiet))\n")]))
    assert main(["questions", "--url", str(pkg), "--icon", "Pkg/Install.info"]) == 2
    assert "Pkg/Install.info is a drawer's icon" in capsys.readouterr().err
    assert main(["questions", "--url", str(pkg), "--icon", "Pkg/Install/English"]) == 2
    assert "Pkg/Install/English is not in the archive (default tool /Extras/CLICon)" in capsys.readouterr().err
    assert main(["questions", "--url", str(pkg), "Pkg/Install/Install_Pkg"]) == 0

    job = Job({"volume": [{"url": str(pkg), "icon": "Pkg/Install"}]}, str(tmp_path))
    vfs = build_vfs(job.config, str(tmp_path))
    try:
        with pytest.raises(ValueError, match="Pkg:Pkg/Install.info is a drawer's icon"):
            job.find_installer(vfs)
    finally:
        vfs.close()


def test_settings_script_inside_the_package(tmp_path):
    """settings: script without a volume is a path inside the url:/host: package,
    as settings: icon is (ViNCEd's Install_VNC, which no Installer icon starts)."""
    from buildhdf.job import Job

    pkg = tmp_path / "Pkg.zip"
    pkg.write_bytes(zip_archive([("Pkg/Install/Install_Pkg", b'(exit (pathonly @icon) (quiet))\n')]))
    it, result = Job({"url": str(pkg), "settings": {"script": "Pkg/Install/Install_Pkg"}}, str(tmp_path)).run()
    assert result.status == "exit" and result.message == "Pkg:Pkg/Install", result.message
    with pytest.raises(ValueError, match="no url: or host: package"):
        Job({"settings": {"script": "Nowhere/Install"}}, str(tmp_path)).run()


def _system(tmp_path):
    from test_apps import make_rdb
    from buildhdf.amigafs.adfs import AdfsBackend

    tmp_path.mkdir(parents=True, exist_ok=True)
    hdf = tmp_path / "sys.hdf"
    make_rdb(hdf, "12Mi", "System")
    b = AdfsBackend(str(hdf), part="DH0", read_only=False)
    for d in (["C"], ["Libs"], ["S"], ["Work"]):
        b.mkdir(d)
    b.write(["S", "Startup-Sequence"], b"C:LoadWB\n")
    b.close()
    return hdf, [{"image": str(hdf), "part": "DH0", "device": "DH0", "write": True}]


def test_drawer_shortcut_to(server, tmp_path):
    """to: alone copies the archive's drawer and its icon, like a Workbench drag;
    it is used instead of the archive's own installer."""
    if not shutil.which("lha"):
        pytest.skip("lha (Lhasa) not installed")
    from buildhdf.amigafs.adfs import AdfsBackend
    from buildhdf.job import Job

    www, base = server
    shutil.copy(need("xSysInfo.lha"), www / "xSysInfo.lha")
    hdf, target = _system(tmp_path)
    config = {"url": f"{base}/xSysInfo.lha", "to": "SYS:Work", "settings": {"sys": "DH0:"}, "volume": target}
    it, res = Job(config, str(tmp_path)).run()
    assert res.status == "ok", res.message
    assert it.vars["@default-dest"] == "SYS:Work/xSysInfo-0.12.0"
    b = AdfsBackend(str(hdf), part="DH0")
    try:
        assert b.stat(["Work", "xSysInfo-0.12.0.info"]) is not None
        assert b.read(["Work", "xSysInfo-0.12.0", "Catalogs", "deutsch", "xSysInfo.catalog"])[:4] == b"FORM"
        assert b.stat(["Libs", "identify.library"]) is None  # the installer did not run
    finally:
        b.close()


def test_actions(server, tmp_path):
    if not shutil.which("lha"):
        pytest.skip("lha (Lhasa) not installed")
    from buildhdf.amigafs.adfs import AdfsBackend
    from buildhdf.icons import Icon
    from buildhdf.job import Job

    www, base = server
    shutil.copy(need("PrismRTG-1.4.1.lha"), www / "PrismRTG-1.4.1.lha")
    hdf, target = _system(tmp_path)
    actions = [
        {"copy": "PrismRTG/PrismD", "to": "C:"},
        {"copy": "PrismRTG/Drivers", "to": "LIBS:Prism", "contents": True},
        {"copy": "PrismRTG/Prism", "to": "SYS:Work", "newname": "PrismMon"},
        {"assign": "Prism", "path": "SYS:Work"},
        {"tooltype": "SYS:Work/PrismMon.info", "set": {"TEST": "1"}, "stack": 8192},
        {"protect": "C:PrismD", "flags": "+s"},
        {"textfile": "S:Prism.prefs", "text": "MODE=1\n"},
        {"makedir": "SYS:Work/Empty", "icon": True},
    ]
    config = {"url": f"{base}/PrismRTG-1.4.1.lha", "actions": actions, "settings": {"sys": "DH0:"}, "volume": target}
    it, res = Job(config, str(tmp_path)).run()
    assert res.status == "ok", res.message
    src = tmp_path / "x"
    fetch.extract(str(need("PrismRTG-1.4.1.lha")), str(src))
    b = AdfsBackend(str(hdf), part="DH0")
    try:
        assert b.read(["C", "PrismD"]) == (src / "PrismRTG" / "PrismD").read_bytes()
        assert b.stat(["C", "PrismD"]).protect & 0x40
        assert b.stat(["Libs", "Prism", "UAEGFX.driver"]) is not None
        assert b.read(["Work", "PrismMon"]) == (src / "PrismRTG" / "Prism").read_bytes()
        icon = Icon.parse(b.read(["Work", "PrismMon.info"]))
        assert icon.get_tooltype("TEST") == "1" and icon.stack == 8192
        assert b';BEGIN Prism\nAssign Prism: "SYS:Work"\n;END Prism' in b.read(["S", "User-Startup"])
        assert b.read(["S", "Prism.prefs"]) == b"MODE=1\n"
        assert b.stat(["Work", "Empty.info"]) is not None
    finally:
        b.close()
    # --pretend writes nothing
    hdf2, target2 = _system(tmp_path / "p")
    it, res = Job({"url": f"{base}/PrismRTG-1.4.1.lha", "actions": actions[:1], "settings": {"sys": "DH0:"},
                   "volume": target2}, str(tmp_path)).run(pretend=True)
    assert res.status == "ok" and any(k == "pretend" for k, _ in it.events)
    b = AdfsBackend(str(hdf2), part="DH0")
    assert b.stat(["C", "PrismD"]) is None
    b.close()


def test_actions_errors(server, tmp_path):
    from buildhdf.job import Job

    hdf, target = _system(tmp_path)
    with pytest.raises(ValueError, match="unknown action 'frobnicate'"):
        Job({"actions": [{"frobnicate": 1}], "settings": {"sys": "DH0:"}, "volume": target}, str(tmp_path)).run()
    with pytest.raises(ValueError, match="no url: archive"):
        Job({"actions": [{"copy": "x", "to": "C:"}], "settings": {"sys": "DH0:"}, "volume": target}, str(tmp_path)).run()
    # Amiga paths work without a package
    it, res = Job({"actions": [{"copy": "SYS:S/Startup-Sequence", "to": "SYS:Work"}], "settings": {"sys": "DH0:"},
                   "volume": target}, str(tmp_path)).run()
    assert res.status == "ok", res.message
    it, res = Job({"actions": [{"copy": "SYS:nope", "to": "SYS:Work"}], "settings": {"sys": "DH0:"},
                   "volume": target}, str(tmp_path)).run()
    assert res.status == "abort" and "SYS:nope not found" in res.message


def test_to_creates_missing_drawers_with_icons(server, tmp_path):
    """Missing drawers along to: are created level by level, with drawer icons so
    Workbench shows them, but not below system assigns such as LIBS:."""
    if not shutil.which("lha"):
        pytest.skip("lha (Lhasa) not installed")
    from buildhdf.amigafs.adfs import AdfsBackend
    from buildhdf.job import Job

    www, base = server
    shutil.copy(need("xSysInfo.lha"), www / "xSysInfo.lha")
    hdf, target = _system(tmp_path)
    it, res = Job({"url": f"{base}/xSysInfo.lha", "to": "SYS:Work/Apps/System", "settings": {"sys": "DH0:"},
                   "volume": target}, str(tmp_path)).run()
    assert res.status == "ok", res.message
    # a Job must not change the caller's volume list (it used to append its url: volume)
    assert len(target) == 1
    it, res = Job({"url": f"{base}/xSysInfo.lha", "actions": [{"copy": "xSysInfo-0.12.0/LICENSE", "to": "LIBS:A/B"}],
                   "settings": {"sys": "DH0:"}, "volume": target}, str(tmp_path)).run()
    assert res.status == "ok", res.message
    b = AdfsBackend(str(hdf), part="DH0")
    try:
        for p in (["Work", "Apps.info"], ["Work", "Apps", "System.info"], ["Work", "Apps", "System", "xSysInfo-0.12.0.info"]):
            assert b.stat(p) is not None, p
        assert b.stat(["Libs", "A", "B", "LICENSE"]) is not None
        assert b.stat(["Libs", "A.info"]) is None and b.stat(["Libs", "A", "B.info"]) is None
    finally:
        b.close()


def test_copy_single_file_with_wildcard_drawer(tmp_path):
    """Pick one file out of a package; a version in the drawer name is a pattern."""
    from buildhdf.actions import ActionError, ScriptWriter
    from buildhdf.amigafs.adfs import AdfsBackend
    from buildhdf.job import Job

    pkg = tmp_path / "pkg"
    (pkg / "devtest_2.0").mkdir(parents=True)
    (pkg / "devtest_2.0" / "devtest").write_bytes(b"\x00\x00\x03\xf3binary")
    (pkg / "devtest_2.0" / "README.md").write_text("docs")
    (pkg / "Tool_1").mkdir()
    (pkg / "Tool_2").mkdir()
    hdf, target = _system(tmp_path)
    config = {"from": "Pkg", "actions": [{"copy": "devtest_#?/devtest", "to": "C:"}],
              "settings": {"sys": "DH0:"}, "volume": target + [{"host": str(pkg), "name": "Pkg"}]}
    it, res = Job(config, str(tmp_path)).run()
    assert res.status == "ok", res.message
    b = AdfsBackend(str(hdf), part="DH0")
    try:
        assert b.read(["C", "devtest"]) == b"\x00\x00\x03\xf3binary"
        assert b.stat(["C", "README.md"]) is None
    finally:
        b.close()
    w = ScriptWriter("Pkg", str(pkg))
    with pytest.raises(ActionError, match="matches 2 drawers"):
        w.copy({"copy": "Tool_#?/x", "to": "C:"})
    with pytest.raises(ActionError, match="matches 0 drawers"):
        w.copy({"copy": "nothing_#?/x", "to": "C:"})


def test_drawer_without_icon_gets_one(tmp_path):
    """A package drawer with no icon beside it (HDPart-0.17.lha has only the tool's
    icon inside) gets a default drawer icon, so Workbench shows it."""
    from buildhdf.amigafs.adfs import AdfsBackend
    from buildhdf.job import Job

    pkg = tmp_path / "pkg"
    (pkg / "HDPart").mkdir(parents=True)
    (pkg / "HDPart" / "HDPart").write_bytes(b"\x00\x00\x03\xf3")
    hdf, target = _system(tmp_path)
    for to, icons in (("SYS:Tools", True), ("SYS:Bare", False)):
        config = {"from": "Pkg", "actions": [{"copy": "HDPart", "to": to, "icons": icons}],
                  "settings": {"sys": "DH0:"}, "volume": target + [{"host": str(pkg), "name": "Pkg"}]}
        it, res = Job(config, str(tmp_path)).run()
        assert res.status == "ok", res.message
    b = AdfsBackend(str(hdf), part="DH0")
    try:
        assert b.read(["Tools", "HDPart.info"])[:2] == b"\xe3\x10"
        assert b.stat(["Tools", "HDPart", "HDPart"]) is not None
        assert b.stat(["Bare", "HDPart"]) is not None and b.stat(["Bare", "HDPart.info"]) is None
    finally:
        b.close()


def test_to_with_a_flat_archive_copies_everything(tmp_path):
    """AmiPart-1.0-RC1: the program and docs at the top level next to Catalogs/:
    to: used to copy only the drawers and drop the program."""
    from buildhdf.amigafs.adfs import AdfsBackend
    from buildhdf.job import Job

    pkg = tmp_path / "pkg"
    (pkg / "Catalogs").mkdir(parents=True)
    (pkg / "Catalogs" / "AmiPart.cd").write_text("cd")
    (pkg / "AmiPart").write_bytes(b"\x00\x00\x03\xf3")
    (pkg / "README.md").write_text("docs")
    hdf, target = _system(tmp_path)
    vols = target + [{"host": str(pkg), "name": "Pkg"}]
    job = Job({"from": "Pkg", "to": "SYS:", "settings": {"sys": "DH0:"}, "volume": vols}, str(tmp_path))
    it, res = job.run()
    assert res.status == "ok", res.message
    assert job.warnings and "flat archive" in job.warnings[0]
    job = Job({"from": "Pkg", "to": "SYS:Tools/AmiPart", "settings": {"sys": "DH0:"}, "volume": vols}, str(tmp_path))
    it, res = job.run()
    assert res.status == "ok", res.message
    assert not job.warnings
    b = AdfsBackend(str(hdf), part="DH0")
    try:
        for p in (["AmiPart"], ["README.md"], ["Catalogs", "AmiPart.cd"], ["Tools", "AmiPart", "AmiPart"],
                  ["Tools", "AmiPart", "README.md"], ["Tools", "AmiPart", "Catalogs", "AmiPart.cd"], ["Tools", "AmiPart.info"]):
            assert b.stat(p) is not None, p
        assert b.stat(["Tools", "AmiPart", "Catalogs.info"]) is None  # no made-up icons inside a flat archive
    finally:
        b.close()


def test_new_drawer_icons_come_from_the_system(tmp_path):
    """A made drawer icon is a copy of the system's: ENVARC:Sys/def_drawer.info,
    else a drawer icon on SYS: (Utilities.info...), else one on another mounted
    volume (the Workbench floppy during an OS install), else the built-in one;
    settings: drawer-icon picks one. The copy is unsnapshotted."""
    from buildhdf.amigafs.adfs import AdfsBackend
    from buildhdf.icons import NO_ICON_POSITION, WB_DRAWER, WB_TOOL, build_drawer_icon, get_positions, set_positions
    from buildhdf.job import Job

    def icon(art_char, kind=WB_DRAWER):
        data = bytearray(set_positions(build_drawer_icon(["." * 31 + art_char] * 16), x=12, y=34))
        data[48] = kind
        return bytes(data)

    def made(to, extra=()):
        job = Job({"actions": [{"makedir": f"SYS:{to}/New", "icon": True}], "settings": settings,
                   "volume": target + list(extra)}, str(tmp_path))
        it, res = job.run()
        assert res.status == "ok", res.message
        b = AdfsBackend(str(hdf), part="DH0")
        try:
            return b.read([to, "New.info"])
        finally:
            b.close()

    hdf, target = _system(tmp_path)
    settings = {"sys": "DH0:"}
    builtin = made("A")
    assert builtin == build_drawer_icon()  # no system icons: the built-in one
    floppy = tmp_path / "wb-floppy"  # e.g. Workbench3.1: while SYS: is Install3.1:
    floppy.mkdir()
    (floppy / "Tools.info").write_bytes(icon("4"))
    other = [{"host": str(floppy), "name": "Workbench3.1"}]
    assert made("A2", other)[-70:] == icon("4")[-70:]  # none on SYS: another volume's
    b = AdfsBackend(str(hdf), part="DH0", read_only=False)
    b.write(["Utilities.info"], icon("1"))
    b.write(["Tool.info"], icon("2", WB_TOOL))
    b.close()
    assert made("B", other)[-70:] == icon("1")[-70:]  # a drawer icon of SYS: wins
    b = AdfsBackend(str(hdf), part="DH0", read_only=False)
    for d in (["Prefs"], ["Prefs", "Env-Archive"], ["Prefs", "Env-Archive", "Sys"]):
        b.mkdir(d)
    b.write(["Prefs", "Env-Archive", "Sys", "def_drawer.info"], icon("3"))
    b.close()
    got = made("C")
    assert got[-70:] == icon("3")[-70:]  # the system's default drawer icon wins
    assert get_positions(got)["x"] == NO_ICON_POSITION and get_positions(got)["y"] == NO_ICON_POSITION
    settings["drawer-icon"] = "SYS:Utilities.info"
    assert made("D")[-70:] == icon("1")[-70:]
    settings["drawer-icon"] = "SYS:Tool.info"  # not a drawer icon: the system's is used
    assert made("E")[-70:] == icon("3")[-70:]


def test_unsnapshot_action(tmp_path):
    """unsnapshot: clears icon positions so Workbench lays them out: one drawer, with
    all: its drawers too, or one icon; disk.info is left alone. Only the position
    changes (the recursion must survive Installer's global procedure arguments)."""
    from buildhdf.amigafs.adfs import AdfsBackend
    from buildhdf.icons import NO_ICON_POSITION, build_drawer_icon, get_positions, set_positions
    from buildhdf.job import Job

    hdf, target = _system(tmp_path)
    snapped = set_positions(build_drawer_icon(), x=10, y=20)
    icons = [["disk.info"], ["A.info"], ["Prog.info"], ["Work.info"], ["Work", "B.info"], ["Work", "Sub.info"],
             ["Work", "Sub", "C.info"], ["Work", "Zed.info"], ["Work", "Sub", "Deep", "D.info"]]
    b = AdfsBackend(str(hdf), part="DH0", read_only=False)
    b.mkdir(["Work", "Sub"])
    b.mkdir(["Work", "Sub", "Deep"])
    for p in icons:
        b.write(p, snapped, date=1000000000.0)
    b.write(["Prog"], b"\0\0\x03\xf3")  # a program, beside its icon
    b.write(["NoIcon"], b"\0\0\x03\xf3")
    b.close()

    def positions():
        b = AdfsBackend(str(hdf), part="DH0")
        try:
            return {"/".join(p): get_positions(b.read(p))["x"] != NO_ICON_POSITION for p in icons}
        finally:
            b.close()

    def run(*actions):
        it, res = Job({"actions": list(actions), "settings": {"sys": "DH0:"}, "volume": target}, str(tmp_path)).run()
        assert res.status == "ok", res.message
        assert not [t for k, t in it.events if k == "warning"]

    run({"unsnapshot": "SYS:Work"})  # one drawer: B, Sub, Zed
    snap = positions()
    assert not snap["Work/B.info"] and not snap["Work/Sub.info"] and not snap["Work/Zed.info"]
    assert snap["Work/Sub/C.info"] and snap["A.info"] and snap["Work.info"]
    run({"unsnapshot": "SYS:A.info"})
    assert not positions()["A.info"]
    run({"unsnapshot": "SYS:Prog"})  # a program: its icon
    snap = positions()
    assert not snap["Prog.info"] and snap["Work.info"]
    res = Job({"actions": [{"unsnapshot": "SYS:NoIcon"}], "settings": {"sys": "DH0:"}, "volume": target},
              str(tmp_path)).run()[1]
    assert res.status == "abort" and "not a drawer, and has no icon" in res.message
    run({"unsnapshot": "SYS:", "all": True})
    snap = positions()
    assert snap == {k: k == "disk.info" for k in snap}, snap
    b = AdfsBackend(str(hdf), part="DH0")
    try:
        data = b.read(["Work", "Sub", "Deep", "D.info"])
        assert data[:58] == snapped[:58] and data[66:] == snapped[66:]  # only the position changed
        assert b.stat(["Work", "Sub", "Deep", "D.info"]).date == 1000000000.0
    finally:
        b.close()


def test_host_package_shorthand(tmp_path):
    """host: is url: for local files: a folder (to:/actions:, or its own installer)
    or a single file becomes the step's package volume."""
    from buildhdf.amigafs.adfs import AdfsBackend
    from buildhdf.build import Build

    (tmp_path / "myfiles" / "Tools").mkdir(parents=True)
    (tmp_path / "myfiles" / "Tools" / "hello").write_bytes(b"echo hello\n")
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "Install").write_text('(copyfiles (source "Data") (dest "SYS:Data") (all))\n(exit (quiet))\n')
    (tmp_path / "pkg" / "Data").mkdir()
    (tmp_path / "pkg" / "Data" / "x").write_text("x")
    (tmp_path / "etc").mkdir()
    (tmp_path / "etc" / "User-Startup").write_text("; extra\n")
    cfg = {"target": {"image": "t.hdf", "size": "20Mi", "partition": [{"name": "DH0"}]},
           "step": [{"host": "myfiles", "to": "DH0:Mine"},
                    {"host": "etc/User-Startup", "actions": [{"copy": "User-Startup", "to": "DH0:S"}]},
                    {"host": "pkg", "settings": {"script": "pkg:Install"}}]}
    results = Build(cfg, str(tmp_path)).run(log=lambda *a: None)
    assert [r.name for r in results] == ["myfiles", "User-Startup", "pkg"]
    assert all(r.status in ("ok", "exit") for r in results), [r.message for r in results]
    b = AdfsBackend(str(tmp_path / "t.hdf"), part="DH0")
    try:
        assert b.read(["Mine", "Tools", "hello"]) == b"echo hello\n"
        assert b.stat(["Mine", "Tools.info"]) is not None
        assert b.read(["S", "User-Startup"]) == b"; extra\n"
        assert b.read(["Data", "x"]) == b"x"
    finally:
        b.close()
    assert (tmp_path / "myfiles" / "Tools" / "hello").read_bytes() == b"echo hello\n"  # read-only


def test_fix_case_merges_lowercased_drawers(tmp_path):
    """Lhasa lowercases MS-DOS style upper-case names: mui38usr.lha's MUI/MUI,
    MUI/PSI and "MUI/ " arrive as mui/... beside MUI/. They get the header's
    spelling back, in one drawer."""
    root = tmp_path / "x"
    (root / "MUI" / "Libs").mkdir(parents=True)
    (root / "MUI" / "Install-MUI").write_text("script")
    (root / "MUI" / "Libs" / "muimaster.library").write_text("lib")
    (root / "mui").mkdir(exist_ok=True)  # on a case-insensitive fs (macOS) this is MUI/ itself
    (root / "mui" / "mui").write_text("prefs")
    (root / "mui" / " ").write_text("space")
    (root / "Empty").mkdir()  # an empty drawer of the archive stays
    entries = [("MUI/", True), ("MUI/Install-MUI", False), ("MUI/Libs/muimaster.library", False),
               ("MUI/MUI", False), ("MUI/ ", False), ("Empty/", True)]
    fetch._fix_case(str(root), entries)
    assert sorted(os.listdir(root)) == ["Empty", "MUI"]
    assert sorted(os.listdir(root / "MUI")) == [" ", "Install-MUI", "Libs", "MUI"]  # spelling, not just lookup
    assert (root / "MUI" / "MUI").read_text() == "prefs" and (root / "MUI" / " ").read_text() == "space"
    assert (root / "MUI" / "Libs" / "muimaster.library").exists()


def test_fix_case_renames_lowercased_drawers(tmp_path):
    """macOS's lha lowercases level-1 names: Catalogs/Deutsch/X.catalog arrives as
    catalogs/deutsch/x.catalog. On macOS the files' renames leave the drawers'
    spelling alone, so drawers are renamed too, even without headers of their own."""
    root = tmp_path / "x"
    (root / "catalogs" / "deutsch").mkdir(parents=True)
    (root / "catalogs" / "deutsch" / "x.catalog").write_text("de")
    fetch._fix_case(str(root), [("Catalogs/Deutsch/X.catalog", False)])
    assert os.listdir(root) == ["Catalogs"]
    assert os.listdir(root / "Catalogs") == ["Deutsch"]
    assert os.listdir(root / "Catalogs" / "Deutsch") == ["X.catalog"]


def test_settings_icon_inside_the_package_and_step_errors(tmp_path):
    """settings: icon without a volume is a path inside the url:/host: package (as
    icon: beside it is); a step that can't start fails the build cleanly."""
    from buildhdf.build import Build

    pkg = tmp_path / "pkg" / "MUI"
    pkg.mkdir(parents=True)
    (pkg / "Install-MUI").write_text('(makedir "Work:Done")\n(exit (quiet))\n')
    src = DOWNLOADS / "MMULib" / "Install" / "Install.info"
    if not src.exists():
        pytest.skip(f"{src} not found")
    shutil.copy(src, pkg / "Install-MUI.info")  # an icon whose default tool is Installer
    from buildhdf.icons import Icon

    icon = Icon.parse((pkg / "Install-MUI.info").read_bytes())
    icon.tooltypes = []  # no SCRIPT=: the icon's own name is the script
    (pkg / "Install-MUI.info").write_bytes(icon.serialize())
    cfg = {"target": {"image": "t.hdf", "size": "10Mi", "partition": [{"name": "DH0", "label": "Work"}]},
           "step": [{"host": "pkg", "settings": {"icon": "MUI/Install-MUI"}},
                    {"settings": {"icon": "Nowhere/Install"}}]}
    results = Build(cfg, str(tmp_path)).run(log=lambda *a: None)
    assert results[0].status in ("ok", "exit"), results[0].message
    assert results[1].status == "error" and "relative path" in results[1].message


def test_delete_empty_path_is_skipped(tmp_path):
    from test_fs_builtins import run as run_script

    it, res, vfs = run_script('(delete unset_variable)')
    assert res.status == "ok", res.message
    assert any(k == "warning" and "empty path" in t for k, t in it.events)


def test_insert_lines():
    from buildhdf.builtins_fs import insert_lines

    seq = "C:SetPatch QUIET\nRun > NIL: \"Work:VisualPrefs/VisualPrefs\"\nC:IPrefs\n"
    new, done = insert_lines(seq, ["Run <>NIL: SYS:C/TitleShadow"], "before", "visualprefs")
    assert done == "inserted" and new.splitlines() == [
        "C:SetPatch QUIET", "Run <>NIL: SYS:C/TitleShadow", 'Run > NIL: "Work:VisualPrefs/VisualPrefs"', "C:IPrefs"]
    assert insert_lines(new, ["Run <>NIL: SYS:C/TitleShadow"], "before", "visualprefs") == (new, "present")
    new, _ = insert_lines(seq, ["A", "B"], "after", r"^C:IPrefs$")
    assert new.endswith("C:IPrefs\nA\nB\n")
    assert insert_lines("x", ["y"]) == ("x\ny\n", "inserted")  # at the end, newline added
    assert insert_lines(seq, ["y"], "before", "nothing")[1] == "no match"


def test_insert_action(tmp_path):
    """insert: puts lines before or after a matching line (TitleShadow before
    VisualPrefs in the Startup-Sequence), once; no match fails unless optional."""
    from buildhdf.amigafs.adfs import AdfsBackend
    from buildhdf.job import Job

    hdf, target = _system(tmp_path)

    def run(*actions):
        return Job({"actions": list(actions), "settings": {"sys": "DH0:"}, "volume": target}, str(tmp_path)).run()[1]

    def seq():
        b = AdfsBackend(str(hdf), part="DH0")
        try:
            return b.read(["S", "Startup-Sequence"]).decode()
        finally:
            b.close()

    ts = {"insert": "Run <>NIL: SYS:C/TitleShadow", "into": "S:Startup-Sequence", "before": r"LoadWB\b"}
    assert run(ts).status == "ok" and seq() == "Run <>NIL: SYS:C/TitleShadow\nC:LoadWB\n"
    assert run(ts).status == "ok" and seq() == "Run <>NIL: SYS:C/TitleShadow\nC:LoadWB\n"  # not twice
    assert run({"insert": ["EndCLI >NIL:"], "into": "S:Startup-Sequence", "after": "loadwb"}).status == "ok"
    assert seq().endswith("C:LoadWB\nEndCLI >NIL:\n")
    res = run({"insert": "X", "into": "S:Startup-Sequence", "before": "VisualPrefs"})
    assert res.status == "abort" and "no line matches 'VisualPrefs'" in res.message
    assert run({"insert": "X", "into": "S:Startup-Sequence", "before": "VisualPrefs", "optional": True}).status == "ok"
    assert seq().endswith("EndCLI >NIL:\nX\n")
    with pytest.raises(ValueError, match="needs into"):
        run({"insert": "X"})
    with pytest.raises(ValueError, match="not both"):
        run({"insert": "X", "into": "S:Startup-Sequence", "before": "a", "after": "b"})
    with pytest.raises(ValueError, match="not a valid regex"):
        run({"insert": "X", "into": "S:Startup-Sequence", "before": "("})


def test_replace_lines():
    from buildhdf.builtins_fs import replace_lines

    seq = "C:SetPatch QUIET\nC:IPrefs\nC:LoadWB\nC:IPrefs\n"
    new, done = replace_lines(seq, r"^c:setpatch", ["C:SetPatch QUIET SKIPROMUPDATES"])
    assert (new, done) == ("C:SetPatch QUIET SKIPROMUPDATES\nC:IPrefs\nC:LoadWB\nC:IPrefs\n", "replaced 1 line(s)")
    assert replace_lines(new, r"^c:setpatch", ["C:SetPatch QUIET SKIPROMUPDATES"]) == (new, "present")
    new, done = replace_lines(seq, "IPrefs", ["A", "B"])  # every match, each by every line
    assert done == "replaced 2 line(s)" and new == "C:SetPatch QUIET\nA\nB\nC:LoadWB\nA\nB\n"
    assert replace_lines(new, "IPrefs", ["A", "B"]) == (new, "present")  # matches gone, lines there
    assert replace_lines(seq, "IPrefs", [])[0] == "C:SetPatch QUIET\nC:LoadWB\n"
    assert replace_lines(seq, "nothing", ["y"]) == (seq, "no match")


def test_replace_action(tmp_path):
    """replace: swaps every matching line for the with: lines, and finds the file
    done on a rebuild; no match fails unless optional."""
    from buildhdf.amigafs.adfs import AdfsBackend
    from buildhdf.job import Job

    hdf, target = _system(tmp_path)

    def run(*actions):
        return Job({"actions": list(actions), "settings": {"sys": "DH0:"}, "volume": target}, str(tmp_path)).run()[1]

    def seq():
        b = AdfsBackend(str(hdf), part="DH0")
        try:
            return b.read(["S", "Startup-Sequence"]).decode()
        finally:
            b.close()

    wb = {"replace": r"^C:LoadWB\b", "in": "S:Startup-Sequence", "with": "C:LoadWB DELAY"}
    assert run(wb).status == "ok" and seq() == "C:LoadWB DELAY\n"
    assert run(wb).status == "ok" and seq() == "C:LoadWB DELAY\n"
    assert run({"replace": "loadwb", "in": "S:Startup-Sequence", "with": ["A", "B"]}).status == "ok"
    assert seq() == "A\nB\n"
    res = run({"replace": "VisualPrefs", "in": "S:Startup-Sequence", "with": "X"})
    assert res.status == "abort" and "no line matches 'VisualPrefs'" in res.message
    assert run({"replace": "VisualPrefs", "in": "S:Startup-Sequence", "with": "X", "optional": True}).status == "ok"
    assert seq() == "A\nB\n"
    assert run({"replace": "^B$", "in": "S:Startup-Sequence", "with": []}).status == "ok" and seq() == "A\n"
    with pytest.raises(ValueError, match="needs in"):
        run({"replace": "X", "with": "Y"})
    with pytest.raises(ValueError, match="needs with"):
        run({"replace": "X", "in": "S:Startup-Sequence"})
    with pytest.raises(ValueError, match="no regex"):
        run({"replace": "", "in": "S:Startup-Sequence", "with": "Y"})
    with pytest.raises(ValueError, match="not a valid regex"):
        run({"replace": "(", "in": "S:Startup-Sequence", "with": "Y"})


def test_iff_bytes():
    """iff: fields are big-endian; a chunk of odd size gets a pad byte its size
    doesn't count, the FORM's size does."""
    from buildhdf.actions import ActionError, iff_bytes

    data = iff_bytes("PREF", [{"PRHD": ["u8 0", "u8 0", "u32 0"]},
                              {"TEST": ["u16 0x1234", "i8 -1", "bool true", "fixed 0.9", "text ab", "hex 00ff"]},
                              {"ODD ": ["u8 7"]}])
    assert data == (b"FORM" + (4 + 14 + 22 + 10).to_bytes(4, "big") + b"PREF"
                    + b"PRHD\0\0\0\x06" + bytes(6)
                    + b"TEST\0\0\0\x0d" + bytes.fromhex("1234ff0001") + (0xE666).to_bytes(4, "big")
                    + b"ab\x00\xff" + b"\0"
                    + b"ODD \0\0\0\x01\x07\0")
    with pytest.raises(ActionError, match="not an IFF ID"):
        iff_bytes("PREFS", [{"PRHD": []}])
    with pytest.raises(ActionError, match="the type is one of"):
        iff_bytes("PREF", [{"PRHD": ["long 0"]}])
    with pytest.raises(ActionError, match="u8 256"):
        iff_bytes("PREF", [{"PRHD": ["u8 256"]}])
    with pytest.raises(ActionError, match="chunks: a list"):
        iff_bytes("PREF", [])


def test_iff_action(tmp_path):
    """iff: writes a binary IFF file on the image; its fields take placeholders."""
    from buildhdf.amigafs.adfs import AdfsBackend
    from buildhdf.job import Job

    hdf, target = _system(tmp_path)

    def run(*actions, options=None):
        return Job({"actions": list(actions), "settings": {"sys": "DH0:"}, "volume": target,
                    "options": options or {}}, str(tmp_path)).run()[1]

    unit = {"iff": "S:test.prefs", "form": "PREF",
            "chunks": [{"PRHD": ["u8 0", "u8 0", "u32 0"]}, {"AHIU": ["u8 0", "u8 0", "u16 4", "u32 {mode}"]}]}
    assert run(unit, options={"mode": 0x2000D}).status == "ok"
    b = AdfsBackend(str(hdf), part="DH0")
    try:
        data = b.read(["S", "test.prefs"])
    finally:
        b.close()
    assert data[:12] == b"FORM\0\0\0\x22PREF"
    assert data[26:] == b"AHIU\0\0\0\x08" + bytes.fromhex("000000040002000d")
    with pytest.raises(ValueError, match="needs form"):
        run({"iff": "S:x", "chunks": [{"PRHD": []}]})
    with pytest.raises(ValueError, match="needs an Amiga path"):
        run({"iff": "x.prefs", "form": "PREF", "chunks": [{"PRHD": []}]})


def test_copy_optional_skips_a_missing_source(tmp_path):
    """copy: stops the step when its source isn't there, unless optional: true,
    which copies it when it is there and skips it when it isn't."""
    from buildhdf.amigafs.adfs import AdfsBackend
    from buildhdf.job import Job

    hdf, target = _system(tmp_path)
    b = AdfsBackend(str(hdf), part="DH0", read_only=False)
    b.write(["S", "Here"], b"here\n")
    b.close()

    def run(*actions):
        return Job({"actions": list(actions), "settings": {"sys": "DH0:"}, "volume": target}, str(tmp_path)).run()[1]

    assert run({"copy": "S:Missing", "to": "SYS:Storage"}).status != "ok"
    assert run({"copy": "S:Missing", "to": "SYS:Storage", "optional": True},
               {"copy": "S:Here", "to": "SYS:Storage", "optional": True}).status == "ok"
    b = AdfsBackend(str(hdf), part="DH0")
    try:
        assert b.read(["Storage", "Here"]) == b"here\n"
    finally:
        b.close()


def test_run_action_fails_the_step(tmp_path):
    """run: fails the step on a return code of failat (default 10, an error) or
    more, with what the command printed; a warning (5) passes unless failat: 5."""
    from buildhdf.amigafs.adfs import AdfsBackend
    from buildhdf.job import Job

    hdf, target = _system(tmp_path)
    b = AdfsBackend(str(hdf), part="DH0", read_only=False)
    b.write(["S", "Fails"], b"MakeDir SYS:Work/Before\nExecute S:Missing\nMakeDir SYS:Work/After\n")
    b.close()

    def run(*actions):
        return Job({"actions": list(actions), "settings": {"sys": "DH0:"}, "volume": target}, str(tmp_path)).run()[1]

    res = run({"run": "Execute S:Installer"}, {"makedir": "SYS:Work/NotReached"})
    assert res.status == "abort"
    assert res.message == "Execute S:Installer: failed, return code 20 (Execute: System:S/Installer not found)"
    res = run({"run": "Execute S:Fails"})
    assert res.status == "abort" and "return code 20" in res.message
    assert "S:Fails: 'Execute S:Missing' failed returncode 20" in res.message
    assert run({"run": "Execute S:Installer", "failat": 21}).status == "ok"
    assert run({"run": "Delete SYS:Nothing"}).status == "ok"  # 5, a warning
    res = run({"run": "Delete SYS:Nothing", "failat": 5})
    assert res.status == "abort" and "return code 5 (SYS:Nothing: object not found)" in res.message
    with pytest.raises(ValueError, match="failat must be a whole number"):
        run({"run": "Echo x", "failat": "high"})
    b = AdfsBackend(str(hdf), part="DH0")
    try:
        assert b.stat(["Work", "Before"]) is not None and b.stat(["Work", "After"]) is None
        assert b.stat(["Work", "NotReached"]) is None
    finally:
        b.close()
