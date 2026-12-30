"""Options declared in includes: {default, choices, help} (machine.declared_options)."""

import glob
import os

import pytest
import yaml

from buildhdf import machine
from buildhdf.build import Build
from buildhdf.config import ConfigError
from buildhdf.search import BUILTIN_INCLUDES


@pytest.fixture(autouse=True)
def _no_user_dirs(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.delenv("BUILDHDF_INCLUDE_PATH", raising=False)
    monkeypatch.delenv("BUILDHDF_MEDIA", raising=False)


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


# ------------------------------------------------------------ declarations

def test_declared_options():
    defaults, decls = machine.declared_options({
        "style": {"default": "classic", "choices": ["classic", "lcars"], "help": "the look"},
        "drawer": {"default": "C:", "help": "where it goes"},
        "plain": 2,
        "flag": True})
    assert defaults == {"style": "classic", "drawer": "C:", "plain": 2, "flag": True}
    assert decls["style"] == {"choices": ["classic", "lcars"], "help": "the look"}
    assert decls["drawer"] == {"choices": None, "help": "where it goes"}
    assert decls["flag"]["choices"] == [True, False]  # true or false: just those
    with pytest.raises(ConfigError, match="a declaration has default:"):
        machine.declared_options({"x": {"choices": [1]}})
    with pytest.raises(ConfigError, match=r"not choice"):
        machine.declared_options({"x": {"default": 1, "choice": [1]}})
    with pytest.raises(ConfigError, match="the default 'x' is not one of its choices"):
        machine.declared_options({"x": {"default": "x", "choices": ["a", "b"]}})
    assert machine.option_allows(["auto", 32, 256], "256") and machine.option_allows([True, False], "TRUE")
    assert not machine.option_allows([True, False], "yes")
    assert machine.option_allows(["a", "b"], ["a", "b"]) and not machine.option_allows(["a"], ["a", "c"])


def test_a_value_the_include_does_not_allow_stops_the_build_before_it_starts(tmp_path):
    with pytest.raises(ConfigError, match=r"options: wbdock2-style: 'clasic' is not one of classic, funny, "
                                          r"lcars, spellarium, none \(wbdock2\)"):
        Build({"options": {"wbdock2-style": "clasic"}, "step": [{"include": "wbdock2"}]}, str(tmp_path))
    Build({"options": {"wbdock2-style": "lcars", "ibrowse-colours": 256, "glowicons": False},
           "step": [{"include": "wbdock2"}, {"include": "ibrowse"}, {"include": "os323"}]}, str(tmp_path))
    with pytest.raises(ConfigError, match=r"options: glowicons: 'yes' is not one of true, false \(os323\)"):
        Build({"options": {"glowicons": "yes"}, "step": [{"include": "os323"}]}, str(tmp_path))
    # check reports them instead
    b = Build({"options": {"roadshow": "lite"}, "step": [{"include": "roadshow"}]}, str(tmp_path), validate=False)
    assert b.option_problems() == ["options: roadshow: 'lite' is not one of full, demo (roadshow)"]


def test_every_built_in_option_is_declared_with_help():
    """Every option of every include that comes with buildhdf says what it is for,
    and its default is one of its choices."""
    for path in glob.glob(os.path.join(BUILTIN_INCLUDES, "**", "*.yaml"), recursive=True):
        options = yaml.safe_load(open(path)).get("options") or {}
        for name, value in options.items():
            assert isinstance(value, dict) and value.get("help"), f"{path}: {name}"
        machine.declared_options(options, path)


def test_option_declarations_take_the_owners_help(tmp_path):
    """cd.yaml's help (the file the option belongs to, included deeper), the
    machine file's default (nearer the build)."""
    b = Build({"step": [{"include": "machines/a1200"}, {"include": "odfilesystem"}]}, str(tmp_path))
    d = b.option_declarations()["cd-unit"]
    assert d["default"] == 1 and "empty: the machine file gives it" in d["help"]
    assert [os.path.basename(f) for f in d["files"]] == ["a1200.yaml", "cd.yaml"]


def test_ahi_prefs_are_the_structs_of_devices_ahi_h():
    """ahi.yaml's ENVARC:Sys/ahi.prefs: PRHD, AHIG and two AHIU chunks of the
    sizes the m68k structs have (6, 22 and 32 bytes), with the options' mode,
    frequency and channels in unit 0 and the music unit (255)."""
    import struct

    from buildhdf.actions import iff_bytes

    with open(os.path.join(BUILTIN_INCLUDES, "ahi.yaml")) as f:
        data = yaml.safe_load(f)
    defaults, _ = machine.declared_options(data["options"])
    m = machine.facts({"cpu": "68030"}, dict(defaults, **{"ahi-mode": "0x2000d", "ahi-frequency": 27429}))
    step = next(s for s in data["step"] if s.get("name") == "AHI settings")
    action = machine.apply(step, m)["actions"][0]
    assert action["iff"] == "ENVARC:Sys/ahi.prefs"
    raw = iff_bytes(action["form"], action["chunks"])
    assert raw[:4] == b"FORM" and raw[8:12] == b"PREF"
    chunks, at = [], 12
    while at < len(raw):
        cid, size = raw[at:at + 4].decode(), struct.unpack(">I", raw[at + 4:at + 8])[0]
        chunks.append((cid, raw[at + 8:at + 8 + size]))
        at += 8 + size + (size & 1)
    assert [(cid, len(d)) for cid, d in chunks] == [("PRHD", 6), ("AHIG", 22), ("AHIU", 32), ("AHIU", 32)]
    for cid, d in chunks[2:]:
        unit, _, channels, mode, freq = struct.unpack(">BBHII", d[:12])
        assert (mode, freq) == (0x2000D, 27429)
        assert (unit, channels) in ((0, 4), (255, 1))
    assert struct.unpack(">i", chunks[1][1][8:12])[0] == round(0.9 * 0x10000)  # MaxCPU 90%


def test_datatypes_take_the_cpus_build_and_switch_the_os_ones_off():
    """datatypes.yaml: each Lumi class is the build for the CPU (Classes/DataTypes is
    the 68020's), a decoder comes with its sound datatype, the OS's own descriptor
    of a format goes to SYS:Storage/DataTypes, and datatypes: warp leaves Lumi's
    PNG, JPEG and WebP out."""
    with open(os.path.join(BUILTIN_INCLUDES, "datatypes.yaml")) as f:
        data = yaml.safe_load(f)
    defaults, _ = machine.declared_options(data["options"])
    step = next(s for s in data["step"] if s.get("name") == "Lumi DataTypes")

    def lumi(cpu, fpu="NOFPU", **options):
        m = machine.facts({"cpu": cpu, "fpu": fpu}, dict(defaults, **options))
        if not machine.check(step["when"], m):
            return [], []
        out = machine.apply({k: v for k, v in step.items() if k != "when"}, m)
        return [v["url"].rsplit("/", 1)[1] for v in out["volume"]], out["actions"]

    def copies(actions):
        return [a["copy"] for a in actions if "copy" in a]

    urls, actions = lumi("68020", **{"datatypes-pictures": ["png"], "datatypes-sounds": ["ogg"]})
    assert urls == ["LumiPNG.lha", "LumiOGG.lha", "tremor.lha"]
    assert copies(actions) == ["LumiPNG:LumiPNG/Classes/DataTypes/lumipng.datatype", "LumiPNG:LumiPNG/Devs/DataTypes/#?",
                               "DEVS:DataTypes/PNG", "LumiOGG:LumiOGG/Classes/DataTypes/lumiogg.datatype",
                               "LumiOGG:LumiOGG/Devs/DataTypes/#?", "tremor:tremor/Libs/68020/tremor.library"]
    assert [a["delete"] for a in actions if "delete" in a] == ["DEVS:DataTypes/PNG", "DEVS:DataTypes/PNG.info"]
    assert next(a for a in actions if a.get("copy") == "DEVS:DataTypes/PNG")["optional"] is True

    _, actions = lumi("68060", "68060", **{"datatypes-pictures": ["jxl", "svg"], "datatypes-sounds": ["aac"]})
    assert "LumiJXL:LumiJXL/Classes/DataTypes-68060/lumijxl.datatype" in copies(actions)
    assert "LumiSVG:LumiSVG/Classes/DataTypes-68060/lumisvg.datatype" in copies(actions)
    assert "faad2:faad2/Libs/fpu/faad2.library" in copies(actions)
    _, actions = lumi("68080", **{"datatypes-pictures": [], "datatypes-sounds": ["flac", "aac"]})
    assert "drflac:drflac/Libs/68040/drflac.library" in copies(actions)
    assert "faad2:faad2/Libs/fixed/faad2.library" in copies(actions)

    urls, _ = lumi("68030", **{"datatypes": "warp", "datatypes-pictures": ["png", "jpeg", "gif"],
                               "datatypes-sounds": []})
    assert urls == ["LumiGIF.lha"]
    assert lumi("68030", **{"datatypes": "warp", "datatypes-pictures": ["png", "webp"], "datatypes-sounds": []}) == ([], [])

def test_amigent_copies_its_drawer_and_starts_nothing():
    """amigent.yaml: the Amigent drawer into amigent-drawer; no startup and no key,
    which amigent-setup gives it."""
    with open(os.path.join(BUILTIN_INCLUDES, "amigent.yaml")) as f:
        data = yaml.safe_load(f)
    defaults, _ = machine.declared_options(data["options"])
    step = next(s for s in data["step"] if s.get("name") == "Amigent")
    m = machine.facts({"cpu": "68000"}, dict(defaults, **{"amigent-drawer": "Work:Internet/"}))
    actions = machine.apply(step, m)["actions"]
    assert {"copy": "Amigent", "to": "Work:Internet/"} in actions
    assert not [a for a in actions if "startup" in a or "S:amigent.key" in str(a)]


def test_bebbossh_library_and_server():
    """bebbossh.yaml: libbebbocrypt.library's build for the CPU (the 68040 one
    for a 68080), and bebbosshd started at boot only with bebbossh-server."""
    with open(os.path.join(BUILTIN_INCLUDES, "bebbossh.yaml")) as f:
        data = yaml.safe_load(f)
    defaults, _ = machine.declared_options(data["options"])
    step = next(s for s in data["step"] if s.get("name") == "BebboSSH")

    def actions(cpu, **options):
        m = machine.facts({"cpu": cpu}, dict(defaults, **options))
        return machine.apply(step, m)["actions"]

    for cpu, build in (("68000", ""), ("68030", "020"), ("68040", "040"), ("68060", "060"), ("68080", "040")):
        lib = next(a for a in actions(cpu) if a.get("newname") == "libbebbocrypt.library")
        assert lib["copy"] == "bebbossh/libbebbocrypt.library" + build, cpu
    startup = [a for a in actions("68020") if "startup" in a]
    assert startup and "Run >NIL: <NIL: C:bebbosshd" in startup[0]["lines"]
    assert not [a for a in actions("68020", **{"bebbossh-server": False}) if "startup" in a]
    passwd = [a for a in actions("68020", **{"bebbossh-password": "pw"}) if a.get("textfile") == "ENVARC:ssh/passwd"]
    assert [a["text"] for a in passwd] == ["amiga pw\n"]


def _builtin(name):
    with open(os.path.join(BUILTIN_INCLUDES, name + ".yaml")) as f:
        data = yaml.safe_load(f)
    return data, machine.declared_options(data["options"])[0]


def _plan_of(tmp_path, include, options=None, **system):
    from test_machine import _plan

    return _plan(Build({"system": system, "options": options or {}, "step": [{"include": include}]}, str(tmp_path)))


_OS32 = {"kickstart": "47.115", "cpu": "68030"}


def _checks_of_an_amissl_app(tmp_path, app, name):
    steps = _plan_of(tmp_path, app, **_OS32)
    assert not [s for s in steps if s.startswith("Check")]
    assert "AmiSSL 6.2" in steps
    assert "AmiSSL 6.2" not in _plan_of(tmp_path, app, {f"{app}-amissl": False}, **_OS32)
    assert f"Check: {name} needs AmigaOS 3.2" in _plan_of(tmp_path, app, kickstart="40.68", cpu="68030")
    assert f"Check: {name} needs a 68020" in _plan_of(tmp_path, app, kickstart="47.115", cpu="68000")


def test_amismb_runs_on_a_68000_with_kickstart_2(tmp_path):
    assert "AmiSMB" in _plan_of(tmp_path, "amismb", cpu="68000", kickstart="37.175")
    assert "Check: AmiSMB needs Kickstart 2.04" in _plan_of(tmp_path, "amismb", cpu="68000", kickstart="34.5")


def test_amimail_checks_and_answers(tmp_path):
    """amimail.yaml: AmigaOS 3.2, a 68020 and AmiSSL; the installer's questions
    answered from its options."""
    _checks_of_an_amissl_app(tmp_path, "amimail", "AmiMAIL")
    data, defaults = _builtin("amimail")
    step = next(s for s in data["step"] if s.get("name") == "AmiMAIL")

    def answers(**options):
        m = machine.facts(_OS32, dict(defaults, **options))
        return {a["prompt"]: a["value"] for a in machine.apply(step, m)["answer"]}

    a = answers()
    assert a["where AmiMAIL Free should be installed"] == "Work:AmiMAIL"
    assert (a["Select the language to install"], a["Select Icon to install"], a["custom notification sounds"]) == \
        ("English (Built-in)", "AmiMAIL by Mason", "Yes")
    a = answers(**{"amimail-drawer": "Work:Internet/", "amimail-language": "deutsch", "amimail-icon": "classic",
                   "amimail-sounds": False})
    assert a["where AmiMAIL Free should be installed"] == "Work:Internet/AmiMAIL"
    assert (a["Select the language to install"], a["Select Icon to install"], a["custom notification sounds"]) == \
        ("Deutsch/German", "AmiMAIL Classic", "No")


def test_netsurf_takes_the_libraries_for_the_cpu_and_fpu(tmp_path):
    """netsurf.yaml: AmigaOS 3.2, a 68020 and AmiSSL; guigfx.library and
    render.library, the 68020 builds without an FPU, the FPU, 68040 and 68060
    builds with one (render.library has no 68020 FPU build; a 68080 gets the
    68060's, as from every choice by CPU)."""
    _checks_of_an_amissl_app(tmp_path, "netsurf", "NetSurf")
    data, defaults = _builtin("netsurf")
    steps = {s.get("name"): s for s in data["step"]}

    def copies(step, cpu, fpu):
        m = machine.facts({"cpu": cpu, "fpu": fpu}, defaults)
        return [a["copy"] for a in machine.apply(steps[step], m)["actions"] if "library" in str(a.get("copy"))]

    for cpu, fpu, guigfx, render in (
            ("68020", "NOFPU", "guigfx.library", "render.library"),
            ("68030", "68882", "guigfx.library_FPU", "render.library"),
            ("68040", "NOFPU", "guigfx.library", "render.library"),
            ("68040", "68040", "guigfx.library_68040", "render.library_68040"),
            ("68060", "68060", "guigfx.library_68060", "render.library_68060"),
            ("68080", "68080", "guigfx.library_68060", "render.library_68060")):
        assert copies("guigfx.library 20.1", cpu, fpu) == ["libs/" + guigfx], (cpu, fpu)
        assert copies("render.library 32", cpu, fpu) == ["RenderLib_v32/libs/" + render], (cpu, fpu)


def test_amirc_needs_mui_and_takes_the_build_for_the_cpu(tmp_path):
    assert "Check: AmIRC needs MUI" in _plan_of(tmp_path, "amirc", **_OS32)
    steps = _plan_of(tmp_path, "amirc", {"mui": "installed"}, **_OS32)
    assert "AmIRC 3.9" in steps and "AmIRC 3.9 (68000)" not in steps
    assert "AmIRC 3.9 (68000)" in _plan_of(tmp_path, "amirc", {"mui": "installed"}, cpu="68000", kickstart="40.68")


def test_sensei_sensors_and_i2c(tmp_path):
    """sensei.yaml: auto shows the ZZ9000's sensors with graphics-card: zz9000;
    the I2C driver comes with Sensei for an ICY board, else from i2clib40."""
    with open(os.path.join(BUILTIN_INCLUDES, "sensei.yaml")) as f:
        data = yaml.safe_load(f)
    defaults, _ = machine.declared_options(data["options"])
    step = next(s for s in data["step"] if s.get("name") == "Sensei 1.6")

    def actions(**options):
        m = machine.facts({"kickstart": "47.115"}, {**defaults, "graphics-card": "none", **options})
        return machine.apply(step, m)["actions"]

    def active(acts):
        return [a["copy"].rsplit("/", 1)[1] for a in acts if a.get("to") == "DEVS:Sensors"]

    assert active(actions()) == []
    assert active(actions(**{"graphics-card": "zz9000"})) == ["ZZ9000.cfg"]
    assert active(actions(**{"sensei-sensors": ["bme280", "ltc2990-bfg9060"]})) == ["LTC2990_9e_TK060.cfg", "BME280.cfg"]
    assert not [a for a in actions() if a.get("copy") == "Sensei/libs/i2c.library"]
    assert [a for a in actions(**{"sensei-i2c": "icy"}) if a.get("copy") == "Sensei/libs/i2c.library"]

    b = Build({"system": {"kickstart": "47.115"}, "options": {"sensei-i2c": "par"}, "step": [{"include": "sensei"}]},
              str(tmp_path))
    from test_machine import _plan
    assert _plan(b) == ["Sensei 1.6", "i2c.library 40 (i2clib40)"]
    i2c = next(s for s in b.config["step"] if s.get("name") == "i2c.library 40 (i2clib40)")
    i2c = {k: v for k, v in i2c.items() if k != "when" and not k.startswith("_")}
    assert machine.apply(i2c, b.machine(i2c))["actions"][0]["copy"] == "i2clib40/libs/i2c.library.par"


def test_bfg9060_options(tmp_path):
    """boards/bfg9060.yaml: a 68060 with its FPU; its sensor needs an I2C
    interface; the flash cache line and FlashBFGCLI only when asked for."""
    from test_machine import _plan

    def build(**options):
        return Build({"system": {"kickstart": "47.115"}, "options": options,
                      "step": [{"include": "machines/a4000"}, {"include": "boards/bfg9060"}]}, str(tmp_path))

    b = build()
    assert (b.config["system"]["cpu"], str(b.config["system"]["fpu"])) == (68060, "68060")
    assert _plan(b) == []
    assert _plan(build(**{"bfg9060-sensors": True}))[0] == "Check options: bfg9060-sensors"
    plan = _plan(build(**{"bfg9060-sensors": True, "sensei-i2c": "icy", "bfg9060-flash-cache": True,
                          "bfg9060-flashtool": True}))
    assert plan == ["Sensei 1.6", "BFG9060 sensor", "BFG9060 flash cached", "FlashBFGCLI 0.5"]


def _actions_of(include, step_name, options=None, system=None):
    """The actions of a built-in include's step, for these options and machine."""
    with open(os.path.join(BUILTIN_INCLUDES, include + ".yaml")) as f:
        data = yaml.safe_load(f)
    defaults, _ = machine.declared_options(data["options"])
    step = next(s for s in data["step"] if s.get("name") == step_name)
    m = machine.facts(system or {"kickstart": "47.115", "cpu": "68000"}, {**defaults, **(options or {})})
    return machine.apply(step, m)["actions"]


def test_uhctools_sets_up_what_its_installer_would():
    """uhctools.yaml: the tools in uhctools-drawer, UHCBIN naming it (with the
    ending /), its scripts protected +s, UHC-Startup run at boot."""
    acts = _actions_of("uhctools", "UHC Tools", {"uhctools-drawer": "Work:UHC"})
    text = {a["textfile"]: a["text"] for a in acts if "textfile" in a}
    assert text["ENVARC:UHCBIN"] == "Work:UHC/" and text["ENVARC:UHC/ARCH"] == "os3"
    assert {"run": 'Protect "Work:UHC/S/#?" +s QUIET'} in acts
    startup = next(a for a in acts if "startup" in a)
    assert startup["lines"][1] == '  Execute "Work:UHC/UHC-Startup"'


def test_amipkg_receipt_and_boot_integration():
    """amipkg.yaml: what its Install script does (its own receipt), and the
    AMIPKG: assign and path at boot only with amipkg-system."""
    acts = _actions_of("amipkg", "amipkg", system={"kickstart": "47.115"})
    text = {a["textfile"]: a["text"] for a in acts if "textfile" in a}
    assert text["Work:amipkg/db/installed.txt"].startswith("amipkg|")
    assert "PROGDIR:amipkg-mui\n" in text["Work:amipkg/db/files/amipkg.files"]
    assert [a["lines"][1] for a in acts if "startup" in a] == ['  Assign >NIL: AMIPKG: "Work:amipkg"']
    assert not [a for a in _actions_of("amipkg", "amipkg", {"amipkg-system": False}) if "startup" in a]


def test_aminetbrowser_takes_the_build_for_the_cpu():
    """aminetbrowser.yaml: the 68000 build below a 68020, else the 68020 one,
    as AminetBrowser, with the Workbench's tool icon."""
    for cpu, build in (("68000", "AminetBrowser_000"), ("68020", "AminetBrowser_020"), ("68060", "AminetBrowser_020")):
        acts = _actions_of("aminetbrowser", "AminetBrowser", system={"kickstart": "40.68", "cpu": cpu})
        progs = [a for a in acts if a.get("newname") == "AminetBrowser"]
        assert [a["copy"] for a in progs] == ["AminetBrowser/" + build], cpu
    icon = next(a for a in acts if a.get("newname") == "AminetBrowser.info")
    assert icon["copy"] == "ENVARC:Sys/def_tool.info" and icon["to"] == "Work:AminetBrowser"

def test_kicksmash_icon_and_smashfs_at_boot():
    """boards/kicksmash.yaml: SmashTool's high-colour icon with a graphics card,
    and smashfs started at boot only with kicksmash-smashfs."""
    with open(os.path.join(BUILTIN_INCLUDES, "boards", "kicksmash.yaml")) as f:
        data = yaml.safe_load(f)
    defaults, _ = machine.declared_options(data["options"])
    step = next(s for s in data["step"] if s.get("name") == "Kicksmash 2.1")

    def actions(**options):
        m = machine.facts({"cpu": "68030"}, {**defaults, "graphics-card": "none", **options})
        return machine.apply(step, m)["actions"]

    def icon(acts):
        return [a["copy"].rsplit("/", 1)[1] for a in acts if str(a.get("copy")).endswith(".info")]

    assert icon(actions()) == ["SmashTool.info"]
    assert icon(actions(**{"graphics-card": "zz9000"})) == ["SmashTool_HiRes.info"]
    assert not [a for a in actions() if "startup" in a]
    startup = [a for a in actions(**{"kicksmash-smashfs": True}) if "startup" in a]
    assert startup[0]["lines"] == ["Run >NIL: <NIL: C:smashfs"]
    assert {a["to"] for a in actions() if a.get("copy", "").endswith(("/smash", "/smashftp"))} == {"C:"}

def test_daynaport_prefs_and_adapter(tmp_path):
    """boards/daynaport.yaml writes ENVARC:scsidayna.prefs (joining the Wi-Fi
    network only with daynaport-ssid); network: daynaport is an adapter the stacks
    know: its interface file and AmiNetXDuo's other-driver answers."""
    with open(os.path.join(BUILTIN_INCLUDES, "boards", "daynaport.yaml")) as f:
        data = yaml.safe_load(f)
    defaults, _ = machine.declared_options(data["options"])
    step = next(s for s in data["step"] if s.get("name") == "DaynaPORT SCSI driver 1.3")

    def prefs(**options):
        m = machine.facts({"cpu": "68000"}, {**defaults, **options})
        return [a["text"] for a in machine.apply(step, m)["actions"] if a.get("textfile")]

    assert prefs() == ["DEVICE=scsi.device\nDEVICEID=-1\nPRIORITY=0\nMODE=1\nAUTOCONNECT=0\nSSID=\nKEY=\n"]
    assert prefs(**{"daynaport-scsi-device": "gvpscsi.device", "daynaport-mode": 2, "daynaport-ssid": "Net",
                    "daynaport-key": "pw"}) == [
        "DEVICE=gvpscsi.device\nDEVICEID=-1\nPRIORITY=0\nMODE=2\nAUTOCONNECT=1\nSSID=Net\nKEY=pw\n"]

    b = Build({"options": {"network": "daynaport"}, "step": [{"include": "netinterface"}]}, str(tmp_path))
    iface = next(s for s in b.config["step"] if s.get("name") == "Network interface {network}")
    iface = {k: v for k, v in iface.items() if k != "when" and not k.startswith("_")}
    texts = [a["text"] for a in machine.apply(iface, b.machine(iface))["actions"] if a.get("textfile")]
    assert texts == ["device=scsidayna.device\nunit=0\n"]

    b = Build({"options": {"network": "daynaport"}, "step": [{"include": "aminetxduo"}]}, str(tmp_path))
    inst = next(s for s in b.config["step"] if "answer" in s)
    inst = {k: v for k, v in inst.items() if k != "when" and not k.startswith("_")}
    answers = machine.apply(inst, b.machine(inst))["answer"]
    assert [a["value"] for a in answers if a["prompt"] in ("Which network devices does", "file name of the card driver")] \
        == [["Other driver"], "scsidayna.device"]


def test_zz9000_drivers_release_and_firmware():
    """boards/zz9000.yaml: the drivers' release picks the archive and the firmware
    of the same release; the answers fit both installers' wording."""
    import re

    with open(os.path.join(BUILTIN_INCLUDES, "boards", "zz9000.yaml")) as f:
        data = yaml.safe_load(f)
    defaults, _ = machine.declared_options(data["options"])
    steps = {s["name"]: s for s in data["step"] if "name" in s}

    def step(name, **options):
        m = machine.facts({"kickstart": "47.115", "cpu": "68030"}, {**defaults, "rtg": "picasso96", **options})
        s = {k: v for k, v in steps[name].items() if k != "when"}
        return machine.apply(s, m)

    base = "https://github.com/BlitterStudio/zz9000-"
    assert step("ZZ9000 drivers {zz9000-drivers} (unpack)")["url"] == \
        base + "drivers/releases/download/v3.0.0-rc3/zz9000-drivers-v3.0.0-rc3.lha"
    fw = step("ZZ9000 firmware {zz9000-drivers} ({zz9000-firmware})", **{"zz9000-firmware": "zorro3-aga",
                                                                          "zz9000-drivers": "2.9.1"})
    assert fw["url"] == base + "firmware/releases/download/v2.9.1/zz9000-firmware-v2.9.1-zorro3-aga.zip"
    assert fw["actions"][1] == {"copy": "zz9000-firmware-v2.9.1-zorro3-aga/#?", "to": "SYS:Storage/ZZ9000Firmware"}
    assert machine.check(steps["ZZ9000 firmware {zz9000-drivers} ({zz9000-firmware})"]["when"],
                         machine.facts({}, defaults), "when") is False  # none: no firmware

    answers = step("ZZ9000 drivers {zz9000-drivers}", **{"zz9000-zorro": 3, "zz9000-usb": True})["answer"]

    def answer(prompt):
        return next(a["value"] for a in answers if re.search(a["prompt"], prompt, re.I | re.S))

    for p in ("Install ZZ9000.card (P96 RTG driver)?", "Install the ZZ9000 graphics driver for Picasso96?"):
        assert answer(p) is True
    for p in ("Which ZZ9000 Picasso96Settings profile", "Which ZZ9000 screen mode settings should be installed?"):
        assert answer(p) == "Zorro III high-memory profile"
    for p in ("Enter your unique Ethernet MAC address", "Type the network (MAC) address of your ZZ9000"):
        assert answer(p) == defaults["zz9000-mac"]
    for p in ("Install the Poseidon USB hardware driver", "Install the USB driver for Poseidon (zzusbhw.device)?"):
        assert answer(p) is True
    assert answer("Install the ZZ9000 versions of the AmiSSL libraries?") is False

    # INT2: ENVARC:ZZ9K_INT2, which the drivers take as INT2 whatever it holds
    assert step("ZZ9000 on INT2", **{"zz9000-int2": True})["actions"] == \
        [{"textfile": "ENVARC:ZZ9K_INT2", "text": "1"}]
    assert defaults["zz9000-int2"] is False
    assert machine.check(steps["ZZ9000 on INT2"]["when"], machine.facts({}, defaults), "when") is False


def test_neptune_picks_its_cpu_build_and_attaches_the_controllers(tmp_path):
    """neptune.yaml: the 020, 040 or 060 build for the machine's CPU; S:User-Startup
    starts the stack, then attaches neptune-hardware; boards/zz9000 includes it for
    zz9000-usb and attaches its own zzusbhw.device."""
    with open(os.path.join(BUILTIN_INCLUDES, "neptune.yaml")) as f:
        data = yaml.safe_load(f)
    defaults, _ = machine.declared_options(data["options"])
    steps = {s["name"]: s for s in data["step"] if "name" in s}

    def apply(name, cpu="68030", **options):
        m = machine.facts({"kickstart": "47.115", "cpu": cpu}, {**defaults, **options})
        return machine.apply(steps[name], m)

    for cpu, build in (("68020", "020"), ("68030", "020"), ("68040", "040"), ("68060", "060"), ("68080", "040")):
        url = apply("Neptune 6.5", cpu)["url"]
        assert url["url"].endswith(f"/v6.5/Neptune-6.5-{build}.lha") and url["icon"] == f"Neptune-6.5-{build}/Install.info"
    assert [a["value"] for a in apply("Neptune 6.5", **{"neptune-tools": True})["answer"]
            if a["function"] == "askoptions"] == [[0, 1, 2, 3]]
    assert apply("Neptune (startup)")["actions"] == [{"startup": "Neptune USB Stack", "lines": ["C:USBStart >NIL:"]}]
    assert apply("Neptune (startup)", **{"neptune-hardware": "freeway.device 0"})["actions"][1]["lines"] == \
        ["C:USBAddHardware >NIL: freeway.device 0 QUIET"]

    names = _plan_of(tmp_path, "boards/zz9000", {"rtg": "picasso96", "zz9000-usb": True}, **_OS32)
    assert names.index("Neptune 6.5") < names.index("Neptune (startup)") < names.index("ZZ9000 USB")
    assert "Neptune 6.5" not in _plan_of(tmp_path, "boards/zz9000", {"rtg": "picasso96"}, **_OS32)
