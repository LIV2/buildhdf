"""Where include files and media are found (search.py)."""

import os

import pytest

from buildhdf import search
from buildhdf.build import Build
from buildhdf.cli import main
from buildhdf.config import ConfigError


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


@pytest.fixture(autouse=True)
def _no_user_dirs(tmp_path, monkeypatch):
    """No include or media folders of the user's own in these tests."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.delenv("BUILDHDF_INCLUDE_PATH", raising=False)
    monkeypatch.delenv("BUILDHDF_MEDIA", raising=False)


def _steps(build):
    return [s.get("name") for s in build.config["step"]]


def test_a_bare_name_finds_the_built_in_include(tmp_path):
    b = Build({"step": [{"include": "xsysinfo"}]}, str(tmp_path))
    assert b.config["step"][0]["url"].endswith("xSysInfo.lha")
    b = Build({"step": [{"include": "xsysinfo.yaml"}]}, str(tmp_path))
    assert b.config["step"][0]["url"].endswith("xSysInfo.lha")


def test_the_search_order(tmp_path, monkeypatch):
    """The including file's folder, the build's, BUILDHDF_INCLUDE_PATH, the user's
    config folder, then the built-in ones: the first one that has it wins."""
    build = tmp_path / "build"
    build.mkdir()
    own = tmp_path / "own"
    user = tmp_path / "config" / "buildhdf" / "include"
    monkeypatch.setenv("BUILDHDF_INCLUDE_PATH", str(own))
    _write(user / "xsysinfo.yaml", "step: [{name: from the config folder}]\n")
    assert _steps(Build({"step": [{"include": "xsysinfo"}]}, str(build))) == ["from the config folder"]
    _write(own / "xsysinfo.yaml", "step: [{name: from the include path}]\n")
    assert _steps(Build({"step": [{"include": "xsysinfo"}]}, str(build))) == ["from the include path"]
    _write(build / "xsysinfo.yaml", "step: [{name: beside the build}]\n")
    assert _steps(Build({"step": [{"include": "xsysinfo"}]}, str(build))) == ["beside the build"]
    # an include's own folder comes first: sub/a.yaml's "include: xsysinfo" is sub/xsysinfo.yaml
    _write(build / "sub" / "a.yaml", "step: [{include: xsysinfo}]\n")
    _write(build / "sub" / "xsysinfo.yaml", "step: [{name: beside the include}]\n")
    assert _steps(Build({"step": [{"include": "sub/a"}]}, str(build))) == ["beside the include"]
    # and a file in another folder finds the build's own when its folder has none
    (build / "sub" / "xsysinfo.yaml").unlink()
    assert _steps(Build({"step": [{"include": "sub/a"}]}, str(build))) == ["beside the build"]


def test_a_missing_include_says_where_it_looked(tmp_path):
    with pytest.raises(ConfigError, match=r"include: nosuch not found; looked in: .*includes"):
        Build({"step": [{"include": "nosuch"}]}, str(tmp_path))
    # the old include/ folder of the examples: the built-in file's name is suggested
    with pytest.raises(ConfigError, match=r"did you mean include: os323\?"):
        Build({"step": [{"include": "include/os323.yaml"}]}, str(tmp_path))


def test_media_are_looked_for_in_the_media_folders(tmp_path, monkeypatch):
    build = tmp_path / "build"
    _write(build / "media" / "Roadshow.lha", "x")
    b = Build({"step": []}, str(build))
    assert b.media("{media}/Roadshow.lha") == str(build / "media" / "Roadshow.lha")
    assert b.media("media/Roadshow.lha") == "media/Roadshow.lha"  # not {media}: left alone
    _write(tmp_path / "data" / "buildhdf" / "media" / "adf" / "x.adf", "x")
    assert b.media("{media}/adf/x.adf") == str(tmp_path / "data" / "buildhdf" / "media" / "adf" / "x.adf")
    env = tmp_path / "env"
    _write(env / "Roadshow.lha", "x")
    monkeypatch.setenv("BUILDHDF_MEDIA", str(env))
    assert b.media("{media}/Roadshow.lha") == str(env / "Roadshow.lha")
    mine = _write(build / "mine" / "Roadshow.lha", "x")
    b = Build({"media": "mine", "step": []}, str(build))
    assert b.media("{media}/Roadshow.lha") == str(mine)
    with pytest.raises(search.MediaError, match=r"\{media\}/nosuch.iso: not found in the media folders: .*mine"):
        b.media("{media}/nosuch.iso")


def test_media_in_steps_options_and_volumes(tmp_path):
    """{media} as the whole of a url:/iso:/image: value, in an include's step, a
    build volume or a path option, becomes the media file before the step runs."""
    _write(tmp_path / "media" / "Pkg.lha", "x")
    _write(tmp_path / "media" / "Key", "x")
    b = Build({"options": {"key": "{media}/Key"}, "step": []}, str(tmp_path))
    step = b._option_paths({"url": "{media}/Pkg.lha", "volume": [{"iso": "{media}/Pkg.lha"}], "host": "{key}"})
    assert step == {"url": str(tmp_path / "media" / "Pkg.lha"),
                    "volume": [{"iso": str(tmp_path / "media" / "Pkg.lha")}],
                    "host": str(tmp_path / "media" / "Key")}
    assert b._absolute({"url": "{media}/Pkg.lha", "name": "P"})["url"] == str(tmp_path / "media" / "Pkg.lha")


def test_media_is_not_an_option_name(tmp_path):
    with pytest.raises(ConfigError, match="media"):
        Build({"options": {"media": "x"}, "step": []}, str(tmp_path))


def test_the_includes_command(tmp_path, capsys):
    _write(tmp_path / "mine.yaml", "# My own: an include beside the build. More.\nstep: []\n")
    _write(tmp_path / "build.yaml", "target: {image: x.hdf}\nstep: []\n")  # a build: not listed
    assert main(["includes", str(tmp_path / "build.yaml")]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].split() == ["mine", "My", "own"]
    assert not any(line.startswith("build ") for line in out)
    names = [line.split()[0] for line in out]
    assert {"os323", "mmulib", "odfilesystem"} <= set(names)
    assert any("AmigaOS 3.2.3 on a new disk" in line for line in out)
    assert main(["includes", "--paths"]) == 0
    assert os.path.join("includes", "os323.yaml") in capsys.readouterr().out


def test_a_job_file_of_the_same_name_is_passed_over(tmp_path):
    """examples/ holds job files named like includes (xsysinfo.yaml): a build there
    that includes xsysinfo gets the include, not the job file."""
    _write(tmp_path / "xsysinfo.yaml", "settings: {script: x}\nstep: []\n")
    b = Build({"step": [{"include": "xsysinfo"}]}, str(tmp_path))
    assert b.config["step"][0]["url"].endswith("xSysInfo.lha")
    _write(tmp_path / "mine.yaml", "settings: {script: x}\n")
    with pytest.raises(ConfigError, match=r"mine.yaml: an included file has only step:"):
        Build({"step": [{"include": "mine"}]}, str(tmp_path))


def test_the_example_builds_load():
    """The example builds find the built-in includes and the repository's media
    folder (media: ../media)."""
    root = os.path.join(os.path.dirname(__file__), "..", "examples")
    for name in ("a1200.yaml", "a4000-32.yaml", "a4000-32-prism.yaml"):
        b = Build.load(os.path.join(root, name))
        assert b.media_dirs()[0] == os.path.abspath(os.path.join(root, "..", "media"))


def test_known_media_are_found_by_their_contents(tmp_path, monkeypatch):
    """A known medium under another name, in a folder below a media folder, is
    found by its size and SHA-1; the hash is kept, and taken again only when the
    file changes."""
    import hashlib

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    data = b"Amiga" * 100
    monkeypatch.setitem(search.KNOWN_MEDIA, "Disk.adf", [(len(data), hashlib.sha1(data).hexdigest())])
    _write(tmp_path / "media" / "other" / "x.adf", "y" * len(data))  # the size fits, the contents don't
    disk = tmp_path / "media" / "other" / "Workbench (1993).adf"
    disk.write_bytes(data)
    b = Build({"step": []}, str(tmp_path))
    assert b.media("{media}/adf/Disk.adf") == str(disk)
    cache = (tmp_path / "cache" / "buildhdf" / "media-sha1.json").read_text()
    assert "Workbench (1993).adf" in cache

    calls = []
    monkeypatch.setattr(search, "hashlib", type("H", (), {"sha1": lambda: calls.append(1) or hashlib.sha1()}))
    assert b.media("{media}/adf/Disk.adf") == str(disk)
    assert calls == []  # from the cache
    os.utime(disk, ns=(1, 1))
    assert b.media("{media}/adf/Disk.adf") == str(disk)
    assert calls  # changed: hashed again
    disk.write_bytes(b"x" * len(data))
    with pytest.raises(search.MediaError):
        b.media("{media}/adf/Disk.adf")


def test_a_real_floppy_under_another_name(tmp_path, monkeypatch):
    from conftest import ADF_DIR

    fonts = ADF_DIR / "amiga-os-310-fonts.adf"
    if not fonts.exists():
        pytest.skip(f"{fonts} not found (set BUILDHDF_ADF_DIR)")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    (tmp_path / "media").mkdir()
    (tmp_path / "media" / "Fonts 3.1.adf").symlink_to(fonts)
    if search._sha1(str(fonts), {}) != search.KNOWN_MEDIA["amiga-os-310-fonts.adf"][0][1]:
        pytest.skip("a different copy of the Fonts floppy")
    found = search.find_media("{media}/adf/amiga-os-310-fonts.adf", [str(tmp_path / "media")])
    assert found == str(tmp_path / "media" / "Fonts 3.1.adf")
