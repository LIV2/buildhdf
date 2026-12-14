import pytest

from buildhdf.errors import ParseError
from buildhdf.parser import Int, List, Str, Sym, find_procedures, parse


def test_atoms():
    nodes = parse('(x 5 -3 $ff %101 "s" \'t\' sym-with-dash **n** @#__#@)')
    items = nodes[0].items
    assert items[0] == Sym("x", 1)
    assert [i.value for i in items[1:5]] == [5, -3, 255, 5]
    assert items[5] == Str("s", 1) and items[6] == Str("t", 1)
    assert [i.name for i in items[7:]] == ["sym-with-dash", "**n**", "@#__#@"]


def test_lone_operators_are_symbols():
    items = parse("(- % $ +)")[0].items
    assert all(isinstance(i, Sym) for i in items)


def test_comments_and_eof_comment():
    nodes = parse("; header\n(a) ; trailing\n(b) ; no newline at end")
    assert [n.items[0].name for n in nodes] == ["a", "b"]


def test_escapes():
    s = parse(r'("a\nb\tc\"d\\e\'f\0g\qh")')[0].items[0].value
    assert s == 'a\nb\tc"d\\e\'f\0g\\qh'


def test_v42_escapes():
    """Installer.guide 1.19 (V42.6): hex, octal, \\h \\v \\b \\f. IBrowse's choices
    start with "\\x1b[2p", proportional type."""
    s = parse(r'("\x1b[2p24bit|\101\x4A|\h\v\b\f|\xZ1|\08")')[0].items[0].value
    assert s == "\x1b[2p24bit|AJ|\t\v\b\f|\\xZ1|\x008"


def test_hard_space_is_not_whitespace():
    s = parse('("x\xa0y")')[0].items[0].value
    assert s == "x\xa0y"
    items = parse("(a\xa0b)")[0].items
    assert len(items) == 1 and items[0].name == "a\xa0b"


def test_quote_ends_symbol():
    items = parse('(cat "a "produkt" b")')[0].items
    assert [type(i) for i in items] == [Sym, Str, Sym, Str]
    assert items[2].name == "produkt"


def test_crlf_and_line_numbers():
    nodes = parse("(a)\r\n(b\r\n c)")
    assert nodes[1].line == 2
    assert nodes[1].items[1].line == 3


def test_empty_form():
    assert parse("(if 1 ( ))")[0].items[2] == List([], 1)


def test_unbalanced():
    with pytest.raises(ParseError):
        parse("(a (b)")
    with pytest.raises(ParseError):
        parse("(a))")
    with pytest.raises(ParseError):
        parse('(a "unterminated)')


def test_find_procedures_nested():
    procs = find_procedures(parse("(if 1 ((procedure P_X a b (+ a b))))"))
    assert list(procs) == ["p_x"]
