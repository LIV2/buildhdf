"""What the window remembers on this computer."""

from pathlib import Path

from PySide6.QtCore import QSettings

MAX_RECENT = 8


def settings() -> QSettings:
    return QSettings("buildhdf", "buildhdf-gui")


def recent_files() -> list[str]:
    value = settings().value("recent", [])
    return [value] if isinstance(value, str) else list(value or [])


def add_recent(path: Path):
    paths = [str(path)] + [p for p in recent_files() if p != str(path)]
    settings().setValue("recent", paths[:MAX_RECENT])
