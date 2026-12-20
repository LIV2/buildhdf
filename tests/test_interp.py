import pytest

from conftest import ev, run_script
from buildhdf.errors import ScriptError


# ---------------------------------------------------------------- values


@pytest.mark.parametrize(
    "src,expected",
    [
        ("(+ 1 2 3)", 6),
        ("(+)", 0),
        ("(- 10 4)", 6),
        ("(- 5)", -5),
        ("(* 2 3 4)", 24),
        ("(/ 7 2)", 3),
        ("(/ -7 2)", -3),  # truncates toward zero, like C
        ("(+ $7fffffff 1)", -2147483648),  # 32-bit wrap
        ("(+ \"12abc\" 1)", 13),  # atol
        ("(+ \"abc\")", 0),
        ("(shiftleft 1 16)", 65536),
        ("(shiftright -1 28)", 15),  # logical shift
        ("(shiftrght 256 4)", 16),
        ("(bitand 12 10)", 8),
        ("(bitor 12 10)", 14),
        ("(bitxor 12 10)", 6),
        ("(bitor 0 1 2 4 8)", 15),  # AHI's installer gives more than two
        ("(bitand 15 14 7)", 6),
        ("(bitxor 1 2 3)", 0),
        ("(bitnot 0)", -1),
        ("(in 5 0)", 1),
        ("(in 5 1)", 0),
        ("(in 5 0 2)", 5),
        ("(IN 4 2)", 4),  # case-insensitive names
        ("(and 1 \"x\")", 1),
        ("(and 1 \"\")", 0),
        ("(or 0 0)", 0),
        ("(xor 1 1)", 0),
        ("(not \"\")", 1),
        ("(not \"0\")", 0),  # "0" is a non-empty string: true
    ],
)
def test_math_logic(src, expected):
    assert ev(src) == expected


def test_division_by_zero():
    with pytest.raises(ScriptError) as e:
        ev("(/ 1 0)")
    assert e.value.code == 5


@pytest.mark.parametrize(
    "src,expected",
    [
        ('(= "abc" "abc")', 1),
        ('(= "abc" "ABC")', 0),  # string comparison is case-sensitive
        ('(= "60" 60)', 1),
        ('(= "0" 0)', 1),
        ('(< "" 0)', 1),  # empty string is less than any number
        ('(> "abc" 99)', 1),  # non-numeric string is greater
        ("(= x 0)", 1),  # unset compares as 0
        ("(<> 1 2)", 1),
        ("(>= 2 2)", 1),
        ("(= 5)", 1),  # single argument accepted
    ],
)
def test_compare(src, expected):
    assert ev(src) == expected


def test_true_false_predefined():
    assert ev("(set a TRUE) (= a TRUE)") == 1
    assert ev("(set a FALSE) (= a TRUE)") == 0
    assert ev("(+ TRUE True true)") == 3


# ---------------------------------------------------------------- strings


@pytest.mark.parametrize(
    "src,expected",
    [
        ('(cat "a" 1 "b" x)', "a1b"),
        ('(substr "Hello" 1 3)', "ell"),
        ('(substr "Hello" 2)', "llo"),
        ('(substr "Hi" 5)', ""),
        ('(strlen "hello")', 5),
        ("(strlen 123)", 0),
        ('(tackon "Work:" "x")', "Work:x"),
        ('(tackon "Work:a" "x")', "Work:a/x"),
        ('(tackon "Work:a/" "x")', "Work:a/x"),
        ('(tackon "" "x")', "x"),
        ('(tackon "a" "")', "a"),
        ('(tackon "a" "B:c")', "B:c"),
        ('(fileonly "A:BC/def/gh")', "gh"),
        ('(pathonly "A:BC/def/gh")', "A:BC/def"),
        ('(pathonly "A:gh")', "A:"),
        ('(pathonly "gh")', ""),
        ('(pathonly (pathonly "Install3.1:Install/English.info"))', "Install3.1:"),
        ('(patmatch "#?.info" "Disk.info")', 1),
        ('("%s is %ld" "x" 5)', "x is 5"),
        ('(set f "v=%ld") (f 7)', "v=7"),  # a variable holding a format string
    ],
)
def test_strings(src, expected):
    assert ev(src) == expected


# ---------------------------------------------------------------- control


def test_if_and_blocks():
    assert ev("(if 1 2 3)") == 2
    assert ev("(if 0 2 3)") == 3
    assert ev("(if 0 2)") == 0
    assert ev('(if 0 "a")') == ""
    assert ev("(if 1 ((set a 1) (set b 2)))") == 2
    assert ev("(if 1 ( ))") == 0
    assert ev("(if (= 1 1))") == 0


def test_if_evaluates_only_selected_branch():
    assert ev("(set a 0) (if 1 (set a 1) (set a 2)) a") == 1


def test_while_select_loop():
    src = """
    (set n 0) (set out "")
    (while (set f (select n "a" "b" "c" ""))
        ((set n (+ n 1)) (set out (cat out f))))
    out
    """
    assert ev(src) == "abc"


def test_select_evaluates_only_selected():
    assert ev("(set a 0) (select 1 (set a 1) (set a 2)) a") == 2
    assert ev("(select 9 1 2)") == 0


def test_until_is_tested_first():
    """As in Installer 43.3 and InstallerLG (cases from its test/test.until)."""
    assert ev("(set n 5) (until 1 (set n (+ n 1))) n") == 5  # the body never runs
    assert ev("(set n 0) (until (= n 3) (set n (+ n 1))) n") == 3
    assert ev("(procedure dec (set i (+ i 1))) (set i 0) (until (> (dec) 4)) i") == 5
    assert ev("(set a 1) (until (> a 1) (set a (+ a 1)) (set a (+ a 1))) a") == 3
    assert ev("(set a 1) (set b 100) (until (> a b) ((set a (+ a 1)) (set b (- b 1)))) b") == 50
    assert ev("(set n 0) (until ((set n (+ n 1)) (= n 3))) n") == 3
    # AmiNetXDuo's search for the first card: bit 0 is found at index 0
    assert ev("(set m 1) (set p 0) (until (> (bitand m (shiftleft 1 p)) 0) (set p (+ p 1))) p") == 0


def test_procedures():
    src = """
    (message (P_ADDMUL 1 2 3))
    (procedure P_ADDMUL arg1 arg2 arg3 (* (+ arg1 arg2) arg3))
    (set r1 (P_ADDMUL 1 2 3))
    (set r2 (P_ADDMUL 4 5))
    """
    it, res = run_script(src)
    assert res.status == "ok"
    assert it.vars["r1"] == 9
    assert it.vars["r2"] == 27  # arg3 keeps its global value
    assert it.vars["arg1"] == 4  # parameters are globals


def test_procedure_with_several_statements_and_no_params():
    src = "(procedure TERM (set a 1) (set b 2)) (TERM)"
    it, _ = run_script(src)
    assert it.vars["a"] == 1 and it.vars["b"] == 2


def test_symbolset_symbolval():
    assert ev('(set n 3) (symbolset ("var%ld" n) 42) (symbolval "var3")') == 42
    assert ev("(set var3 7) (symbolval \"VAR3\")") == 7


# ---------------------------------------------------------- errors & exit


def test_abort_runs_onerror():
    it, res = run_script('(onerror (set cleaned 1)) (abort "stop")')
    assert res.status == "abort" and res.code == 1 and res.message == "stop"
    assert it.vars["cleaned"] == 1


def test_exit_does_not_run_onerror():
    it, res = run_script('(onerror (set cleaned 1)) (exit "bye" (quiet))')
    assert res.status == "exit"
    assert "cleaned" not in it.vars


def test_trap():
    it, res = run_script("(set r (trap 5 (/ 1 0) (set never 1))) (set after 1)")
    assert res.status == "ok"
    assert it.vars["r"] == 5 and it.vars["after"] == 1
    assert "never" not in it.vars
    assert it.vars["@error-msg"] == "division by zero"


def test_trap_other_code_propagates():
    _, res = run_script("(trap 4 (/ 1 0))")
    assert res.status == "error" and res.code == 5


def test_special_msg():
    _, res = run_script('(set @special-msg "Custom") (/ 1 0)')
    assert res.message == "Custom (division by zero)"


def test_unknown_function():
    _, res = run_script("(frobnicate 1)")
    assert res.status == "error" and res.code == 3 and "frobnicate" in res.message


def test_pending_statement_message(monkeypatch):
    from buildhdf import interp

    monkeypatch.setattr(interp, "PENDING", {"frobnicate"})
    _, res = run_script("(frobnicate 1)")
    assert res.status == "error" and "not implemented yet" in res.message


def test_fs_statement_without_volumes():
    _, res = run_script('(makedir "RAM:x")')
    assert res.status == "error" and "no volumes configured" in res.message


def test_strict_undefined_variable():
    assert ev("(cat x)") == ""
    _, res = run_script("(cat x)", strict=True)
    assert res.status == "error" and "undefined variable" in res.message


# ---------------------------------------------------------------- tags


def test_global_optional_delopts():
    it, _ = run_script('(delopts "fail") (optional "nofail" "force")')
    assert it.global_opts == {"nofail", "force"}
    it, _ = run_script('(delopts "oknodelete" "force" "askuser")')
    assert it.global_opts == {"fail"}


def test_dynamic_tag_from_if():
    from buildhdf.interp import Interpreter
    from buildhdf.parser import parse

    it = Interpreter(parse('(set all_files 1)'))
    it.run()
    a = it.args(parse('((if all_files (all) (pattern "#?.info")) (prompt "a" "b"))')[0].items)
    assert a.has("all") and not a.has("pattern")
    assert a.text("prompt") == "ab"


def test_set_default_is_a_variable():
    assert ev("(set default 3) default") == 3


# ---------------------------------------------------------------- system


def test_getversion_and_database():
    assert ev("(/ (getversion) 65536)") == 40
    assert ev('(database "vblank")') == "50"
    it, _ = run_script(
        '(set v (getversion)) (set f (database "VBLANK"))',
        answers={"system": {"kickstart": "47.111", "vblank": "60"}},
    )
    assert it.vars["v"] == (47 << 16) | 111 and it.vars["f"] == "60"


def test_user_level():
    assert ev('(user "expert") @user-level') == 2
    assert ev("(user 1)") == 1
