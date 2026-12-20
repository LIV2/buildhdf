"""Choosing by the machine (``system:``): ``when:`` conditions, ``{cpu}``-style
placeholders and CPU-keyed maps, in build steps and job files.

``when:`` on any list entry (a build step, an answer, an action, a volume, a
command rule) keeps the entry only if the machine matches; it is a mapping, and
every key in it must hold::

    when: {cpu: ">=68040"}                 # a comparison: >= > <= < = !=
    when: {cpu: [68040, 68060]}            # a list: any of them
    when: {fpu: true}                      # fpu: true/false = has one / has none
    when: {mmu: false}                     # mmu: the same, for the MMU
    when: {model: A1200, kickstart: ">=47"}
    when: {not: {model: A4000}}            # not: the mapping does not hold
    when: {any: [{cpu: 68060}, {model: A4000}]}   # any: one of them holds

Keys are system: entries: ``cpu``, ``fpu``, ``mmu``, ``model``, ``kickstart``,
``vblank``, ``chiprev``, ``os``, ``total-mem``, ``graphics-mem``, with the same
defaults as the script sees. ``mmu`` (true/false) defaults to the CPU's: a 68030,
68040 or 68060 has one, unless the cpu is an EC part (``68EC030``); a 68020 (without
a 68851), 68080 or older has none. CPUs compare in their order (68000 < 68010 < … < 68060 < 68080),
Kickstarts as versions (``">=47"`` holds for 47.96), memory and vblank as numbers;
everything else is compared as text, ignoring case.

In every string, ``{cpu}`` (68060), ``{cpu-short}`` (060), ``{fpu}``, ``{model}``,
``{kickstart}``, ``{chiprev}`` and ``{vblank}`` become the machine's values.
Other braces are left alone.

``options:`` (a build's, an included file's defaults, a job's) are named values
of your own, such as ``glowicons: false``: a ``when:`` key (``when: {glowicons:
true}``) and a placeholder (``{glowicons}``). A string that is just one option's
placeholder (``value: "{glowicons}"``) becomes its value as it is: a boolean, a
number or a list.

A mapping whose keys are all CPUs (and perhaps ``default``) is a choice by CPU:
it becomes the value for the fastest CPU that is not faster than the machine's,
else ``default``::

    copy: {68060: bin/tool.060, 68040: bin/tool.040, default: bin/tool.000}
"""

from __future__ import annotations

import re

from .config import ConfigError

CPUS = ("68000", "68010", "68020", "68030", "68040", "68060", "68080")

DEFAULTS = {
    "cpu": "68020",
    "fpu": "NOFPU",
    "model": "A1200",
    "kickstart": "40.68",
    "vblank": "50",
    "chiprev": "AGA",
    "os": "AmigaOS",
    "total-mem": "9437184",
    "graphics-mem": "1048576",
}
NUMERIC = ("vblank", "total-mem", "graphics-mem")
PLACEHOLDERS = ("cpu", "cpu-short", "fpu", "model", "kickstart", "chiprev", "vblank")
NO_FPU = ("", "nofpu", "none", "no", "0", "false")
MMU_CPUS = ("68030", "68040", "68060")

RESERVED = set(DEFAULTS) | set(PLACEHOLDERS) | {"mmu", "not", "any", "resident", "rom", "boards", "devices", "ports",
                                               "media"}  # media: {media}/..., the media folders (search.py)
_NAME = re.compile(r"^[a-z][a-z0-9_-]*$")
_PLACEHOLDER = re.compile(r"\{([a-z][a-z0-9_-]*)\}")
_OP = re.compile(r"^\s*(>=|<=|!=|==|=|>|<)?\s*(.*?)\s*$")


def cpu_name(value) -> str | None:
    """"68040" for 68040, "68040", "040" or "68LC040"-ish spellings; None if not a CPU."""
    s = str(value).strip().upper()
    if s in ("DEFAULT", ""):
        return None
    m = re.fullmatch(r"(?:68(?:EC|LC)?)?0?([0-8][0-8]0)", s)
    if not m:
        return None
    name = "68" + m[1].zfill(3)
    return name if name in CPUS else None


def check_options(options, where: str = "options") -> dict:
    """``options:`` checked: names in lower case that aren't system: keys, and
    values that are booleans, numbers, text or lists of those."""
    if options is None:
        return {}
    if not isinstance(options, dict):
        raise ConfigError(f"{where}: expected a mapping like {{glowicons: false}}")
    for name, value in options.items():
        if not isinstance(name, str) or not _NAME.match(name):
            raise ConfigError(f"{where}: {name!r}: an option's name is lower case: letters, digits, - and _")
        if name in RESERVED:
            raise ConfigError(f"{where}: {name!r} is a system: key, a when: word or {{media}}; "
                              "give the option another name")
        values = value if isinstance(value, list) else [value]
        if not all(isinstance(v, (bool, int, float, str)) for v in values):
            raise ConfigError(f"{where}: {name}: expected true/false, a number, text or a list of those")
    return dict(options)


OPTION_KEYS = ("default", "choices", "help")


def declared_options(options, where: str = "options") -> tuple[dict, dict]:
    """An included file's ``options:``: each a plain default (``glowicons: true``) or
    a declaration, ``{default: classic, choices: [classic, lcars, none], help: the
    dock's look}``. Returns the defaults and the declarations, name -> {"choices": a
    list or None, "help": text}. A default that is true or false allows just those."""
    if options is None:
        return {}, {}
    if not isinstance(options, dict):
        raise ConfigError(f"{where}: expected a mapping like {{glowicons: false}}")
    defaults, decls = {}, {}
    for name, value in options.items():
        choices, help_text = None, ""
        if isinstance(value, dict):
            extra = set(value) - set(OPTION_KEYS)
            if extra or "default" not in value:
                raise ConfigError(f"{where}: {name}: a declaration has default:, and perhaps choices: and "
                                  f"help:" + (f" (not {', '.join(sorted(map(str, extra)))})" if extra else ""))
            value, choices, help_text = value["default"], value.get("choices"), value.get("help") or ""
            if choices is not None:
                if not isinstance(choices, list) or not choices or not all(
                        isinstance(c, (bool, int, float, str)) for c in choices):
                    raise ConfigError(f"{where}: {name}: choices: expected a list of values")
                if not option_allows(choices, value):
                    raise ConfigError(f"{where}: {name}: the default {value!r} is not one of its choices")
        if choices is None and isinstance(value, bool):
            choices = [True, False]
        defaults[name] = value
        decls[name] = {"choices": choices, "help": str(help_text)}
    check_options(defaults, where)
    return defaults, decls


def option_allows(choices, value) -> bool:
    """Whether ``value`` (or each value of a list) is one of ``choices``, compared
    as text, ignoring case: 256 is "256", true is "true"."""
    allowed = {_text(c).strip().lower() for c in choices}
    return all(_text(v).strip().lower() in allowed for v in (value if isinstance(value, list) else [value]))


def _text(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return ",".join(_text(v) for v in value)
    return str(value)


def facts(system: dict | None, options: dict | None = None) -> dict:
    """The machine's values that conditions and placeholders use, as strings,
    and the options under ``_options``."""
    system = system or {}
    out = {k: str(system.get(k, v)) for k, v in DEFAULTS.items()}
    out["_options"] = check_options(options)
    raw_cpu = out["cpu"]
    out["cpu"] = cpu_name(out["cpu"]) or out["cpu"]  # an unknown one is an error only when compared
    if "mmu" in system:
        out["mmu"] = _text(system["mmu"])
    else:
        out["mmu"] = _text(out["cpu"] in MMU_CPUS and "EC" not in raw_cpu.upper())
    out["cpu-short"] = out["cpu"][2:] if out["cpu"] in CPUS else out["cpu"]
    return out


def _cpu_rank(machine: dict, where: str) -> int:
    if machine["cpu"] not in CPUS:
        raise ConfigError(f"{where}: system: cpu: {machine['cpu']!r} is not one of {', '.join(CPUS)}")
    return CPUS.index(machine["cpu"])


def _version(text) -> tuple:
    parts = re.findall(r"\d+", str(text))
    if not parts:
        raise ConfigError(f"when: kickstart: {text!r} is not a version")
    return tuple(int(p) for p in parts)


def _compare(key: str, have: str, want, where: str) -> bool:
    if isinstance(want, list):
        if not want:
            raise ConfigError(f"{where}: {key}: an empty list matches nothing")
        return any(_compare(key, have, w, where) for w in want)
    if key == "fpu" and isinstance(want, bool):
        return (have.strip().lower() not in NO_FPU) == want
    if key == "mmu":
        if not isinstance(want, bool):
            raise ConfigError(f"{where}: mmu: expected true or false (not {want!r})")
        return (have.strip().lower() not in NO_FPU) == want
    if isinstance(want, (dict, bool)) or want is None:
        raise ConfigError(f"{where}: {key}: expected a value, a comparison like \">=68040\" or a list "
                          f"(not {want!r})")
    op, value = _OP.match(str(want)).groups()
    op = {"==": "=", None: "="}.get(op, op)
    if key == "cpu":
        cpu = cpu_name(value)
        if cpu is None:
            raise ConfigError(f"{where}: cpu: {value!r} is not one of {', '.join(CPUS)}")
        a, b = _cpu_rank({"cpu": have}, where), CPUS.index(cpu)
    elif key == "kickstart":
        a, b = _version(have), _version(value)
        if op in ("=", "!="):  # "47" is every 47.x
            a = a[:len(b)]
    elif key in NUMERIC:
        try:
            a, b = int(have), int(value)
        except ValueError:
            raise ConfigError(f"{where}: {key}: {value!r} is not a number") from None
    else:
        if op not in ("=", "!="):
            raise ConfigError(f"{where}: {key}: {op} compares numbers, CPUs and versions, not text")
        a, b = have.lower(), value.lower()
    return {"=": a == b, "!=": a != b, ">": a > b, ">=": a >= b, "<": a < b, "<=": a <= b}[op]


def _compare_option(key: str, have, want, where: str) -> bool:
    """An option against a when: value: as text ignoring case (true is true),
    numbers also with >= > <= <. A list option matches when one of its values does."""
    if isinstance(want, list):
        if not want:
            raise ConfigError(f"{where}: {key}: an empty list matches nothing")
        return any(_compare_option(key, have, w, where) for w in want)
    if isinstance(want, dict) or want is None:
        raise ConfigError(f"{where}: {key}: expected a value, a comparison or a list (not {want!r})")
    if isinstance(have, list):
        return any(_compare_option(key, h, want, where) for h in have)
    if isinstance(want, bool) or isinstance(have, bool):
        op, value = "=", _text(want)
    else:
        op, value = _OP.match(str(want)).groups()
        op = {"==": "=", None: "="}.get(op, op)
    if op in ("=", "!="):
        return (_text(have).lower() == value.lower()) == (op == "=")
    try:
        a, b = float(have), float(value)
    except (TypeError, ValueError):
        raise ConfigError(f"{where}: {key}: {op} compares numbers (the option is {have!r})") from None
    return {">": a > b, ">=": a >= b, "<": a < b, "<=": a <= b}[op]


def check(when, machine: dict, where: str = "when") -> bool:
    """True if ``when`` (a mapping, see the module notes) holds for ``machine``
    (from :func:`facts`)."""
    if not isinstance(when, dict) or not when:
        raise ConfigError(f"{where}: expected a mapping like {{cpu: \">=68040\"}} (not {when!r})")
    ok = True
    for key, want in when.items():
        if key == "not":
            ok &= not check(want, machine, f"{where}: not")
        elif key == "any":
            if not isinstance(want, list) or not want:
                raise ConfigError(f"{where}: any: expected a list of mappings")
            ok &= any([check(w, machine, f"{where}: any") for w in want])
        elif key in DEFAULTS or key == "mmu":
            ok &= _compare(key, machine[key], want, where)
        elif key in machine.get("_options", {}):
            ok &= _compare_option(key, machine["_options"][key], want, where)
        else:
            known = list(DEFAULTS) + ["mmu", "not", "any"] + [f"{o} (option)" for o in machine.get("_options", {})]
            raise ConfigError(f"{where}: unknown key {key!r}: not a system: key or an option "
                              f"(one of {', '.join(known)})")
    return bool(ok)


def substitute(text: str, machine: dict):
    """Placeholders filled in. Just one option's placeholder gives its value as
    it is (a boolean, a number, a list)."""
    options = machine.get("_options", {})
    whole = _PLACEHOLDER.fullmatch(text)
    if whole and whole[1] in options:
        value = options[whole[1]]
        return list(value) if isinstance(value, list) else value

    def repl(m):
        if m[1] in PLACEHOLDERS:
            return machine[m[1]]
        if m[1] in options:
            return _text(options[m[1]])
        return m[0]

    return _PLACEHOLDER.sub(repl, text)


def used_options(value, found: set | None = None) -> set:
    """The names a config uses as when: keys or placeholders (to spot an option
    nothing uses: a typo)."""
    found = set() if found is None else found
    if isinstance(value, str):
        found.update(_PLACEHOLDER.findall(value))
    elif isinstance(value, list):
        for v in value:
            used_options(v, found)
    elif isinstance(value, dict):
        for k, v in value.items():
            if k in ("when", "_when"):
                for w in (v if k == "_when" else [v]):
                    _when_keys(w, found)
            else:
                used_options(v, found)
    return found


def _when_keys(when, found: set):
    if isinstance(when, dict):
        for k, v in when.items():
            if k == "not":
                _when_keys(v, found)
            elif k == "any":
                for w in v if isinstance(v, list) else []:
                    _when_keys(w, found)
            else:
                found.add(k)


def _cpu_choice(mapping: dict) -> bool:
    keys = [str(k).strip().lower() for k in mapping]
    return (bool(keys) and all(k == "default" or cpu_name(k) for k in keys)
            and any(k != "default" for k in keys))


def choose_cpu(mapping: dict, machine: dict, where: str = "choice"):
    """The value for the fastest CPU in ``mapping`` that is not faster than the
    machine's, else its ``default``."""
    have = _cpu_rank(machine, where)
    best, default = None, []
    for k, v in mapping.items():
        if str(k).strip().lower() == "default":
            default = [v]
            continue
        rank = CPUS.index(cpu_name(k))
        if rank <= have and (best is None or rank > best[0]):
            best = (rank, v)
    if best is not None:
        return best[1]
    if default:
        return default[0]
    raise ConfigError(f"{where}: nothing for a {machine['cpu']} (only "
                      f"{', '.join(str(k) for k in mapping)}); add a default:")


def apply(value, machine: dict, where: str = "config", skip=("system", "options")):
    """``value`` with list entries whose ``when:`` fails dropped (the ``when:`` of
    the others removed), CPU choices made and placeholders filled in. The keys
    in ``skip`` are kept as they are (the machine description itself). Applying
    it again changes nothing, so a build step and its job can both do it."""
    if isinstance(value, str):
        return substitute(value, machine)
    if isinstance(value, list):
        out = []
        for i, item in enumerate(value, 1):
            here = f"{where}[{i}]"
            if isinstance(item, dict) and "when" in item:
                if not check(item["when"], machine, f"{here}: when"):
                    continue
                item = {k: v for k, v in item.items() if k != "when"}
            out.append(apply(item, machine, here, ()))
        return out
    if isinstance(value, dict):
        if "when" in value:
            raise ConfigError(f"{where}: when: works on list entries (steps, answers, actions, volumes, "
                              f"command rules), not here")
        if _cpu_choice(value):
            return apply(choose_cpu(value, machine, where), machine, where, ())
        return {k: (v if k in skip else apply(v, machine, f"{where}.{k}" if where else str(k), ()))
                for k, v in value.items()}
    return value
