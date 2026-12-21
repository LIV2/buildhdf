"""The step cache: a rebuild restores the image after the last unchanged step."""

import functools
import http.server
import os
import threading
import time

import pytest

from buildhdf import stepcache
from buildhdf.amigafs.adfs import AdfsBackend
from buildhdf.build import Build


@pytest.fixture(autouse=True)
def cache_home(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    return tmp_path / "cache"


def _target(**extra):
    return {"image": "new.hdf", "size": "20Mi", "overwrite": True,
            "partition": [{"name": "DH0", "label": "Work"}], **extra}


def _read(tmp_path, *path):
    t = AdfsBackend(str(tmp_path / "new.hdf"), part="DH0")
    try:
        return t.read(list(path))
    finally:
        t.close()


def _names(tmp_path):
    t = AdfsBackend(str(tmp_path / "new.hdf"), part="DH0")
    try:
        return {e.name for e in t.listdir([])}
    finally:
        t.close()


def _run(cfg, tmp_path, **kw):
    logs = []
    results = Build(cfg, str(tmp_path)).run(log=logs.append, step_cache=True, **kw)
    return results, logs


def _steps(text2="two"):
    return [{"name": "one", "actions": [{"textfile": "Work:one", "text": "one"}]},
            {"name": "two", "actions": [{"textfile": "Work:two", "text": text2}]},
            {"name": "three", "actions": [{"textfile": "Work:three", "text": "{greeting}"}]}]


def test_a_rebuild_runs_only_the_changed_steps(tmp_path):
    cfg = {"target": _target(), "options": {"greeting": "hello"}, "step": _steps()}
    results, _ = _run(cfg, tmp_path)
    assert [(r.status, r.cached) for r in results] == [("ok", False)] * 3
    os.remove(tmp_path / "new.hdf")  # restored from the cache too

    results, logs = _run(cfg, tmp_path)
    assert [r.cached for r in results] == [True] * 3
    assert any("one: from the step cache" in line for line in logs)
    assert _read(tmp_path, "three") == b"hello"

    cfg["step"] = _steps("TWO")  # step two changes: it and step three run
    results, _ = _run(cfg, tmp_path)
    assert [r.cached for r in results] == [True, False, False]
    assert _read(tmp_path, "two") == b"TWO" and _read(tmp_path, "one") == b"one"

    cfg["options"]["greeting"] = "bye"  # an option: only the step using it runs
    results, _ = _run(cfg, tmp_path)
    assert [r.cached for r in results] == [True, True, False]
    assert _read(tmp_path, "three") == b"bye"

    results, _ = _run(cfg, tmp_path, from_step=2)  # from step 2: run again
    assert [r.cached for r in results] == [True, False, False]

    cfg["target"]["size"] = "21Mi"  # another layout: nothing is cached
    results, _ = _run(cfg, tmp_path)
    assert [r.cached for r in results] == [False] * 3


def test_a_changed_input_file_runs_its_step_again(tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    (pkg / "tool").write_text("v1")
    cfg = {"target": _target(),
           "step": [{"name": "first", "actions": [{"makedir": "Work:Tools"}]},
                    {"name": "tool", "host": "pkg", "actions": [{"copy": "tool", "to": "Work:Tools"}]}]}
    _run(cfg, tmp_path)
    assert [r.cached for r in _run(cfg, tmp_path)[0]] == [True, True]
    (pkg / "tool").write_text("v2")
    os.utime(pkg / "tool", (2_000_000_000, 2_000_000_000))
    assert [r.cached for r in _run(cfg, tmp_path)[0]] == [True, False]
    assert _read(tmp_path, "Tools", "tool") == b"v2"


def test_a_failed_step_resumes_there(tmp_path):
    steps = _steps()[:2] + [{"name": "bad", "host": "pkg", "actions": [{"copy": "missing", "to": "Work:"}]}]
    (tmp_path / "pkg").mkdir()
    cfg = {"target": _target(), "step": steps}
    results, _ = _run(cfg, tmp_path)
    assert [r.status for r in results][:2] == ["ok", "ok"] and results[2].status not in ("ok", "exit")
    (tmp_path / "pkg" / "missing").write_text("found")
    results, logs = _run(cfg, tmp_path)
    assert [(r.status, r.cached) for r in results] == [("ok", True), ("ok", True), ("ok", False)]
    assert any("restored from the step cache (after step 2)" in line for line in logs)
    assert _names(tmp_path) >= {"one", "two", "missing"}


def test_assigns_carried_between_steps_come_from_the_cache(tmp_path):
    for n in ("one", "two"):  # each step's package is its own folder
        (tmp_path / f"s{n}").mkdir()
    (tmp_path / "sone" / "one").write_text(
        '(makedir "Work:MUI")\n(makeassign "MUI" "Work:MUI")\n')
    scripts = tmp_path / "stwo"
    (scripts / "two").write_text('(textfile (dest "MUI:x") (append "x"))\n')
    cfg = {"target": _target(),
           "step": [{"name": n, "host": f"s{n}", "settings": {"script": f"s{n}:{n}", "sys": "Work:"}}
                    for n in ("one", "two")]}
    results, _ = _run(cfg, tmp_path)
    assert [r.status for r in results] == ["ok", "ok"], [r.message for r in results]
    (scripts / "two").write_text('(textfile (dest "MUI:y") (append "y"))\n')
    os.utime(scripts / "two", (2_000_000_000, 2_000_000_000))
    results, _ = _run(cfg, tmp_path)
    assert [(r.status, r.cached) for r in results] == [("ok", True), ("ok", False)], [r.message for r in results]
    assert _read(tmp_path, "MUI", "y") == b"y"


def test_no_cache_and_existing_images(tmp_path):
    cfg = {"target": _target(), "options": {"greeting": "hi"}, "step": _steps()}
    Build(cfg, str(tmp_path)).run(log=lambda *a: None)  # without step_cache: nothing kept
    assert not os.path.isdir(stepcache.cache_root())
    cfg["target"]["overwrite"] = False
    with pytest.raises(FileExistsError):
        _run(cfg, tmp_path)
    cfg["target"]["create"] = False
    results, logs = _run(cfg, tmp_path)
    assert "not used for an existing image" in logs[0] and not any(r.cached for r in results)


class _Handler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass


@pytest.fixture
def server(tmp_path):
    www = tmp_path / "www"
    www.mkdir()
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_Handler, directory=str(www)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield www, f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()


def test_a_newer_download_runs_its_step_again(tmp_path, server):
    www, base = server
    (www / "tool").write_bytes(b"\0\0\x03\xf3v1")
    os.utime(www / "tool", (1_000_000_000, 1_000_000_000))
    cfg = {"target": _target(),
           "step": [{"name": "tool", "url": f"{base}/tool", "actions": [{"copy": "tool", "to": "Work:"}]}]}
    _run(cfg, tmp_path)
    assert [r.cached for r in _run(cfg, tmp_path)[0]] == [True]
    (www / "tool").write_bytes(b"\0\0\x03\xf3v2")  # a new release
    os.utime(www / "tool", (1_000_000_100, 1_000_000_100))
    assert [r.cached for r in _run(cfg, tmp_path)[0]] == [False]
    assert _read(tmp_path, "tool") == b"\0\0\x03\xf3v2"


class _SlowHandler(_Handler):
    """Answers after a pause, counting the requests for each path and how many
    were open at once."""
    lock = threading.Lock()
    open_now = 0
    most_open = 0
    requests: dict = {}

    def send_head(self):
        cls = type(self)
        with cls.lock:
            cls.open_now += 1
            cls.most_open = max(cls.most_open, cls.open_now)
            cls.requests[self.path] = cls.requests.get(self.path, 0) + 1
        try:
            time.sleep(0.2)
            return super().send_head()
        finally:
            with cls.lock:
                cls.open_now -= 1


@pytest.fixture
def slow_server(tmp_path):
    www = tmp_path / "www"
    www.mkdir()
    _SlowHandler.requests.clear()
    _SlowHandler.most_open = 0
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_SlowHandler, directory=str(www)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        yield www, f"http://127.0.0.1:{httpd.server_address[1]}"
    finally:
        httpd.shutdown()


def test_the_downloads_are_checked_at_once(tmp_path, slow_server):
    www, base = slow_server
    names = [f"tool{n}" for n in range(6)]
    for n in names + ["other", "fresh"]:
        (www / n).write_bytes(b"\0\0\x03\xf3" + n.encode())
    steps = [{"name": n, "url": f"{base}/{n}", "actions": [{"copy": n, "to": "Work:"}]} for n in names]
    steps.append({"name": "other", "when": {"cpu": 68060}, "url": f"{base}/other",  # not for this machine
                  "actions": [{"copy": "other", "to": "Work:"}]})
    steps.append({"name": "fresh", "url": {"url": f"{base}/fresh", "cache": False},  # always downloaded
                  "actions": [{"copy": "fresh", "to": "Work:"}]})
    cfg = {"target": _target(), "system": {"cpu": 68000}, "step": steps}
    results, logs = _run(cfg, tmp_path)
    assert [r.status for r in results] == ["ok"] * 6 + ["skipped", "ok"], [r.message for r in results]
    at = logs.index("checking 6 downloads for newer files (step cache) ...")
    assert logs[at + 1].startswith("    done (") and logs[at + 1].endswith("s): downloaded " + ", ".join(names))

    (www / "tool3").write_bytes(b"\0\0\x03\xf3new")  # a new release
    os.utime(www / "tool3", (2_000_000_000, 2_000_000_000))
    results, logs = _run(cfg, tmp_path)
    assert logs[logs.index("checking 6 downloads for newer files (step cache) ...") + 1].endswith(": downloaded tool3")
    assert [r.cached for r in results] == [True] * 3 + [False] * 5
    _SlowHandler.requests.clear()
    _SlowHandler.most_open = 0
    results, logs = _run(cfg, tmp_path)
    assert [r.cached for r in results] == [True] * 6 + [False, True]
    at = logs.index("checking 6 downloads for newer files (step cache) ...")
    assert logs[at + 1].startswith("    done (") and logs[at + 1].endswith("s)")  # nothing newer
    # each cached download asked about once, not one after another; the step
    # for another machine not at all
    assert {p: c for p, c in _SlowHandler.requests.items() if p != "/fresh"} == {f"/{n}": 1 for n in names}
    assert _SlowHandler.most_open > 1


def test_no_update_check_uses_the_cached_downloads(tmp_path, slow_server):
    www, base = slow_server
    for n in ("tool", "new"):
        (www / n).write_bytes(b"\0\0\x03\xf3v1")
        os.utime(www / n, (1_000_000_000, 1_000_000_000))
    steps = [{"name": "tool", "url": f"{base}/tool", "actions": [{"copy": "tool", "to": "Work:"}]}]
    cfg = {"target": _target(), "step": steps}
    _run(cfg, tmp_path)
    (www / "tool").write_bytes(b"\0\0\x03\xf3v2")  # a new release, not asked about
    os.utime(www / "tool", (1_000_000_100, 1_000_000_100))
    _SlowHandler.requests.clear()
    results, logs = _run(cfg, tmp_path, update_check=False)
    assert [r.cached for r in results] == [True] and _SlowHandler.requests == {}
    assert "downloads in the download cache are used without checking for newer files" in logs
    assert not any(line.startswith(("checking", "getting")) for line in logs)

    # a step not in the cache runs with the cached file; a download not in the
    # download cache is fetched
    steps[0]["actions"].append({"textfile": "Work:x", "text": "x"})
    steps.append({"name": "new", "url": f"{base}/new", "actions": [{"copy": "new", "to": "Work:"}]})
    results, logs = _run(cfg, tmp_path, update_check=False)
    assert [r.cached for r in results] == [False, False] and _SlowHandler.requests == {"/new": 1}
    assert _read(tmp_path, "tool") == b"\0\0\x03\xf3v1"
    at = logs.index("getting 1 download not in the download cache (step cache) ...")
    assert logs[at + 1].endswith(": downloaded new")

    results, _ = _run(cfg, tmp_path)  # checked again: the new release
    assert [r.cached for r in results] == [False, False] and _read(tmp_path, "tool") == b"\0\0\x03\xf3v2"


def test_downloads_lists_what_inputs_checks():
    step = {"url": "https://example.org/a.lha", "host": "pkg",
            "volume": [{"url": "https://example.org/b.lha"}, {"url": "../media/c.lha"},
                       {"url": "https://example.org/d.lha", "cache": False}],
            "name": "https://example.org/not-a-download.lha"}
    assert stepcache.downloads({"job": step}) == ["https://example.org/a.lha", "https://example.org/b.lha"]


def test_prune_keeps_the_last_chain_of_each_build_within_the_limit(tmp_path):
    img = tmp_path / "img"
    img.write_bytes(b"x" * 100_000)
    a, b = stepcache.StepCache("a.yaml"), stepcache.StepCache("b.yaml")
    for key in ("a1", "a2", "old"):
        a.store(key, str(img), {})
    a.record(["a1", "a2"])  # "old" is in no chain: dropped
    assert set(a.entries()) == {"a1", "a2"}
    b.store("b1", str(img), {"carried": {"MUI": ["DH0:MUI"]}})
    b.record(["b1"])
    assert b.state("b1") == {"carried": {"MUI": ["DH0:MUI"]}}
    assert [name for name, _ in b.builds()] == ["b.yaml", "a.yaml"]
    b.prune(keep=None, limit=150_000)  # too big: the build used longest ago goes
    assert set(b.entries()) == {"b1"}
    stepcache.clean()
    assert b.entries() == {}


def test_sparse_copy(tmp_path):
    src = tmp_path / "src"
    with open(src, "wb") as f:
        f.write(b"head")
        f.seek(5 << 20)
        f.write(b"tail")
    stepcache.sparse_copy(str(src), str(tmp_path / "dst"))
    assert (tmp_path / "dst").read_bytes() == src.read_bytes()


def test_the_manifest_lists_steps_from_the_cache(tmp_path):
    cfg = {"target": _target(), "options": {"greeting": "hello"}, "step": _steps()}
    _run(cfg, tmp_path)
    first = (tmp_path / "new.manifest.txt").read_text().split("\n", 3)[3]
    assert "[1/3] one: ok\n  + DH0:one\n" in first

    cfg["options"]["greeting"] = "bye"  # steps one and two come from the cache
    results, _ = _run(cfg, tmp_path)
    assert [r.cached for r in results] == [True, True, False]
    text = (tmp_path / "new.manifest.txt").read_text().split("\n", 3)[3]
    assert "[1/3] one: ok (from the step cache)\n  + DH0:one\n" in text
    assert "[2/3] two: ok (from the step cache)\n  + DH0:two\n" in text
    assert "[3/3] three: ok\n  + DH0:three\n" in text  # restored as after step two


def test_the_cache_command(capsys):
    from buildhdf.cli import main

    assert main(["cache"]) == 0
    assert "step cache:" in capsys.readouterr().out
    assert main(["cache", "clean"]) == 0
