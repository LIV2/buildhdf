"""The form's edits of a build file: only the edited piece of the text changes."""

import glob
import os

import pytest

from buildhdf_gui import yamledit as y

EXAMPLES = sorted(glob.glob(os.path.join(os.path.dirname(__file__), "..", "examples", "*.yaml")))

TEXT = """\
# My build
target:
  image: a.hdf      # the image
  size: 1Gi
  partition:
    - {name: DH0, size: 300Mi, bootable: true}   # boot
    - {name: DH1, size: rest}

system: {cpu: 68040}

step:
  - include: os323
  # A tool
  - url: http://example.org/a.lha
    to: "Work:A"
  - name: B
    actions:
      - {copy: x, to: "C:"}
  # - include: roadshow

# the end
"""


def changed(old, new):
    a, b = old.splitlines(), new.splitlines()
    return [x for x in a if x not in b], [x for x in b if x not in a]


def test_replacing_a_value_keeps_everything_else():
    assert changed(TEXT, y.set_value(TEXT, ("target", "image"), "b c.hdf")) == (
        ["  image: a.hdf      # the image"], ["  image: b c.hdf      # the image"])
    new = y.set_value(TEXT, ("target", "partition", 0, "size"), "50%")
    assert '    - {name: DH0, size: 50%, bootable: true}   # boot' in new


def test_new_keys():
    new = y.set_value(TEXT, ("target", "overwrite"), True)
    assert changed(TEXT, new) == ([], ["  overwrite: true"])
    assert "system: {cpu: 68040, kickstart: \"47.96\"}" in y.set_value(TEXT, ("system", "kickstart"), "47.96")
    assert y.load(y.set_value(TEXT, ("options", "glowicons"), False))["options"] == {"glowicons": False}
    assert y.load(y.set_value("", ("target", "size"), "1Gi")) == {"target": {"size": "1Gi"}}
    assert y.load(y.set_value("# only a comment", ("a", "b"), 1)) == {"a": {"b": 1}}
    assert y.load(y.set_value("system:\n", ("system", "cpu"), 68060)) == {"system": {"cpu": 68060}}


def test_deleting():
    new = y.delete(TEXT, ("step", 1))
    assert changed(TEXT, new) == (["  # A tool", "  - url: http://example.org/a.lha", '    to: "Work:A"'], [])
    assert "system" not in y.load(y.delete(TEXT, ("system", "cpu")))
    assert y.load(y.delete("step:\n  - include: a\n# x\n", ("step", 0))) == {"step": []}
    assert y.load(y.delete(TEXT, ("step", 2, "name")))["step"][2] == {"actions": [{"copy": "x", "to": "C:"}]}


def test_adding_and_moving_items():
    new = y.insert_item(TEXT, ("step",), 3, {"url": "http://example.org/b.lha", "to": "Work:"})
    assert new.index("example.org/b.lha") < new.index("# - include: roadshow")
    assert changed(TEXT, new)[0] == []
    moved = y.move_item(TEXT, ("step",), 1, 0)
    assert "step:\n  # A tool\n  - url: http://example.org/a.lha\n    to: \"Work:A\"\n  - include: os323" in moved
    assert y.move_item(moved, ("step",), 0, 1) == TEXT
    assert y.load(y.insert_item("step: []\n", ("step",), 0, {"include": "lha"})) == {"step": [{"include": "lha"}]}
    assert y.load(y.insert_item("a: 1", ("step",), 0, {"include": "lha"})) == {"a": 1, "step": [{"include": "lha"}]}


@pytest.mark.parametrize("value", ["no", "47.96", "0x1F", "C:", "", "a, b", "a #b", "# x", "[x]", "Größe", "😀", "null",
                                   " x ", "it's", 'say "x"', "http://a.org/x.lha", "http://a.org/x?a=1#b", "~", "1:30",
                                   "a\nb", "{media}/x", 5, 1.5, True, None, [1, "a,b"], {"a": "x:y"}])
def test_values_read_back_the_same(value):
    for text in ("k: 1\n", "o: {k: 1}\n", "o:\n  - k: 1 # c\n"):
        path = {"k": ("k",), "{": ("o", "k"), "-": ("o", 0, "k")}[
            "k" if text[0] == "k" else "{" if "{" in text else "-"]
        assert y._get(y.load(y.set_value(text, path, value)), path) == value


@pytest.mark.parametrize("path", EXAMPLES, ids=os.path.basename)
def test_examples_can_be_edited_without_losing_a_comment(path):
    with open(path, encoding="utf-8") as f:
        text = f.read()
    comments = [line for line in text.splitlines() if line.lstrip().startswith("#")]
    steps = y.load(text).get("step") or []
    new = y.set_value(text, ("system", "vblank"), 60)
    new = y.set_value(new, ("options", "glowicons"), False)
    new = y.insert_item(new, ("step",), len(steps), {"include": "lha"})
    for i in range(len(steps)):
        new = y.move_item(new, ("step",), i, i + 1)
    lha = {"include": "lha"}
    assert y.load(new)["step"] == ([*steps[1:], lha, steps[0]] if steps else [lha])
    assert sorted(comments) == sorted(line for line in new.splitlines() if line.lstrip().startswith("#"))
