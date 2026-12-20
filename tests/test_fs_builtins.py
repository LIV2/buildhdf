"""Filesystem statements against RAM volumes."""

import pytest

from buildhdf.amigafs import VFS, RamBackend
from buildhdf.answers import Answers
from buildhdf.builtins_fs import apply_protect_string, update_user_startup
from buildhdf.icons import WB_DRAWER, build_drawer_icon, parse_icon_header
from buildhdf.interp import Interpreter
from buildhdf.parser import parse


def make_env():
    vfs = VFS()
    ram = RamBackend()
    vfs.mount(ram, "RAM")
    ram.mkdir(["ENV"])
    ram.mkdir(["T"])
    vfs.assign("ENV", "RAM:ENV")
    vfs.assign("T", "RAM:T")
    src = vfs.mount(RamBackend("Src"), "DF0")
    vfs.mount(RamBackend("Work"), "DH0")
    src.mkdir(["C"])
    src.write(["C", "Dir"], b"cmd")
    src.write(["Disk.info"], b"icon")
    src.mkdir(["Locale"])
    src.write(["Locale", "x.catalog"], b"cat")
    src.mkdir(["Libs"])
    src.write(["Libs", "foo.library"], b"\0\0$VER: foo.library 40.5 (1.1.94)\0", protect=0x20)
    src.mkdir(["Prefs"])
    src.write(["Prefs", "Printer"], b"p")
    src.write(["Prefs", "Printer.info"], b"pi")
    src.write(["Prefs", "Serial"], b"s")
    return vfs


def run(src, vfs=None, settings=None, **kw):
    vfs = vfs or make_env()
    it = Interpreter(parse(src), vfs=vfs, answers=Answers(settings=settings or {}), cwd="Src:", **kw)
    return it, it.run(), vfs


def test_exists_getsize_makedir():
    it, res, vfs = run("""
        (set a (exists "Src:C/Dir")) (set b (exists "Src:C")) (set c (exists "Src:nope"))
        (set d (exists "Nowhere:x" (noreq)))
        (set s (getsize "C/Dir"))
        (makedir "Work:New/Deep")
    """)
    assert res.status == "ok", res.message
    assert [it.vars[k] for k in "abcds"] == [1, 2, 0, 0, 3]
    assert vfs.exists("Work:New/Deep") == 2


def test_copyfiles_volume_with_pattern():
    it, res, vfs = run('(copyfiles (source "Src:") (dest "Work:") (pattern "~(Locale)"))')
    assert res.status == "ok", res.message
    names = sorted(e.name for e in vfs.listdir("Work:"))
    assert names == ["C", "Disk.info", "Libs", "Prefs"]
    assert vfs.read("Work:C/Dir") == b"cmd"
    assert vfs.stat("Work:Libs/foo.library").protect == 0x20  # cloned


def test_copyfiles_single_file_newname_and_infos():
    it, res, vfs = run("""
        (copyfiles (source "Src:Prefs/Printer") (dest "Work:P") (infos))
        (copyfiles (source "Src:Prefs/Serial") (dest "Work:S") (newname "Startup-Sequence"))
    """)
    assert res.status == "ok", res.message
    assert vfs.exists("Work:P/Printer") == 1 and vfs.exists("Work:P/Printer.info") == 1
    assert vfs.read("Work:S/Startup-Sequence") == b"s"


def test_copyfiles_choices_files_and_missing_source():
    it, res, vfs = run("""
        (copyfiles (source "Src:Prefs") (dest "Work:P") (choices "Printer") (infos))
        (copyfiles (source "Src:missing") (dest "Work:X") (optional "nofail"))
    """)
    assert res.status == "ok", res.message
    assert sorted(e.name for e in vfs.listdir("Work:P")) == ["Printer", "Printer.info"]
    _, res, _ = run('(copyfiles (source "Src:missing") (dest "Work:X"))')
    assert res.status == "error" and res.code == 4


def test_copy_over_protected_file():
    vfs = make_env()
    vfs.mkdir("Work:C")
    vfs.write("Work:C/Dir", b"old", protect=0x01)  # delete-protected
    _, res, _ = run('(copyfiles (source "Src:C/Dir") (dest "Work:C"))', vfs)
    assert res.status == "error"
    _, res, _ = run('(copyfiles (source "Src:C/Dir") (dest "Work:C") (optional "force"))', vfs)
    assert res.status == "ok" and vfs.read("Work:C/Dir") == b"cmd"


def test_delete_rename_foreach():
    vfs = make_env()
    it, res, _ = run("""
        (copyfiles (source "Src:Prefs") (dest "Work:Prefs") (all))
        (set r (delete "Work:does-not-exist"))
        (delete "Work:Prefs/Serial")
        (set n (foreach "Work:Prefs" "~(#?.info)" (rename (tackon "Work:Prefs" @each-name) (tackon "Work:" @each-name))))
        (set bad (rename "Work:nope" "Work:x"))
    """, vfs)
    assert res.status == "ok", res.message
    assert it.vars["r"] == 0 and it.vars["n"] == 1 and it.vars["bad"] == 0
    assert vfs.exists("Work:Printer") == 1 and vfs.exists("Work:Prefs/Serial") == 0


def test_delete_infos_takes_the_icon():
    vfs = make_env()
    work = vfs.resolve("Work:", "").backend
    work.write(["Altais"], b"mon")
    work.write(["Altais.info"], b"icon")
    work.write(["Keep"], b"x")
    work.write(["Keep.info"], b"icon")
    work.write(["Lone.info"], b"icon")
    it, res, _ = run("""
        (delete "Work:Altais" (infos))
        (delete "Work:Keep")
        (set r (delete "Work:Lone" (infos)))
    """, vfs)
    assert res.status == "ok", res.message
    assert vfs.exists("Work:Altais") == 0 and vfs.exists("Work:Altais.info") == 0
    assert vfs.exists("Work:Keep") == 0 and vfs.exists("Work:Keep.info") == 1
    assert it.vars["r"] == 1 and vfs.exists("Work:Lone.info") == 0  # an icon left on its own


def test_protect():
    assert apply_protect_string(0, "+s") == 0x40
    assert apply_protect_string(0, "-d") == 0x01
    assert apply_protect_string(0, "+s-e") == 0x42
    assert apply_protect_string(0x0F, "+e") == 0x0D  # the (override $0f) example
    assert apply_protect_string(0, "rwed") == 0
    assert apply_protect_string(0, "re") == 0x05
    it, res, vfs = run("""
        (copyfiles (source "Src:C/Dir") (dest "Work:"))
        (protect "Work:Dir" "+s")
        (set p (protect "Work:Dir"))
        (protect "Work:Dir" "+e" (override $0f))
        (set q (protect "Work:Dir"))
        (set none (protect "Work:nope"))
    """)
    assert res.status == "ok", res.message
    assert (it.vars["p"], it.vars["q"], it.vars["none"]) == (0x40, 0x0D, -1)


def test_textfile_order():
    it, res, vfs = run("""
        (textfile (dest "Work:out") (include "Src:Prefs/Serial") (append "\\nline\\n") (include "Src:Prefs/Printer"))
    """)
    assert res.status == "ok", res.message
    assert vfs.read("Work:out") == b"s\nline\np"


def test_user_startup_editing():
    t = update_user_startup("", "App", "Assign App: Work:App")
    assert t == ";BEGIN App\nAssign App: Work:App\n;END App\n"
    t2 = update_user_startup("echo hi\n" + t + "rest\n", "app", "Assign App: DH1:App\n")
    assert t2 == "echo hi\n;BEGIN app\nAssign App: DH1:App\n;END app\nrest\n"
    vfs = make_env()
    vfs.mkdir("Work:S")
    vfs.write("Work:S/Startup-Sequence", b"C:LoadWB\nEndCLI\n")
    vfs.assign("S", "Work:S")
    _, res, _ = run('(startup "MyApp" (command "Assign MyApp: Work:MyApp\\n"))', vfs)
    assert res.status == "ok", res.message
    assert b";BEGIN MyApp\nAssign MyApp: Work:MyApp\n;END MyApp\n" == vfs.read("S:User-Startup")
    assert b"execute S:User-Startup" in vfs.read("S:Startup-Sequence")


def test_startup_confirmation_can_be_declined():
    """With a (prompt), startup's change is confirmed in expert mode only (Installer
    1.24 docs): an answer of no leaves S:User-Startup alone; below expert it needs
    always: true."""
    script = '(startup "App" (prompt "Add App to your User-Startup?") (help "h") (command "Run App\\n"))'
    for level, rules, written in ((2, [], True), (2, [{"function": "startup", "value": False}], False),
                                  (1, [{"function": "startup", "value": "no"}], True),
                                  (1, [{"function": "startup", "value": "no", "always": True}], False)):
        vfs = make_env()
        vfs.mkdir("Work:S")
        vfs.assign("S", "Work:S")
        it = Interpreter(parse(script), vfs=vfs, cwd="Src:",
                         answers=Answers.from_dict({"answer": rules, "settings": {"user-level": level}}))
        res = it.run()
        assert res.status == "ok", res.message
        assert vfs.exists("S:User-Startup") == written, (level, rules)
        assert [(q.function, q.shown) for q in it.questions] == [("startup", level >= 2)]


def test_getversion_and_copylib():
    vfs = make_env()
    it, res, _ = run("""
        (set v (getversion "Src:Libs/foo.library"))
        (copylib (source "Src:Libs/foo.library") (dest "Work:Libs"))
    """, vfs)
    assert res.status == "ok", res.message
    assert it.vars["v"] == (40 << 16) | 5
    vfs.write("Work:Libs/foo.library", b"$VER: foo.library 41.1 (1.1.95)")
    _, res, _ = run('(copylib (source "Src:Libs/foo.library") (dest "Work:Libs"))', vfs)
    assert vfs.read("Work:Libs/foo.library").startswith(b"$VER: foo.library 41.1")  # newer kept


def test_run_internal_commands_and_redirection():
    it, res, vfs = run("""
        (run "Resident Src:C/Dir PURE" (safe))
        (run (cat "Src:C/GuessBootDev >ENV:BootDev Src:") (safe))
        (set bd (getenv "BootDev"))
        (set rc (run "Src:C/Check2090" (safe)))
        (copyfiles (source "Src:Prefs") (dest "Work:Prefs") (all))
        (run "list \\"Work:\\" PAT=#?.info ALL LFORMAT \\"IconPos >NIL: *\\"%p%n*\\" -1 -1\\" >T:InstallTemp")
        (run "Delete QUIET ALL \\"Work:Prefs\\"")
    """, settings={"boot-dev": "DH0:"})
    assert res.status == "ok", res.message
    assert it.vars["bd"] == "DH0:\n" and it.vars["rc"] == 0
    assert vfs.read("T:InstallTemp") == b'IconPos >NIL: "Work:Prefs/Printer.info" -1 -1\n'
    assert vfs.exists("Work:Prefs") == 0


def test_assign_command_is_kept():
    """An Assign in a script changes buildhdf's assigns, so later commands (vamos
    ones too) see it: under vamos it would end with that process (MagicWB's
    'Assign Magic: ""' then 'Magic:Programs/IconUpdate')."""
    vfs = make_env()
    vfs.write("T:s", b'Assign Magic: ""\nAssign Both: Src:C\nAssign Both: Src:Prefs ADD\n'
                     b"Assign Gone: Src:\nAssign Gone:\n")
    it, res, _ = run("""
        (set a (run "Execute T:s"))
        (set b (run "Assign Magic: EXISTS"))
        (set c (run "Assign Nope: EXISTS"))
        (set d (run "Assign Nope: Src:Missing"))
        (set e (exists "Magic:C/Dir"))
        (run "Assign Both: Src:C REMOVE")
    """, vfs)
    assert res.status == "ok", res.message
    assert (it.vars["a"], it.vars["b"], it.vars["c"], it.vars["d"], it.vars["e"]) == (0, 0, 5, 10, 1)
    assert vfs.assigns["magic"] == ["Src:"]  # "" is the current directory
    assert vfs.assigns["both"] == ["Src:Prefs"]
    assert "gone" not in vfs.assigns and "nope" not in vfs.assigns


def test_list_patterns_files_and_lformat():
    """A pattern in the path, a single file, %S%S (path then name), %F (the full
    path) and the other LFORMAT codes; NODATES is a switch, not a path."""
    vfs = make_env()
    vfs.assign("Prf", "Src:Prefs")
    it, res, _ = run("""
        (run "List >T:a Src:Prefs/#?.info LFORMAT \\"IU %n *\\"%s%s*\\"\\"")
        (run "List >T:b Src:Prefs/Printer NOHEAD NODATES")
        (run "List >T:c Prf: LFORMAT %p%n|%f%n PAT=S#?")
        (run "List Src:Prefs/Pr#? LFORMAT \\"%a %l %m %e %s\\" TO T:d")
    """, vfs)
    assert res.status == "ok", res.message
    assert vfs.read("T:a") == b'IU Printer.info "Src:Prefs/Printer.info"\n'
    assert vfs.read("T:b").split() == [b"Printer", b"1"]
    assert vfs.read("T:c") == b"Prf:Serial|Src:Prefs/Serial\n"
    assert sorted(vfs.read("T:d").decode().splitlines()) == ["----rwed 1 Printer  Printer", "----rwed 2 Printer info Printer.info"]


def test_execute_from_a_script_shares_failat():
    """Execute from a script joins the two into one command sequence: the FailAt
    level carries in (MagicWB: "FailAt 21", then "Execute ram:MWB", whose lines
    may fail) and back out."""
    vfs = make_env()
    vfs.write("T:inner", b"Assign Bad: Work:Missing\nMakeDir Work:AfterFailure\n")
    vfs.write("T:outer", b"FailAt 21\nExecute T:inner\nMakeDir Work:Outer\n")
    vfs.write("T:strict", b"Execute T:inner\nMakeDir Work:NotReached\n")
    vfs.write("T:setfa", b"FailAt 21\n")
    vfs.write("T:back", b"Execute T:setfa\nAssign Bad: Work:Missing\nMakeDir Work:Carried\n")
    it, res, _ = run("""
        (set a (run "Execute T:outer"))
        (set b (run "Execute T:strict"))
        (set c (run "Execute T:back"))
    """, vfs)
    assert res.status == "ok", res.message
    assert vfs.exists("Work:AfterFailure") == 2 and vfs.exists("Work:Outer") == 2 and it.vars["a"] == 0
    assert vfs.exists("Work:NotReached") == 0 and it.vars["b"] == 10
    assert vfs.exists("Work:Carried") == 2 and it.vars["c"] == 0


def test_execute_runs_lines_and_skips_unknown():
    vfs = make_env()
    vfs.write("T:script", b"; comment\nMakeDir Work:FromScript\nUpdateWBFiles\n")
    it, res, _ = run('(set rc (execute "T:script"))', vfs)
    assert res.status == "ok", res.message
    assert vfs.exists("Work:FromScript") == 2
    assert any(k == "skipped" and "UpdateWBFiles" in t for k, t in it.events)


def test_askdisk_and_makeassign():
    it, res, vfs = run("""
        (askdisk (prompt "Insert Src") (dest "Src") (newname "Src3.1"))
        (set a (exists "Src3.1:C/Dir"))
        (makeassign "Src3.1")
        (set b (exists "Src3.1:C/Dir"))
        (makeassign "NEWWB" "Work:")
        (set c (getassign "NEWWB"))
    """)
    assert res.status == "ok", res.message
    assert (it.vars["a"], it.vars["b"], it.vars["c"]) == (1, 0, "Work:")
    _, res, _ = run('(askdisk (dest "Missing"))')
    assert res.status == "abort" and "Missing" in res.message


def test_expandpath_getdevice_getdiskspace():
    it, res, _ = run("""
        (set e (expandpath "DF0:c/dir"))
        (set x (expandpath "DF0:nope"))
        (set d (getdevice "DH0:"))
        (set s (getdiskspace "Work:"))
    """)
    assert res.status == "ok", res.message
    assert (it.vars["e"], it.vars["x"], it.vars["d"]) == ("Src:C/Dir", "", "DH0")  # device name
    assert it.vars["s"] > 0


def test_pretend_changes_nothing():
    it, res, vfs = run('(makedir "Work:X") (copyfiles (source "Src:C") (dest "Work:C") (all)) (makedir "Work:Y" (safe))', pretend=True)
    assert res.status == "ok"
    assert vfs.exists("Work:X") == 0 and vfs.exists("Work:C") == 0 and vfs.exists("Work:Y") == 2
    assert sum(1 for k, _ in it.events if k == "pretend") == 2


def test_makedir_infos_creates_drawer_icon():
    it, res, vfs = run('(makedir "Work:Storage" (infos))')
    assert res.status == "ok", res.message
    hdr = parse_icon_header(vfs.read("Work:Storage.info"))
    assert hdr["magic"] == 0xE310 and hdr["type"] == WB_DRAWER and hdr["width"] == 32
    assert len(build_drawer_icon()) == 78 + 56 + 20 + 2 * 16 * 4 + 6


def test_makedir_infos_of_a_volume_makes_no_icon():
    """(makedir "Work:" (infos)): a volume's icon is Disk.info, not Work:.info."""
    it, res, vfs = run('(makedir "Work:" (infos))\n(makedir "Work:Net/" (infos))')
    assert res.status == "ok", res.message
    assert vfs.exists("Work:.info") == 0 and vfs.exists("Work:Net.info") == 1


@pytest.mark.parametrize("line,cmd,args,out", [
    ('IconPos >NIL: "Work:a b" 1 2\n', "IconPos", ["Work:a b", "1", "2"], "NIL:"),
    ('C:GuessBootDev >ENV:BootDev Install3.1:', "C:GuessBootDev", ["Install3.1:"], "ENV:BootDev"),
    ('list "x" LFORMAT "a *"%p*" b" >T:t', "list", ["x", "LFORMAT", 'a "%p" b'], "T:t"),
])
def test_command_line_parsing(line, cmd, args, out):
    from buildhdf.amigados import parse_command_line

    cl = parse_command_line(line)
    assert (cl.command, cl.args, cl.stdout) == (cmd, args, out)


def _load_file(code: bytes, extra_hunks: bytes = b"") -> bytes:
    import struct

    code += b"\0" * (-len(code) % 4)
    nh = 2 if extra_hunks else 1
    out = struct.pack(">IIIII", 0x3F3, 0, nh, 0, nh - 1) + struct.pack(">I", len(code) // 4) * nh
    out += struct.pack(">II", 0x3E9, len(code) // 4) + code
    out += struct.pack(">IIII", 0x3EC, 1, 0, 2) + struct.pack(">I", 0) + struct.pack(">I", 0x3F2)
    return out + extra_hunks


def _romtag(at: int, version: int, idptr: int) -> bytes:
    import struct

    return (struct.pack(">HII", 0x4AFC, at, 0) + bytes([0x80, version, 9, 0])
            + struct.pack(">III", 0, idptr, 0))


def test_getversion_reads_the_romtag():
    """3.2's mathieeedoubbas.library has no $VER and its ID string has no
    ".library": the version comes from its RomTag, as the Installer reads it."""
    from buildhdf.amigados import file_version

    code = b"\x70\xff\x4e\x75" + _romtag(4, 47, 30) + b"mathieeedoubbas 47.2 (27.4.2020)\r\n\0"
    assert file_version(_load_file(code)) == (47, 2)
    # a 0x4AFC that doesn't point to itself is not a RomTag
    fake = b"\x70\xff\x4e\x75" + _romtag(99, 47, 30) + b"x 47.2 (1.1.2020)\0"
    assert file_version(_load_file(fake)) is None
    # the ID string elsewhere: the revision comes from $VER when the version agrees
    code = b"\x70\xff\x4e\x75" + _romtag(4, 45, 9999) + b"$VER: mmu.library 45.12 (1.1.2020)\0"
    assert file_version(_load_file(code)) == (45, 12)


def test_redirection_with_a_space_and_unsetenv():
    """VisualPrefs' installer runs "SPatch > NIL: -o…": "> NIL:" is a redirection,
    not two arguments. UnSetEnv is a Shell built-in (not in C:)."""
    from buildhdf.amigados import parse_command_line

    cl = parse_command_line("InstallTools/SPatch > NIL: -oRAM:VP_0x0 -pX.pch RAM:VP_000")
    assert (cl.command, cl.args, cl.stdout, cl.append) == ("InstallTools/SPatch", ["-oRAM:VP_0x0", "-pX.pch", "RAM:VP_000"], "NIL:", False)
    cl = parse_command_line('Sort < in.txt >> "RAM:out file"')
    assert (cl.args, cl.stdin, cl.stdout, cl.append) == ([], "in.txt", "RAM:out file", True)
    assert parse_command_line('Echo ">"').args == [">"]  # quoted: an argument
    it, res, vfs = run("""
        (run "setenv installvp_vp 1")
        (set a (getenv "installvp_vp"))
        (run "unsetenv installvp_vp")
        (run "unsetenv never_set")
        (set b (getenv "installvp_vp"))
    """)
    assert res.status == "ok", res.message
    assert (it.vars["a"], it.vars["b"]) == ("1", "")
    assert not [t for k, t in it.events if k == "warning"]


def test_getsum_adds_longwords():
    """(getsum): the big-endian longwords added up modulo 2^32, as a signed number;
    a short last longword is padded with zeroes."""
    vfs = make_env()
    vfs.write("Work:a", b"\x00\x00\x00\x01\x00\x00\x00\x02")
    vfs.write("Work:b", b"\x00\x00\x00\x01\x02")  # 1 + $02000000
    vfs.write("Work:c", b"\xff\xff\xff\xff\x00\x00\x00\x02")  # wraps to 1
    vfs.write("Work:d", b"\x80\x00\x00\x00")
    vfs.write("Work:e", b"")
    it, res, _ = run('(set a (getsum "Work:a")) (set b (getsum "Work:b")) (set c (getsum "Work:c"))'
                     '(set d (getsum "Work:d")) (set e (getsum "Work:e"))', vfs)
    assert res.status == "ok", res.message
    assert [it.vars[k] for k in "abcde"] == [3, 0x02000001, 1, -0x80000000, 0]


def test_getsum_missing_file_stops():
    _, res, _ = run('(getsum "Work:nope")')
    assert res.status == "error" and "nope" in res.message


def test_getsum_matches_showconfigenh():
    """ShowConfigEnh's installer (Aminet util/sys/ShowConfigEnh.lha) knows the 3.1
    ShowConfig 40.2 by its sum, 1381896957."""
    from conftest import ADF_DIR, read_adf_file
    from buildhdf.builtins_fs import file_sum

    adf = ADF_DIR / "amiga-os-310-extras.adf"
    if not adf.exists():
        pytest.skip(f"{adf} not found (set BUILDHDF_ADF_DIR)")
    assert file_sum(read_adf_file(adf, "Tools/ShowConfig")) == 1381896957


def test_rexx_without_a_rule_stops():
    """buildhdf has no ARexx: without a command: rule, (rexx) stops the step and
    names the line a rule should match."""
    _, res, _ = run('(rexx "Src:Setup.rexx" "QUIET")')
    assert res.status == "error"
    assert "rx Src:Setup.rexx QUIET" in res.message and "command:" in res.message


def test_rexx_takes_a_command_rule():
    rules = [{"match": r"^rx \S*Setup\.rexx", "rc": 5, "output": "done\n", "env": {"SetupDone": "1"}}]
    it, res, vfs = run('(set r (rexx "Src:Setup.rexx" "QUIET"))', settings={"_command_rules": rules})
    assert res.status == "ok", res.message
    assert it.vars["r"] == 5
    assert vfs.read("ENV:SetupDone") == b"1"
    assert ("rexx", "rx Src:Setup.rexx QUIET") in it.events


def test_rexx_rule_cannot_run_it():
    rules = [{"match": r"^rx ", "run": True}]
    _, res, _ = run('(rexx "Src:Setup.rexx")', settings={"_command_rules": rules})
    assert res.status == "error" and "can't run ARexx" in res.message


def test_rexx_pretend():
    it, res, _ = run('(set r (rexx "Src:Setup.rexx"))', pretend=True)
    assert res.status == "ok" and it.vars["r"] == 0
    assert ("pretend", "rx Src:Setup.rexx") in it.events
