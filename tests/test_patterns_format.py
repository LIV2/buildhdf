import pytest

from buildhdf.patterns import match
from buildhdf.rawdofmt import rawdofmt


@pytest.mark.parametrize(
    "pattern,name,expected",
    [
        ("#?", "anything", True),
        ("#?", "", True),
        ("#?.info", "Disk.info", True),
        ("#?.info", "Disk.INFO", True),
        ("#?.info", "Disk.info.bak", False),
        ("~(#?.info)", "Disk.info", False),
        ("~(#?.info)", "Disk", True),
        ("~(Locale)", "Locale", False),
        ("~(Locale)", "locale", False),
        ("~(Locale)", "Libs", True),
        ("(%|usa[23]|gb#?)", "usa2", True),
        ("(%|usa[23]|gb#?)", "usa1", False),
        ("(%|usa[23]|gb#?)", "gb", True),
        ("(%|CalComp_#?|HP#?)", "HP_LaserJet", True),
        ("(%|CalComp_#?|HP#?)", "Epson", False),
        ("(d|d.info)", "d.info", True),
        ("(hd|bru)#?", "HDToolBox", True),
        ("(hd|bru)#?", "BRUtab", True),
        ("a?c", "abc", True),
        ("a?c", "ac", False),
        ("#a", "aaa", True),
        ("[a-c]x", "bx", True),
        ("[~a-c]x", "bx", False),
        ("'#x", "#x", True),
        ("*.txt", "a.txt", True),
    ],
)
def test_patterns(pattern, name, expected):
    assert match(pattern, name) is expected


def test_rawdofmt():
    assert rawdofmt("My name is %s and I am %ld years old", ["Mary", 5]) == "My name is Mary and I am 5 years old"
    assert rawdofmt("%d/%lu/%lx/%04lX", [-1, -1, 255, 255]) == "-1/4294967295/ff/00FF"
    assert rawdofmt("[%-5s][%5s][%.2s]", ["ab", "ab", "abcd"]) == "[ab   ][   ab][ab]"
    assert rawdofmt("100%%", []) == "100%"
    assert rawdofmt("%s|%ld", []) == "|0"  # sloppy: missing args
    assert rawdofmt("%s", ["a\0b"]) == "a"
