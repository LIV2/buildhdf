"""YAML config files and the static question scan."""

import pytest
import yaml

from conftest import ADF_DIR
from buildhdf import config
from buildhdf.answers import Answers
from buildhdf.parser import parse
from buildhdf.questions import format_text, format_yaml, scan


# ----------------------------------------------------------------- config


def test_yaml_job_loads(tmp_path):
    p = tmp_path / "job.yaml"
    p.write_text("""
settings:
  user-level: 2
system:
  kickstart: "40.68"
  cpu: 68020
answer:
  - function: askbool
    prompt: Install
    value: yes
""")
    d = config.load(str(p))
    assert d["system"]["kickstart"] == "40.68" and d["system"]["cpu"] == 68020
    a = Answers.load(p)
    assert a.settings["user-level"] == 2 and a.rules[0].value is True


def test_unquoted_version_is_rejected(tmp_path):
    p = tmp_path / "job.yaml"
    p.write_text("system:\n  kickstart: 40.10\n")
    with pytest.raises(config.ConfigError, match="quoted"):
        config.load(str(p))
    p.write_text("step:\n  - system: {kickstart: 47.96}\n")
    with pytest.raises(config.ConfigError, match="step 1"):
        config.load(str(p))


def test_toml_still_loads(tmp_path):
    p = tmp_path / "job.toml"
    p.write_text('[system]\nkickstart = "40.68"\n[[answer]]\nvalue = 1\n')
    assert config.load(str(p))["answer"] == [{"value": 1}]


def test_bad_yaml_message(tmp_path):
    p = tmp_path / "job.yaml"
    p.write_text("settings: [unclosed\n")
    with pytest.raises(config.ConfigError, match="job.yaml"):
        config.load(str(p))


# --------------------------------------------------------------- questions

SCRIPT = r'''
(if (= @language "english")
    ((set #ask-mode "Install or update?")
     (set #where "Where should %s go?")
     (procedure P_CONFIRM (set #confirm (cat "Use " #dir "?")))))
(if (= @language "deutsch")
    ((set #ask-mode "Installieren oder aktualisieren?")
     (procedure P_CONFIRM (set #confirm (cat "Verwende " #dir "?")))))
(set found FALSE)
(if (exists "SYS:x") (set found TRUE))
(if (= found FALSE)
    (askdisk (prompt "Insert Disk2") (dest "Disk2") (newname "D2")))
(set mode (askchoice (prompt #ask-mode) (choices "Install" "Update") (default 1)))
(set #dir (askdir (prompt (#where "MyApp")) (default @default-dest)))
(P_CONFIRM)
(procedure P_ASK
    (askbool (if (= mode 0) (prompt #confirm) (prompt "other")) (help "h")))
(set opts (askoptions (prompt "Parts?") (choices "Docs" "Libs" "Tools") (default 5)))
'''


def test_scan_language_runtime_and_procedures():
    qs = scan(parse(SCRIPT))
    assert [q.function for q in qs] == ["askdisk", "askchoice", "askdir", "askbool", "askoptions"]
    disk, choice, d, b, o = qs
    # found is FALSE in one place and TRUE in another: a runtime value, so the
    # askdisk branch is followed
    assert disk.extra == {"volume": "Disk2", "assign": "D2"}
    assert choice.prompt == "Install or update?" and choice.default_text == "1 (Update)"
    assert d.prompt == "Where should MyApp go?" and d.default == "Work:"
    assert b.procedure == "P_ASK" and b.prompt == "Use <#dir>?" and b.default_text.startswith("0")
    assert b.default_source == "type default"
    assert o.default_text == "5 (Docs, Tools)"
    de = scan(parse(SCRIPT), language="deutsch")
    assert de[1].prompt == "Installieren oder aktualisieren?"
    assert de[3].prompt == "Verwende <#dir>?"


def test_yaml_output_loads_as_answers():
    qs = scan(parse(SCRIPT))
    out = format_yaml(qs)
    data = yaml.safe_load(out)
    rules = Answers.from_dict(data).rules
    assert [r.function for r in rules] == ["askchoice", "askdir", "askbool", "askoptions"]  # askdisk is a comment
    assert data["answer"][0]["value"] == "Update"
    assert data["answer"][3]["value"] == ["Docs", "Tools"]
    assert "askdisk needs volume 'Disk2'" in out


def test_text_output():
    text = format_text(scan(parse(SCRIPT)))
    assert "askbool (line" in text and "in P_ASK" in text and "[no (default) given]" in text


STARTUP_SCRIPT = r"""
(set #language (getenv "Language"))
(set #ask "Add MyApp to your User-Startup?")
(if (= #language "deutsch") (set #ask "MyApp zur User-Startup hinzufügen?"))
(startup "MyApp" (prompt #ask) (help "h") (command "Run <>NIL: C:MyApp"))
(startup "Quiet" (command "Assign Quiet: SYS:"))
"""


def test_scan_lists_startup_confirmations():
    """startup's prompt is the expert-mode confirmation of its S:User-Startup change
    (TitleShadow's "Would you like the installer to add TitleShadow...?"), so the scan
    lists it; one without a prompt asks nothing. A variable set from $Language picks
    the language's strings."""
    (q,) = scan(parse(STARTUP_SCRIPT))
    assert (q.function, q.prompt, q.default_text) == ("startup", "Add MyApp to your User-Startup?", "1 (Yes)")
    assert q.extra == {"section": "MyApp", "command": "Run <>NIL: C:MyApp"}
    assert "[no (default) given]" not in format_text([q])
    assert scan(parse(STARTUP_SCRIPT), language="deutsch")[0].prompt == "MyApp zur User-Startup hinzufügen?"
    rule = yaml.safe_load(format_yaml([q]))["answer"][0]
    assert rule == {"function": "startup", "prompt": r"Add MyApp to your User\-Startup\?", "value": True}


LANGUAGE_PICK_SCRIPT = r"""
(set #valid 0)
(if (= @language "deutsch") (set #valid 1))
(if (= @language "english") (set #valid 1))
(if (= #valid 0) (set @language "english"))
(set #found 0)
(until (= #found 1)
    (if (= @language "english") ((set #found 1) (set #where "Where should the libraries go?")))
    (if (= @language "deutsch") ((set #found 1) (set #where "Wohin sollen die Bibliotheken?")))
    (if (= @language "nederlands") ((set #found 1) (set #where "Waar moeten de bibliotheken heen?")))
    (if (= #found 0)
        (set @language (select (askchoice (prompt "Language?") (choices "Deutsch" "English") (default 1))
                               "deutsch" "english"))))
(askdir (prompt #where) (default "SYS:Libs"))
"""


def test_scan_language_set_again_at_runtime():
    """P96 sets @language twice, to english for a language it doesn't support and
    from an askchoice when it has no strings for it. The scan still uses the
    language asked for, not the last block's strings (Dutch, for P96)."""
    assert scan(parse(LANGUAGE_PICK_SCRIPT))[-1].prompt == "Where should the libraries go?"
    assert scan(parse(LANGUAGE_PICK_SCRIPT), language="deutsch")[-1].prompt == "Wohin sollen die Bibliotheken?"
    # not in its list of supported languages: the script falls back to english
    assert scan(parse(LANGUAGE_PICK_SCRIPT), language="nederlands")[-1].prompt == "Where should the libraries go?"


def test_os31_install_script_questions(os31_install_script):
    from buildhdf.parser import parse_bytes

    qs = scan(parse_bytes(os31_install_script))
    assert len(qs) == 21
    first = qs[0]
    assert first.function == "askbool" and first.choices == ["Install Release 3.1", "Update Languages"]
    assert first.default_text == "0 (Update Languages)"  # the trap an unattended run must answer
    volumes = {q.extra["volume"] for q in qs if q.function == "askdisk"}
    assert volumes == {"Workbench3.1", "Locale", "Extras3.1", "Fonts", "Install3.1", "Storage3.1"}
    langs = next(q for q in qs if q.function == "askoptions")
    assert langs.default_text == "4 (English)"


def test_cli_questions_from_image(capsys):
    adf = ADF_DIR / "amiga-os-310-install.adf"
    if not adf.exists():
        pytest.skip(f"{adf} not found")
    from buildhdf.cli import main

    assert main(["questions", "--image", str(adf), "Install/Install", "--yaml"]) == 0
    out = capsys.readouterr().out
    assert yaml.safe_load(out)["answer"][0]["prompt"].startswith('Select "Install Release 3')
