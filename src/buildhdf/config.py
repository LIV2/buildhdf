"""Loading job and build files: YAML (.yaml/.yml), or TOML (.toml) for older files.

YAML turns an unquoted ``40.10`` into the number 40.1, which loses the revision of a
version. Version fields must therefore be strings (``kickstart: "40.68"``), and
:func:`check` rejects numbers there with a clear message.
"""

from __future__ import annotations

import os

VERSION_KEYS = ("kickstart",)


class ConfigError(ValueError):
    pass


def load(path: str) -> dict:
    ext = os.path.splitext(path)[1].lower()
    with open(path, "rb") as f:
        raw = f.read()
    if ext == ".toml":
        import tomllib

        data = tomllib.loads(raw.decode("utf-8"))
    else:
        import yaml

        try:
            data = yaml.safe_load(raw.decode("utf-8")) or {}
        except yaml.YAMLError as e:
            raise ConfigError(f"{path}: {e}") from None
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: expected a mapping at the top level")
    check(data, path)
    return data


def _check_system(system: dict, where: str):
    for key in VERSION_KEYS:
        if isinstance(system.get(key), float):
            raise ConfigError(f'{where}: write {key} as a quoted string, e.g. {key}: "{system[key]}" '
                              f'(an unquoted version is read as a number and loses its revision)')
    for name, ver in (system.get("resident") or {}).items():
        if isinstance(ver, float):
            raise ConfigError(f'{where}: write the version of {name} as a quoted string, e.g. "{ver}"')


def check(data: dict, where: str = "config"):
    _check_system(data.get("system") or {}, f"{where}: system")
    for i, step in enumerate(data.get("step") or [], 1):
        if isinstance(step, dict):
            _check_system(step.get("system") or {}, f"{where}: step {i}: system")
    for spec in (data.get("target") or {}).get("filesystem") or []:
        if isinstance(spec.get("version"), float):
            raise ConfigError(f'{where}: target.filesystem: write version as a quoted string, e.g. "{spec["version"]}"')
