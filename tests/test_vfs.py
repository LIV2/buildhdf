import pytest

from buildhdf.amigafs import VFS, AmigaFSError, HostDirBackend, RamBackend
from buildhdf.amigafs.vfs import split_parts


def make_vfs():
    vfs = VFS()
    vfs.mount(RamBackend("Ram Disk"), "RAM")
    vfs.mount(RamBackend("Workbench"), "DH0")
    vfs.mount(RamBackend("Work"), "DH1")
    return vfs


def test_split_parts():
    assert split_parts("") == []
    assert split_parts("a/b") == ["a", "b"]
    assert split_parts("a/") == ["a"]
    assert split_parts("a//b") == ["b"]
    assert split_parts("a/b//c") == ["a", "c"]
    assert split_parts("/x") == ["x"]


def test_volume_device_and_case():
    vfs = make_vfs()
    vfs.mkdir("Workbench:C")
    vfs.write("dh0:c/Dir", b"x")
    assert vfs.exists("WORKBENCH:C/dir") == 1
    assert vfs.exists("DH0:C") == 2
    assert vfs.expand("dh0:c/dir") == "Workbench:C/Dir"
    with pytest.raises(AmigaFSError) as e:
        vfs.read("Nowhere:x")
    assert e.value.code == 218


def test_assigns_and_multiassign():
    vfs = make_vfs()
    vfs.mkdir("Workbench:Libs")
    vfs.mkdir("Work:MyLibs")
    vfs.write("Work:MyLibs/extra.library", b"e")
    vfs.assign("LIBS", ["Workbench:Libs", "Work:MyLibs"])
    assert vfs.exists("LIBS:extra.library") == 1
    assert [e.name for e in vfs.listdir("LIBS:")] == ["extra.library"]
    vfs.write("LIBS:new.library", b"n")  # created in the first target
    assert vfs.exists("Workbench:Libs/new.library") == 1
    vfs.assign("LIBS", None)
    assert not vfs.is_mounted("LIBS")


def test_relative_paths():
    vfs = make_vfs()
    vfs.mkdir("Work:a/b", parents=True)
    vfs.write("Work:a/b/f", b"1")
    assert vfs.exists("b/f", cwd="Work:a") == 1
    assert vfs.exists("/a/b/f", cwd="Work:a") == 1
    assert vfs.exists(":a", cwd="Work:a/b") == 2


def test_rename_and_delete():
    vfs = make_vfs()
    vfs.mkdir("Work:d")
    vfs.write("Work:d/f", b"1")
    with pytest.raises(AmigaFSError):
        vfs.delete("Work:d")
    vfs.rename("Work:d/f", "Work:g")
    assert vfs.exists("Work:g") == 1 and vfs.exists("Work:d/f") == 0
    vfs.rename("Work:g", "Work:G")
    assert [e.name for e in vfs.listdir("Work:")] == ["d", "G"]
    vfs.delete("Work:d")


def test_copy_entry_across_backends(tmp_path):
    (tmp_path / "src" / "sub").mkdir(parents=True)
    (tmp_path / "src" / "a.txt").write_bytes(b"A")
    (tmp_path / "src" / "sub" / "b.txt").write_bytes(b"B")
    vfs = make_vfs()
    vfs.mount(HostDirBackend(str(tmp_path / "src"), "Src"))
    vfs.copy_entry(vfs.resolve("Src:"), vfs.resolve_create("Work:copy"))
    assert vfs.read("Work:copy/sub/b.txt") == b"B"
    assert vfs.exists("Work:copy/a.txt") == 1


@pytest.fixture
def adf(tmp_path):
    from amitools.fs.ADFSVolume import ADFSVolume
    from amitools.fs.blkdev.BlkDevFactory import BlkDevFactory
    from amitools.fs.FSString import FSString

    path = tmp_path / "test.adf"
    blk = BlkDevFactory().create(str(path))
    vol = ADFSVolume(blk)
    vol.create(FSString("TestDisk"))
    vol.close()
    blk.close()
    return path


def test_adfs_backend_roundtrip(adf):
    from buildhdf.amigafs.adfs import AdfsBackend

    b = AdfsBackend(str(adf), read_only=False)
    assert b.label == "TestDisk"
    vfs = VFS()
    vfs.mount(b, "DF0")
    vfs.mkdir("TestDisk:dir")
    vfs.write("DF0:dir/file", b"hello", protect=0x40, date=1_000_000_000.0, comment="note")
    e = vfs.stat("testdisk:DIR/FILE")
    assert (e.size, e.protect, e.comment) == (5, 0x40, "note")
    assert abs(e.date - 1_000_000_000.0) < 1
    vfs.write("DF0:dir/file", b"replaced")
    assert vfs.read("DF0:dir/file") == b"replaced"
    vfs.rename("DF0:dir/file", "DF0:moved")
    vfs.set_meta("DF0:moved", protect=0x0F)
    free = vfs.free_bytes("DF0:")
    vfs.close()

    b2 = AdfsBackend(str(adf), read_only=True)
    assert b2.read(["moved"]) == b"replaced"
    assert b2.stat(["moved"]).protect == 0x0F
    assert b2.free_bytes() == free
    with pytest.raises(AmigaFSError) as err:
        b2.write(["x"], b"")
    assert err.value.code == 223
    b2.close()


def test_relative_parent_steps():
    assert split_parts("/", ["MMULib", "Install"]) == ["MMULib"]  # a lone "/" is one parent
    assert split_parts("/Libs", ["MMULib", "Install"]) == ["MMULib", "Libs"]
    assert split_parts("//", ["a", "b", "c"]) == ["a"]
    assert split_parts("a//", []) == []
    vfs = make_vfs()
    vfs.mkdir("Work:Pkg/Install", parents=True)
    vfs.mkdir("Work:Pkg/Libs")
    assert vfs.expand("/", cwd="Work:Pkg/Install") == "Work:Pkg"
    assert vfs.exists("/Libs", cwd="Work:Pkg/Install") == 2
