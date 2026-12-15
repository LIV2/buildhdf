from conftest import run_script


def test_novice_gets_defaults_without_consulting_answers():
    answers = {"answer": [{"function": "askbool", "value": 1}]}
    it, _ = run_script("(set r (askbool (prompt \"q\") (default 0)))", answers=answers, user_level=0)
    assert it.vars["r"] == 0
    assert it.questions[0].shown is False and it.questions[0].source == "default"


def test_always_rule_applies_in_novice():
    answers = {"answer": [{"function": "askbool", "value": 1, "always": True}]}
    it, _ = run_script("(set r (askbool (prompt \"q\") (default 0)))", answers=answers, user_level=0)
    assert it.vars["r"] == 1


def test_askbool_labels_and_prompt_regex():
    answers = {
        "answer": [
            {"prompt": "Select .Install Release", "value": "Install Release 3.1"},
            {"function": "askbool", "prompt": "delete", "value": "no"},
        ]
    }
    src = """
    (set a (askbool (prompt "\\n\\nSelect \\"Install Release 3.1\\" to ...")
                    (choices "Install Release 3.1" "Update Languages") (default 0)))
    (set b (askbool (prompt "Delete old files?") (default 1)))
    (set c (askbool (prompt "Other?") (default 1)))
    """
    it, _ = run_script(src, answers=answers, user_level=2)
    assert (it.vars["a"], it.vars["b"], it.vars["c"]) == (1, 0, 1)


def test_askoptions_labels():
    answers = {"answer": [{"function": "askoptions", "prompt": "language", "value": ["English", "Deutsch"]}]}
    src = """(set lang (askoptions (prompt "Which language?")
                (choices "Dansk" "Deutsch" "English") (default 4)))"""
    it, _ = run_script(src, answers=answers, user_level=2)
    assert it.vars["lang"] == 0b110


def test_labels_without_console_codes():
    """P96 3.x offers "\\x1b[2pAltais": the answer is Altais."""
    answers = {"answer": [{"function": "askoptions", "prompt": "board", "value": ["Altais", "UAE"]}]}
    src = """(set b (askoptions (prompt "Which board?")
                (choices "\x1b[2pAltais" "CyberVision64" "\x9b1mUAE") (default 0)))"""
    it, _ = run_script(src, answers=answers, user_level=2)
    assert it.vars["b"] == 0b101


def test_askoptions_default_is_all():
    it, _ = run_script('(set m (askoptions (choices "a" "b")))', user_level=2)
    assert it.vars["m"] == -1


def test_askchoice_index_and_label():
    src = '(set c (askchoice (prompt "pick") (choices "one" "two" "three")))'
    it, _ = run_script(src, user_level=2)
    assert it.vars["c"] == 0
    it, _ = run_script(src, answers={"answer": [{"value": "three"}]}, user_level=2)
    assert it.vars["c"] == 2


def test_nth_rule():
    answers = {"answer": [{"function": "askstring", "nth": 2, "value": "second"}]}
    src = '(set a (askstring (default "d"))) (set b (askstring (default "d")))'
    it, _ = run_script(src, answers=answers, user_level=1)
    assert (it.vars["a"], it.vars["b"]) == ("d", "second")


def test_asknumber_range_extends_to_default():
    it, res = run_script("(set n (asknumber (range 1 10) (default 20)))", user_level=1)
    assert res.status == "ok" and it.vars["n"] == 20
    _, res = run_script("(asknumber (range 1 10))", answers={"answer": [{"value": 50}]}, user_level=1)
    assert res.status == "error"


def test_askdir_strips_trailing_slash():
    it, _ = run_script('(set d (askdir (default "Work:Apps/")))', user_level=1)
    assert it.vars["d"] == "Work:Apps"
    it, _ = run_script('(set d (askdir (default "Work:")))', user_level=1)
    assert it.vars["d"] == "Work:"


def test_message_hidden_for_novice():
    it, _ = run_script('(message "hi") (message "all" (all))', user_level=0)
    kinds = [k for k, _ in it.events if k.startswith("message")]
    assert kinds == ["message-hidden", "message"]
