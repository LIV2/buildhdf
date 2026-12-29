"""Stage 3: AmigaDOS scripts, native IconPos/Copy/Resident, keymaps, vamos."""

import pytest

from test_fs_builtins import make_env, run
from buildhdf.icons import NO_ICON_POSITION, build_drawer_icon, get_positions
from buildhdf.keymaps import build_input_prefs, parse_input_prefs, timings_from_system_configuration


def script(text, vfs=None, call='(set rc (execute "T:s"))', **kw):
    vfs = vfs or make_env()
    vfs.write("T:s", text.encode("latin-1"))
    return run(call, vfs, **kw)


def test_if_else_endif_and_warn():
    it, res, vfs = script("""
Delete Work:nothing QUIET
If WARN
  MakeDir Work:warned
Else
  MakeDir Work:not-warned
EndIf
If NOT EXISTS Work:warned
  MakeDir Work:wrong
EndIf
If EXISTS Src:C/Dir
  If "a" EQ "A"
    MakeDir Work:nested
  EndIf
EndIf
""")
    assert res.status == "ok", res.message
    assert vfs.exists("Work:warned") == 2
    assert vfs.exists("Work:not-warned") == vfs.exists("Work:wrong") == 0
    assert vfs.exists("Work:nested") == 2


def test_skip_lab_quit_failat_and_vars():
    it, res, vfs = script("""
Set n 3
Skip forward
MakeDir Work:skipped
Lab forward
If $n EQ 3 VAL
  MakeDir Work:n$n
EndIf
FailAt 21
Delete Work:missing
MakeDir Work:after-warn
Quit 7
MakeDir Work:never
""")
    assert res.status == "ok", res.message
    assert it.vars["rc"] == 7
    assert vfs.exists("Work:skipped") == 0 and vfs.exists("Work:n3") == 2
    assert vfs.exists("Work:after-warn") == 2 and vfs.exists("Work:never") == 0


def test_failat_stops_script():
    it, res, vfs = script("FailAt 5\nDelete Work:missing\nMakeDir Work:never\n")
    assert it.vars["rc"] == 5 and vfs.exists("Work:never") == 0


def test_key_template_arguments():
    it, res, vfs = script(
        ".KEY NAME/A,DIR/K,ALL/S\n.DEF DIR Work:\nMakeDir <DIR>/<NAME>\nIf \"<ALL>\" EQ \"ALL\"\n  MakeDir <DIR>/all\nEndIf\n",
        call='(execute "T:s" "Thing ALL")',
    )
    assert res.status == "ok", res.message
    assert vfs.exists("Work:Thing") == 2 and vfs.exists("Work:all") == 2


def test_native_copy():
    it, res, vfs = run("""
        (run "Copy Src:Prefs Work:P ALL CLONE QUIET")
        (run "Copy Src:Libs/foo.library TO Work:")
        (run "Copy Src:Prefs/#?.info Work:Icons")
        (set bad (run "Copy Src:nope Work:"))
    """)
    assert res.status == "ok", res.message
    assert sorted(e.name for e in vfs.listdir("Work:P")) == ["Printer", "Printer.info", "Serial"]
    assert vfs.stat("Work:foo.library").protect == 0x20  # protection copied by default
    assert [e.name for e in vfs.listdir("Work:Icons")] == ["Printer.info"]
    assert it.vars["bad"] == 10


def test_native_filenote():
    vfs = make_env()
    it, res, _ = run("""
        (run "Copy Src:Prefs Work:P ALL QUIET")
        (run "c:filenote Work:P/Printer \\"Set up the printer\\"")
        (run "Filenote Work:P/#?.info Icon")
        (set bad (run "Filenote Work:nope x"))
    """, vfs)
    assert res.status == "ok", res.message
    assert vfs.stat("Work:P/Printer").comment == "Set up the printer"
    assert vfs.stat("Work:P/Printer.info").comment == "Icon"
    assert vfs.stat("Work:P/Serial").comment == ""
    assert it.vars["bad"] == 10
    run('(run "Filenote FILE Work:P COMMENT Prefs ALL")', vfs)
    assert {vfs.stat(p).comment for p in ("Work:P", "Work:P/Printer", "Work:P/Serial")} == {"Prefs"}
    run('(run "Filenote Work:P/Serial")', vfs)
    assert vfs.stat("Work:P/Serial").comment == ""


def test_resident_and_iconpos():
    vfs = make_env()
    vfs.mkdir("Work:Tools")
    vfs.write("Work:Tools.info", build_drawer_icon())
    it, res, _ = run("""
        (run "Resident Src:C/Dir PURE" (safe))
        (run "IconPos >NIL: \\"Work:Tools\\"  98 38 DXPOS 480 DYPOS 77 DWIDTH 107 DHEIGHT 199\\n")
    """, vfs)
    assert res.status == "ok", res.message
    assert it.residents == {"dir": "Src:C/Dir"}
    assert get_positions(vfs.read("Work:Tools.info")) == {"x": 98, "y": 38, "dx": 480, "dy": 77, "dw": 107, "dh": 199}
    run('(run "IconPos >NIL: \\"Work:Tools\\" -1 -1")', vfs)
    assert get_positions(vfs.read("Work:Tools.info"))["x"] == NO_ICON_POSITION


def test_input_prefs_roundtrip():
    data = build_input_prefs("gb")
    assert data[:4] == b"FORM" and data[8:12] == b"PREF" and len(data) == 8 + 4 + 8 + 6 + 8 + 44
    p = parse_input_prefs(data)
    assert p["keymap"] == "gb" and p["key_rpt_delay"] == (0, 600000) and p["double_click"] == (1, 20000)
    assert timings_from_system_configuration(b"")["pointer_ticks"] == 1


def _keymap_env():
    vfs = make_env()
    for vol in ("Src", "Work"):
        vfs.mkdir(f"{vol}:Devs/Keymaps", parents=True)
    for name in ("gb", "d", "usa2"):
        vfs.write(f"Src:Devs/Keymaps/{name}", name.encode())
        vfs.write(f"Src:Devs/Keymaps/{name}.info", b"i")
        vfs.write(f"Work:Devs/Keymaps/{name}", name.encode())
        vfs.write(f"Work:Devs/Keymaps/{name}.info", b"i")
    return vfs


def _apply(vfs, cfg):
    from buildhdf.interp import Interpreter
    from buildhdf.keymaps import apply_keymaps
    from buildhdf.parser import parse

    it = Interpreter(parse(""), vfs=vfs, cwd="Work:")
    apply_keymaps(it, dict(cfg, target="Work:"))
    return it


def test_keymaps_default_us_prunes_everything():
    vfs = _keymap_env()
    _apply(vfs, {})
    assert vfs.listdir("Work:Devs/Keymaps") == []
    assert vfs.exists("Work:Prefs/Env-Archive/Sys/input.prefs") == 0


def test_keymaps_select_and_activate():
    vfs = _keymap_env()
    vfs.delete("Work:Devs/Keymaps/d")
    vfs.delete("Work:Devs/Keymaps/d.info")
    _apply(vfs, {"install": ["gb"], "active": "d", "sources": ["Src:Devs/Keymaps"]})
    assert sorted(e.name for e in vfs.listdir("Work:Devs/Keymaps")) == ["d", "d.info", "gb", "gb.info"]
    assert parse_input_prefs(vfs.read("Work:Prefs/Env-Archive/Sys/input.prefs"))["keymap"] == "d"


def test_keymaps_missing_source():
    from buildhdf.amigafs import AmigaFSError

    vfs = _keymap_env()
    with pytest.raises(AmigaFSError):
        _apply(vfs, {"active": "f", "sources": ["Src:Devs/Keymaps"]})
