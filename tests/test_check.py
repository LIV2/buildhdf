"""buildhdf check (check.py)."""

import os

import pytest

from buildhdf import check
from buildhdf.cli import main


@pytest.fixture(autouse=True)
def _no_user_dirs(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.delenv("BUILDHDF_INCLUDE_PATH", raising=False)
    monkeypatch.delenv("BUILDHDF_MEDIA", raising=False)


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


# ------------------------------------------------------------------ check

def _build_file(tmp_path, extra=""):
    _write(tmp_path / "files" / "note.txt", "hi\n")
    return _write(tmp_path / "b.yaml", f"""
target: {{image: t.hdf, size: 20Mi}}
system: {{model: A1200, cpu: 68020}}
options: {{typo-option: 1, network: none}}
step:
  - name: Needs the CD
    volume: [{{iso: "{{media}}/AmigaOS3.2CD.iso"}}]
    actions: [{{makedir: "DH0:x"}}]
  - name: Only on a 68040
    when: {{cpu: ">=68040"}}
    actions: [{{makedir: "DH0:y"}}]
  - name: Our files
    host: files
    actions: [{{copy: note.txt, to: "DH0:"}}]
  - name: Missing files
    host: nosuch
  - name: A download
    url: https://example.invalid/Pkg.lha
  - include: aminetxduo
{extra}""")


def test_check_reports_without_writing(tmp_path, monkeypatch):
    monkeypatch.setattr(check, "_url_status", lambda url: None if "aminet.net" in url else "HTTP 404")
    path = _build_file(tmp_path)
    rep = check.check_build(str(path))
    text = "\n".join(rep.lines)
    assert "A1200 (AGA), 68020, Kickstart 40.68" in rep.lines[0]
    assert "Only on a 68040" in text and "skipped: when {cpu: '>=68040'}" in text
    assert "stops the build" in text  # aminetxduo's check: it needs network:
    assert any("{media}/AmigaOS3.2CD.iso: not found in the media folders" in p for p in rep.problems)
    assert any(p.endswith("nosuch: not found") for p in rep.problems)
    assert not any("/files" in p for p in rep.problems)  # it is there
    assert any("AmiNetXDuo needs an adapter): AmiNetXDuo sets up a network adapter" in p for p in rep.problems)
    assert any("https://example.invalid/Pkg.lha: HTTP 404" in p for p in rep.problems)
    assert rep.warnings == ["options: typo-option is not used by any step (a typo?)"]
    assert not (tmp_path / "t.hdf").exists()


def test_check_offline_and_clean(tmp_path, monkeypatch, capsys):
    def no_network(url):
        raise AssertionError("--offline went to the network")

    monkeypatch.setattr(check, "_url_status", no_network)
    _write(tmp_path / "media" / "AmigaOS3.2CD.iso", "x")
    path = _build_file(tmp_path)
    rep = check.check_build(str(path), offline=True)
    assert any("example.invalid/Pkg.lha: not in the download cache" in w for w in rep.warnings)
    assert not any("media" in p for p in rep.problems)

    _write(tmp_path / "ok.yaml", 'target: {image: t.hdf}\noptions: {glowicons: false}\n'
                                 'step:\n  - include: os323\n')
    _write(tmp_path / "media" / "AmigaOS-3.2.3.lha", "x")
    monkeypatch.setattr(check, "_url_status", lambda url: None)
    assert main(["check", str(tmp_path / "ok.yaml")]) == 0
    out = capsys.readouterr().out
    assert "check: 0 problems" in out and "AmigaOS 3.2.3" in out
    assert main(["check", str(path)]) == 1
    assert "problems:" in capsys.readouterr().out
