"""Choosing by the machine: when:, {cpu} placeholders, CPU choices, and system:
in included files."""

import pytest

from buildhdf import machine
from buildhdf.amigafs.adfs import AdfsBackend
from buildhdf.build import Build
from buildhdf.config import ConfigError
from buildhdf.job import Job


def m(**system):
    return machine.facts(system)


def test_facts_defaults_and_cpu_spellings():
    f = m()
    assert (f["cpu"], f["cpu-short"], f["fpu"], f["model"], f["kickstart"]) == ("68020", "020", "NOFPU", "A1200", "40.68")
    assert m(cpu=68060)["cpu"] == "68060"
    assert [machine.cpu_name(c) for c in ("040", "68EC020", "68LC040", 68080, "68050", "default")] == \
        ["68040", "68020", "68040", "68080", None, None]


@pytest.mark.parametrize("when, system, holds", [
    ({"cpu": 68040}, {"cpu": "68040"}, True),
    ({"cpu": "68040"}, {"cpu": 68060}, False),
    ({"cpu": ">=68040"}, {"cpu": "68060"}, True),
    ({"cpu": ">=68040"}, {"cpu": "68030"}, False),
    ({"cpu": "< 68020"}, {"cpu": "68010"}, True),
    ({"cpu": "!=68060"}, {"cpu": "68080"}, True),
    ({"cpu": [68040, 68060]}, {"cpu": "68060"}, True),
    ({"cpu": [68040, 68060]}, {}, False),                        # default 68020
    ({"fpu": True}, {"fpu": "68882"}, True),
    ({"fpu": True}, {}, False),
    ({"fpu": False}, {"fpu": "NOFPU"}, True),
    ({"fpu": "fpu40"}, {"fpu": "FPU40"}, True),                   # text ignores case
    ({"mmu": True}, {"cpu": "68030"}, True),                      # mmu: the CPU's, by default
    ({"mmu": True}, {"cpu": "68EC030"}, False),
    ({"mmu": True}, {"cpu": "68LC040"}, True),
    ({"mmu": False}, {}, True),                                   # a 68020
    ({"mmu": False}, {"cpu": "68080"}, True),
    ({"mmu": False}, {"cpu": "68060", "mmu": False}, True),       # or the build's
    ({"mmu": True}, {"cpu": "68020", "mmu": True}, True),         # a 68851
    ({"model": "a1200"}, {"model": "A1200"}, True),
    ({"model": [A := "A3000", "A4000"]}, {"model": "A1200"}, False),
    ({"kickstart": ">=47"}, {"kickstart": "47.96"}, True),
    ({"kickstart": ">=47"}, {"kickstart": "40.68"}, False),
    ({"kickstart": "47"}, {"kickstart": "47.111"}, True),          # 47 is every 47.x
    ({"kickstart": ">47.96"}, {"kickstart": "47.111"}, True),     # compared as versions
    ({"vblank": 60}, {"vblank": 60}, True),
    ({"total-mem": ">=16777216"}, {"total-mem": 8388608}, False),
    ({"cpu": ">=68020", "model": "A1200"}, {"cpu": "68030"}, True),   # all keys must hold
    ({"cpu": ">=68020", "model": "A4000"}, {"cpu": "68030"}, False),
    ({"not": {"model": "A4000"}}, {}, True),
    ({"any": [{"cpu": 68060}, {"model": "A1200"}]}, {"cpu": "68000"}, True),
    ({"any": [{"cpu": 68060}, {"model": "A4000"}]}, {"cpu": "68000"}, False),
])
def test_when(when, system, holds):
    assert machine.check(when, m(**system)) is holds


@pytest.mark.parametrize("when, match", [
    ({"cpus": 68040}, "unknown key 'cpus'"),
    ({"cpu": "68050"}, "not one of"),
    ({"model": ">A1200"}, "compares numbers"),
    ({"cpu": []}, "empty list"),
    ({}, "expected a mapping"),
    ("cpu", "expected a mapping"),
    ({"any": {"cpu": 68040}}, "list of mappings"),
])
def test_when_mistakes(when, match):
    with pytest.raises(ConfigError, match=match):
        machine.check(when, m())


def test_unknown_cpu_is_an_error_only_when_compared():
    f = m(cpu="PPC")
    assert machine.substitute("x.{cpu}", f) == "x.PPC"
    with pytest.raises(ConfigError, match="'PPC' is not one of"):
        machine.check({"cpu": ">=68040"}, f)


def test_placeholders():
    f = m(cpu=68060, fpu="68060", model="A1200", kickstart="47.96")
    assert machine.substitute("bin/tool.{cpu-short} for {model} {cpu}/{fpu}, KS {kickstart} {other} {cpu", f) == \
        "bin/tool.060 for A1200 68060/68060, KS 47.96 {other} {cpu"


def test_cpu_choice():
    choice = {68060: "x.060", "68040": "x.040", 68020: "x.020", "default": "x.000"}
    assert [machine.apply(choice, m(cpu=c)) for c in ("68080", "68060", "68040", "68030", "68020", "68000")] == \
        ["x.060", "x.060", "x.040", "x.020", "x.020", "x.000"]
    with pytest.raises(ConfigError, match="nothing for a 68030"):
        machine.apply({68040: "x.040", 68060: "x.060"}, m(cpu=68030))
    # a mapping with other keys is not a choice (tooltypes, volumes)
    assert machine.apply({"set": {"PUBSCREEN": "{model}"}, "68040": 1}, m()) == {"set": {"PUBSCREEN": "A1200"}, "68040": 1}
    # a choice's value is filled in too, and can be a list
    assert machine.apply({68020: ["{cpu}"], "default": []}, m(cpu=68030)) == ["68030"]


def test_apply_filters_lists_and_keeps_system():
    cfg = {
        "system": {"cpu": 68040, "note": "{cpu}"},
        "answer": [
            {"prompt": "a", "value": 1, "when": {"cpu": 68060}},
            {"prompt": "b", "value": "{cpu}", "when": {"cpu": ">=68040"}},
            {"prompt": "c", "value": {68040: "fast", "default": "slow"}},
        ],
        "actions": [{"copy": "Tool.{cpu-short}", "to": "C:", "newname": "Tool"}],
    }
    out = machine.apply(cfg, m(cpu=68040), "job")
    assert out["system"] == cfg["system"]
    assert out["answer"] == [{"prompt": "b", "value": "68040"}, {"prompt": "c", "value": "fast"}]
    assert out["actions"] == [{"copy": "Tool.040", "to": "C:", "newname": "Tool"}]
    assert machine.apply(out, m(cpu=68040), "job") == out  # again: no change
    with pytest.raises(ConfigError, match="works on list entries"):
        machine.apply({"settings": {"when": {"cpu": 68040}}}, m(), "job")


# --------------------------------------------------------------- builds

def _package(tmp_path):
    pkg = tmp_path / "pkg"
    pkg.mkdir()
    for suffix in ("000", "020", "040", "060"):
        (pkg / f"tool.{suffix}").write_text(suffix)
    return pkg


def _target(**extra):
    return {"image": "new.hdf", "size": "20Mi", "overwrite": True,
            "partition": [{"name": "DH0", "label": "Work"}], **extra}


def _names(tmp_path):
    """{name: contents, or None for a drawer} at the root of the target."""
    t = AdfsBackend(str(tmp_path / "new.hdf"), part="DH0")
    try:
        return {e.name: None if e.is_dir else t.read([e.name]) for e in t.listdir([])}
    finally:
        t.close()


def test_build_steps_by_cpu(tmp_path):
    _package(tmp_path)
    cfg = {
        "target": _target(),
        "system": {"cpu": "68040"},
        "step": [
            # a CPU choice in an action, and a placeholder
            {"name": "tool for {cpu}", "host": "pkg", "actions": [
                {"copy": {68060: "tool.060", 68040: "tool.040", "default": "tool.000"}, "to": "Work:", "newname": "best"},
                {"copy": "tool.{cpu-short}", "to": "Work:", "newname": "exact"},
                {"textfile": "Work:only060", "text": "x", "when": {"cpu": 68060}},
            ]},
            {"name": "060 only", "when": {"cpu": 68060}, "actions": [{"makedir": "Work:Skipped"}]},
            {"name": "040 or later", "when": {"cpu": ">=68040"}, "actions": [{"makedir": "Work:Ran"}]},
        ],
    }
    logs = []
    results = Build(cfg, str(tmp_path)).run(log=logs.append)
    assert [(r.name, r.status) for r in results] == [
        ("tool for 68040", "ok"), ("060 only", "skipped"), ("040 or later", "ok")], [r.message for r in results]
    assert any("060 only: skipped" in line for line in logs)
    names = _names(tmp_path)
    assert names["best"] == b"040" and names["exact"] == b"040"
    assert "Ran" in names and "Skipped" not in names and "only060" not in names


def test_build_cpu_choice_with_nothing_for_the_cpu_stops(tmp_path):
    _package(tmp_path)
    cfg = {"target": _target(), "system": {"cpu": "68000"},
           "step": [{"host": "pkg", "actions": [{"copy": {68040: "tool.040"}, "to": "Work:"}]},
                    {"actions": [{"makedir": "Work:After"}]}]}
    results = Build(cfg, str(tmp_path)).run(log=lambda *a: None)
    assert len(results) == 1 and results[0].status == "error" and "nothing for a 68000" in results[0].message


def test_build_bad_when_is_found_before_anything_is_written(tmp_path):
    cfg = {"target": _target(), "step": [{"when": {"cpus": 68040}, "actions": [{"makedir": "Work:X"}]}]}
    with pytest.raises(ConfigError, match="step 1: when: unknown key"):
        Build(cfg, str(tmp_path))
    assert not (tmp_path / "new.hdf").exists()


def test_includes_with_when_and_system(tmp_path):
    """An include's when: goes on its steps (nested too); an included file's system:
    adds to the build's, and a different value for the same key is an error."""
    inc = tmp_path / "include"
    inc.mkdir()
    (inc / "tf1260.yaml").write_text(
        "system:\n  cpu: 68060\n  fpu: \"68060\"\n"
        "step:\n"
        "  - actions: [{makedir: \"Work:TF1260\"}]\n"
        "  - include: fast.yaml\n"
        "    when: {cpu: \">=68040\"}\n")
    (inc / "fast.yaml").write_text(
        "step:\n"
        "  - actions: [{makedir: \"Work:Fast\"}]\n"
        "  - when: {model: A4000}\n"
        "    actions: [{makedir: \"Work:A4000\"}]\n")
    (inc / "slow.yaml").write_text("step:\n  - actions: [{makedir: \"Work:Slow\"}]\n")
    cfg = {"target": _target(), "system": {"model": "A1200"},
           "step": [{"include": "include/tf1260.yaml"},
                    {"include": "include/slow.yaml", "when": {"cpu": "<68040"}},
                    {"actions": [{"textfile": "Work:cpu", "text": "{cpu}/{fpu}"}]}]}
    build = Build(cfg, str(tmp_path))
    assert build.config["system"] == {"model": "A1200", "cpu": 68060, "fpu": "68060"}
    results = build.run(log=lambda *a: None)
    assert [r.status for r in results] == ["ok", "ok", "skipped", "skipped", "ok"], [r.message for r in results]
    names = _names(tmp_path)
    assert "TF1260" in names and "Fast" in names and "A4000" not in names and "Slow" not in names
    assert names["cpu"] == b"68060/68060"

    # the build says otherwise
    with pytest.raises(ConfigError, match="system: cpu: .*tf1260.yaml says 68060, but the build says '68040'"):
        Build({"system": {"cpu": "68040"}, "step": [{"include": "include/tf1260.yaml"}]}, str(tmp_path))
    # the same value, written differently, is no conflict
    Build({"system": {"cpu": "68060", "fpu": 68060}, "step": [{"include": "include/tf1260.yaml"}]}, str(tmp_path))
    # two includes disagree
    (inc / "blizzard.yaml").write_text("system: {cpu: 68030}\nstep: []\n")
    with pytest.raises(ConfigError, match="blizzard.yaml says 68030, but .*tf1260.yaml says 68060"):
        Build({"step": [{"include": ["include/tf1260.yaml", "include/blizzard.yaml"]}]}, str(tmp_path))
    # a machine that depends on itself
    with pytest.raises(ConfigError, match="can't be included with a when:"):
        Build({"step": [{"include": "include/tf1260.yaml", "when": {"model": "A1200"}}]}, str(tmp_path))
    with pytest.raises(ConfigError, match="only include: and when:"):
        Build({"step": [{"include": "include/slow.yaml", "name": "x"}]}, str(tmp_path))


def test_included_rom_is_relative_to_its_file(tmp_path):
    inc = tmp_path / "machines"
    inc.mkdir()
    (inc / "a1200.yaml").write_text("system: {rom: roms/kick.rom}\nstep: []\n")
    build = Build({"step": [{"include": "../machines/a1200.yaml"}]}, str(tmp_path / "builds"))
    assert build.config["system"]["rom"] == str(inc / "roms" / "kick.rom")


def test_job_answers_by_cpu(tmp_path):
    """A job file on its own: answers chosen by when: and CPU choices."""
    script = tmp_path / "Install"
    script.write_text(
        '(set n (askoptions (prompt "Which libraries") (help "") (choices "68020" "68030" "68040" "68060") (default 15)))\n'
        '(set b (askbool (prompt "Fast mode?") (help "") (default 0)))\n')
    cfg = {"settings": {"script": str(script), "user-level": 2},
           "system": {"cpu": "68030"},
           "answer": [
               {"prompt": "Which libraries", "value": {68060: ["68060"], 68040: ["68040"], 68020: ["{cpu}"]}},
               {"prompt": "Fast mode", "value": True, "when": {"cpu": ">=68040"}},
           ]}
    it, res = Job(cfg, str(tmp_path)).run()
    assert res.status == "ok", res.message
    assert it.vars["n"] == 2 and it.vars["b"] == 0  # 68030 only; the fast-mode answer is not for a 68030
    cfg["system"] = {"cpu": "68060"}
    it, res = Job(cfg, str(tmp_path)).run()
    assert it.vars["n"] == 8 and it.vars["b"] == 1
    with pytest.raises(ConfigError, match="works on list entries"):
        Job({**cfg, "when": {"cpu": 68060}}, str(tmp_path)).run()


# --------------------------------------------------------------- options

def test_options_in_when_and_placeholders():
    f = machine.facts({}, {"glowicons": False, "langs": ["english", "deutsch"], "size": 3, "flavour": "Big"})
    assert machine.check({"glowicons": False}, f) and not machine.check({"glowicons": True}, f)
    assert machine.check({"glowicons": "false"}, f)          # written as text
    assert machine.check({"langs": "deutsch"}, f)             # a list option: one of its values
    assert machine.check({"size": ">=3"}, f) and not machine.check({"size": "<3"}, f)
    assert machine.check({"flavour": "big", "cpu": 68020}, f)
    assert machine.check({"not": {"glowicons": True}}, f)
    # just the placeholder: the value as it is; inside text: as text
    assert machine.apply({"answer": [{"value": "{glowicons}"}, {"value": "{langs}"}, {"value": "x{size}-{glowicons}"}]}, f) == \
        {"answer": [{"value": False}, {"value": ["english", "deutsch"]}, {"value": "x3-false"}]}
    assert machine.substitute("{nothing}", f) == "{nothing}"
    with pytest.raises(ConfigError, match="unknown key 'glowicon'.*glowicons \\(option\\)"):
        machine.check({"glowicon": True}, f)
    with pytest.raises(ConfigError, match="compares numbers"):
        machine.check({"flavour": ">2"}, f)


@pytest.mark.parametrize("options, match", [
    ({"cpu": 68060}, "system: key"),
    ({"not": 1}, "when: word"),
    ({"GlowIcons": True}, "lower case"),
    ({"x": {"a": 1}}, "expected true/false"),
    ([1], "expected a mapping"),
])
def test_option_mistakes(options, match):
    with pytest.raises(ConfigError, match=match):
        machine.check_options(options)


def test_build_options_from_includes(tmp_path):
    """Included files give options defaults; the build's own win; a file nearer the
    build wins over the files it includes; two at the same depth that differ are an
    error; an option no step uses and no include offers is warned about."""
    inc = tmp_path / "include"
    inc.mkdir()
    (inc / "os.yaml").write_text(
        "options: {glowicons: true, extras: true}\n"
        "step:\n"
        "  - actions: [{textfile: \"Work:glow\", text: \"glow={glowicons}\"}]\n"
        "  - include: extras.yaml\n"
        "    when: {extras: true}\n")
    (inc / "extras.yaml").write_text(
        "options: {extras: false, flavour: plain}\n"
        "step:\n  - actions: [{textfile: \"Work:extras\", text: \"{flavour}\"}]\n")
    (inc / "other.yaml").write_text("options: {glowicons: false}\nstep: []\n")
    # defaults: os.yaml's extras: true wins over extras.yaml's false (nearer the build)
    b = Build({"step": [{"include": "include/os.yaml"}]}, str(tmp_path))
    assert b.config["options"] == {"glowicons": True, "extras": True, "flavour": "plain"}

    logs = []
    cfg = {"target": _target(), "options": {"glowicons": False, "flavour": "spicy", "glowicon": 1},
           "step": [{"include": "include/os.yaml"}]}
    results = Build(cfg, str(tmp_path)).run(log=logs.append)
    assert [r.status for r in results] == ["ok", "ok"], [r.message for r in results]
    assert _names(tmp_path)["glow"] == b"glow=false" and _names(tmp_path)["extras"] == b"spicy"
    assert any("options: glowicon is not used" in line for line in logs)
    assert not any("options: glowicons is not used" in line for line in logs)

    cfg = {"target": _target(), "options": {"extras": False}, "step": [{"include": "include/os.yaml"}]}
    results = Build(cfg, str(tmp_path)).run(log=lambda *a: None)
    assert [r.status for r in results] == ["ok", "skipped"]

    with pytest.raises(ConfigError, match="other.yaml says False, but .*os.yaml says True"):
        Build({"step": [{"include": ["include/os.yaml", "include/other.yaml"]}]}, str(tmp_path))
    # ... which the build settles
    Build({"options": {"glowicons": True}, "step": [{"include": ["include/os.yaml", "include/other.yaml"]}]},
          str(tmp_path))
    # a file included with a when: still gives its defaults
    b = Build({"step": [{"include": "include/other.yaml", "when": {"glowicons": True}}]}, str(tmp_path))
    assert b.config["options"] == {"glowicons": False} and len(b.config["step"]) == 0


def test_job_options(tmp_path):
    script = tmp_path / "Install"
    script.write_text('(set g (askbool (prompt "Install GlowIcons?") (help "") (default 1)))\n')
    cfg = {"settings": {"script": str(script), "user-level": 2}, "options": {"glowicons": False},
           "answer": [{"prompt": "GlowIcons", "value": "{glowicons}"}]}
    it, res = Job(cfg, str(tmp_path)).run()
    assert res.status == "ok" and it.vars["g"] == 0


# ------------------------------------------------ fail:, archives in archives

def test_fail_step_stops_the_build(tmp_path):
    cfg = {"target": _target(), "options": {"network": "none"},
           "step": [{"name": "check", "when": {"network": "none"}, "fail": "needs network: {network}"},
                    {"actions": [{"makedir": "Work:After"}]}]}
    results = Build(cfg, str(tmp_path)).run(log=lambda *a: None)
    assert [(r.name, r.status, r.message) for r in results] == [("check", "error", "needs network: none")]
    cfg["options"] = {"network": "genet"}
    results = Build(cfg, str(tmp_path)).run(log=lambda *a: None)
    assert [r.status for r in results] == ["skipped", "ok"]
    cfg["step"] = [{"fail": "x", "actions": []}]
    results = Build(cfg, str(tmp_path)).run(log=lambda *a: None)
    assert results[0].status == "error" and "only name:, fail: and when:" in results[0].message


def test_url_inside_another_archive(tmp_path):
    """A url: that is an Amiga path names an archive on a volume listed before it,
    as a product comes: Roadshow.lha holds Roadshow-1.15.lha."""
    import io
    import zipfile

    def zipped(files):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for name, data in files:
                z.writestr(name, data)
        return buf.getvalue()

    inner = zipped([("Tool-1.0/Install", b'(copyfiles (source "Tool-1.0:Tool-1.0/readme") (dest "Work:"))\n'),
                    ("Tool-1.0/readme", b"inner")])
    (tmp_path / "Product.zip").write_bytes(zipped([("Tool-1.0.zip", inner), ("Other.txt", b"x")]))
    cfg = {"target": _target(),
           "step": [{"name": "tool", "settings": {"script": "Tool-1.0:Tool-1.0/Install"},
                     "volume": [{"url": "Product.zip", "name": "Product"}, {"url": "Product:Tool-1.0.zip"}]}]}
    results = Build(cfg, str(tmp_path)).run(log=lambda *a: None)
    assert [r.status for r in results] == ["ok"], [r.message for r in results]
    assert _names(tmp_path)["readme"] == b"inner"


def test_assigns_last_for_later_steps(tmp_path):
    """An assign one step's installer makes into the disk (MUI: from Zune68's, an
    ADD to LIBS:) is still there for the next step's, as in one session on the
    Amiga; one it removes is gone. Assigns elsewhere (RAM:, a package) are not."""
    scripts = tmp_path / "s"
    scripts.mkdir()
    (scripts / "one").write_text(
        '(makedir "Work:Libs")\n(makedir "Work:MUI")\n(makedir "Work:MUI/Libs")\n(makedir "Work:Gone")\n'
        '(textfile (dest "Work:MUI/Libs/x.library") (append "x"))\n'
        '(makeassign "MUI" "Work:MUI")\n(makeassign "Gone" "Work:Gone")\n(makeassign "Temp" "RAM:")\n'
        '(run "Assign LIBS: MUI:Libs ADD")\n')
    (scripts / "two").write_text(
        '(copyfiles (source "LIBS:x.library") (dest "MUI:"))\n(makeassign "Gone")\n'
        '(if (= (getassign "Temp" "a") "") (textfile (dest "Work:no-temp") (append "x")))\n')
    (scripts / "three").write_text(
        '(if (= (getassign "Gone" "a") "") (textfile (dest "Work:no-gone") (append "x")))\n')
    cfg = {"target": _target(),
           "step": [{"name": n, "host": "s", "settings": {"script": f"s:{n}", "sys": "Work:"}}
                    for n in ("one", "two", "three")]}
    results = Build(cfg, str(tmp_path)).run(log=lambda *a: None)
    assert [r.status for r in results] == ["ok"] * 3, [r.message for r in results]
    names = _names(tmp_path)
    assert "no-temp" in names and "no-gone" in names
    t = AdfsBackend(str(tmp_path / "new.hdf"), part="DH0")
    try:
        assert t.read(["MUI", "x.library"]) == b"x"  # through LIBS: and MUI: of step one
    finally:
        t.close()


def test_user_startup_assigns(tmp_path):
    """SYS: is a booted system: the Assign lines of its S:User-Startup (a MUI on a
    base: image, AmiSSL's AmiSSL:) are made when their targets exist."""
    scripts = tmp_path / "jobs"
    scripts.mkdir()
    (scripts / "one").write_text(
        '(makedir "Work:S")\n(makedir "Work:Libs")\n(makedir "Work:MUI")\n(makedir "Work:MUI/Libs")\n'
        '(textfile (dest "Work:MUI/Libs/x.library") (append "x"))\n'
        '(textfile (dest "Work:S/User-Startup") (append "Assign MUI: \\"Work:MUI\\"\\n'
        'If EXISTS Work:Nope\\n  Assign Nope: Work:Nope\\nEndIf\\nAssign LIBS: MUI:Libs ADD\\n'
        'Assign Work: Work:MUI\\n"))\n')
    (scripts / "two").write_text(
        '(copyfiles (source "LIBS:x.library") (dest "MUI:"))\n'
        '(if (= (getassign "Nope" "a") "") (textfile (dest "Work:no-nope") (append "x")))\n')
    cfg = {"target": _target(),
           "step": [{"name": n, "host": "jobs", "settings": {"script": f"jobs:{n}", "sys": "Work:"}} for n in ("one", "two")]}
    results = Build(cfg, str(tmp_path)).run(log=lambda *a: None)
    assert [r.status for r in results] == ["ok", "ok"], [r.message for r in results]
    names = _names(tmp_path)
    assert "no-nope" in names and "x.library" not in names  # Work: stays the volume
    t = AdfsBackend(str(tmp_path / "new.hdf"), part="DH0")
    try:
        assert t.read(["MUI", "x.library"]) == b"x"
    finally:
        t.close()


def test_example_includes_load():
    """Every built-in include loads, with its options and checks."""
    import glob
    import os

    from buildhdf.search import BUILTIN_INCLUDES

    root = os.path.join(os.path.dirname(__file__), "..", "examples")
    paths = glob.glob(os.path.join(BUILTIN_INCLUDES, "**", "*.yaml"), recursive=True)
    assert len(paths) > 20
    for path in paths:
        name = os.path.relpath(path, BUILTIN_INCLUDES)[:-5]
        b = Build({"step": [{"include": name}]}, root)
        assert isinstance(b.config.get("options", {}), dict)
    b = Build({"options": {"network": "genet"},
               "step": [{"include": n} for n in ("os323", "aminetxduo", "whdload")]}, root)
    assert b.config["options"]["network"] == "genet" and b.unused_options() == []
    b = Build({"options": {"ibrowse-colours": 256, "wbdock2-style": "lcars"},
               "step": [{"include": n} for n in ("zune68", "ibrowse", "wbdock2")]}, root)
    assert b.config["options"]["mui"] == "zune68" and b.unused_options() == []
    b = Build({"options": {"cd-device": "uaescsi.device", "cd-unit": 0, "odfs-control": "UDF",
                           "odfs-photocd": False},
               "step": [{"include": "odfilesystem"}]}, root)
    assert b.config["options"]["odfs-name"] == "CD0" and b.unused_options() == []
    b = Build({"options": {"machine-tools-drawer": "SYS:Tools/", "devtest-drawer": "SYS:Tools/", "lha-guide": "none"},
               "step": [{"include": n} for n in ("machines/a3000", "machines/tools", "devtest", "lha")]}, root)
    assert b.config["system"]["model"] == "A3000" and b.unused_options() == []


def _plan(b):
    """The steps of a build that would run on its machine, by name."""
    from buildhdf import machine

    out = []
    for i, step in enumerate(b.config["step"], 1):
        whens = list(step.get("_when", [])) + ([step["when"]] if "when" in step else [])
        if all(machine.check(w, b.machine(step), "when") for w in whens):
            out.append(b.step_name(step, i))
    return out


@pytest.mark.parametrize("name, model, chiprev, device, unit", [
    ("a500", "A500", "OCS", "", ""), ("a600", "A600", "ECS", "scsi.device", 1),
    ("a1200", "A1200", "AGA", "scsi.device", 1), ("a2000", "A2000", "OCS", "", ""),
    ("a3000", "A3000", "ECS", "scsi.device", 2), ("a4000", "A4000", "AGA", "scsi.device", 1)])
def test_machine_files(tmp_path, name, model, chiprev, device, unit):
    """A machine's file gives its model and chipset, and its facts as options:
    where a CD drive is."""
    b = Build({"step": [{"include": f"machines/{name}"}, {"include": "odfilesystem"}]}, str(tmp_path))
    assert (b.config["system"]["model"], b.config["system"]["chiprev"]) == (model, chiprev)
    assert (b.config["options"]["cd-device"], b.config["options"]["cd-unit"]) == (device, unit)
    check = "Check options: cd-device and cd-unit"
    assert (check in _plan(b)) is (device == "")  # no controller of its own: the build names one


def test_the_cd_drive_is_the_machines_unless_the_build_says(tmp_path):
    """The build's options win over the machine file's, which win over cd.yaml's
    defaults (it is included deeper); without either, the CD include stops."""
    steps = [{"include": "machines/a1200"}, {"include": "odfilesystem"}]
    b = Build({"options": {"cd-device": "uaescsi.device", "cd-unit": 0}, "step": steps}, str(tmp_path))
    assert (b.config["options"]["cd-device"], b.config["options"]["cd-unit"]) == ("uaescsi.device", 0)
    b = Build({"system": {"model": "A1200"}, "step": [{"include": "odfilesystem"}]}, str(tmp_path))
    assert b.config["options"]["cd-unit"] == "" and _plan(b)[0] == "Check options: cd-device and cd-unit"
    b = Build({"options": {"cd-device": "scsi.device", "cd-unit": 1}, "step": [{"include": "odfilesystem"}]},
              str(tmp_path))
    assert "Check options: cd-device and cd-unit" not in _plan(b)


def test_machine_tools_come_after_the_os(tmp_path):
    """The OS includes end with machines/tools: an A3000 gets sdmac, ZIPTest,
    ramsey and SetBatt in the new C:, after the OS, whichever order the build names
    its files in; an A4000 ramsey and SetBatt."""
    tools = ("sdmac", "ZIPTest", "ramsey", "SetBatt")
    b = Build({"step": [{"include": "machines/a3000"}, {"include": "os323"}]}, str(tmp_path))
    plan = _plan(b)
    assert plan[:2] == ["AmigaOS 3.2", "AmigaOS 3.2.3"]
    assert [n.split(" (")[0] for n in plan[-4:]] == ["sdmac 1.1", "ZIPTest 1.1", "ramsey 2.0", "SetBatt 1.2"]
    b = Build({"step": [{"include": "machines/a4000"}, {"include": "os323"}]}, str(tmp_path))
    assert [n.split(" (")[0] for n in _plan(b) if n.startswith(tools)] == ["ramsey 2.0", "SetBatt 1.2"]
    b = Build({"step": [{"include": "machines/a1200"}, {"include": "os31"}]}, str(tmp_path))
    assert not any(n.startswith(tools) for n in _plan(b))
    b = Build({"options": {"machine-tools": False}, "step": [{"include": "machines/a3000"}, {"include": "os314"}]},
              str(tmp_path))
    assert not any(n.startswith(tools) for n in _plan(b))


def test_boards(tmp_path):
    b = Build({"step": [{"include": "machines/a1200"}, {"include": "boards/68060"}]}, str(tmp_path))
    assert (b.config["system"]["cpu"], b.config["system"]["model"]) == (68060, "A1200")
    b = Build({"options": {"rtg": "picasso96"}, "step": [{"include": "boards/zz9000"}]}, str(tmp_path))
    assert b.config["options"]["graphics-card"] == "zz9000"


def test_option_path_is_the_build_files(tmp_path):
    """url: "{archive}" in an include, with the build's option archive: a path: it
    is relative to the build file, which set it, not to the include."""
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("Tool/readme", b"from media")
    (tmp_path / "media").mkdir()
    (tmp_path / "media" / "Tool.zip").write_bytes(buf.getvalue())
    (tmp_path / "inc").mkdir()
    (tmp_path / "inc" / "tool.yaml").write_text(
        'options:\n  archive: ""\n'
        'step:\n  - url: "{archive}"\n    actions:\n      - {copy: Tool/readme, to: "Work:"}\n')
    cfg = {"target": _target(), "options": {"archive": "media/Tool.zip"},
           "step": [{"include": "inc/tool.yaml"}]}
    results = Build(cfg, str(tmp_path)).run(log=lambda *a: None)
    assert [r.status for r in results] == ["ok"], [r.message for r in results]
    assert _names(tmp_path)["readme"] == b"from media"
