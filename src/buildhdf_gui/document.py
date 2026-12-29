"""The build file being edited: its text is the truth, and the forms change pieces of it."""

from __future__ import annotations

import copy
import os
from pathlib import Path

import yaml
from PySide6.QtCore import QObject, QTimer, Signal
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QPlainTextEdit

from buildhdf import config
from buildhdf.build import Build

from . import yamledit

NEW = """\
target:
  image: amiga.hdf
  size: 1Gi
  partition:
    - {name: DH0, label: Workbench, size: 300Mi, bootable: true}
    - {name: DH1, label: Work, size: rest}

system:
  kickstart: "47.96"

step:
  - include: machines/a1200
  - include: os323
"""


class Document(QObject):
    changed = Signal()  # the text was read again: data, error, build and problems are new
    refused = Signal(str)  # an edit the form can't make

    def __init__(self, editor: QPlainTextEdit, parent=None):
        super().__init__(parent)
        self.editor = editor
        self.path: Path | None = None
        self.data: dict = {}
        self.error = ""  # why the text can't be read; data is then the last that could
        self.build: Build | None = None  # with its includes, or None when they don't resolve
        self.problems: list[str] = []
        self.timer = QTimer(self, singleShot=True, interval=250)
        self.timer.timeout.connect(self.read)
        editor.textChanged.connect(self.timer.start)

    @property
    def text(self) -> str:
        return self.editor.toPlainText()

    @property
    def base_dir(self) -> str:
        return str(self.path.parent if self.path else Path.home())

    def set_text(self, text: str, path: Path | None):
        self.path = path
        self.editor.setPlainText(text)
        self.editor.document().setModified(False)
        self.read()

    def read(self):
        self.timer.stop()
        self.error, self.build, self.problems = "", None, []
        try:
            data = yamledit.load(self.text)
            config.check(data)
            build = Build(copy.deepcopy(data), self.base_dir, validate=False)
        except yaml.YAMLError as error:
            mark = getattr(error, "problem_mark", None)
            where = f"line {mark.line + 1}: " if mark else ""
            self.error = f"{where}{getattr(error, 'problem', None) or error}"
        except yamledit.EditError as error:
            self.error = str(error)
        except (OSError, ValueError) as error:  # good YAML, but an include or a value isn't
            self.data = data
            self.problems = [str(error)]
        except Exception as error:  # noqa: BLE001 - half-typed text gives values of any kind
            self.data = data
            self.problems = [f"not a valid build: {error}"]
        else:
            self.data, self.build = data, build
            self.problems = build.option_problems() + [
                f"options: {name} is not used by any step (a typo?)" for name in build.unused_options()]
        self.changed.emit()

    def edit(self, change) -> bool:
        """Apply ``change(text) -> text``, as one step to undo."""
        if self.timer.isActive():  # typed just now
            self.read()
        old = self.text
        try:
            new = change(old)
        except (yamledit.EditError, yaml.YAMLError) as error:
            self.refused.emit(str(error))
            self.changed.emit()  # the form shows the file's value again
            return False
        except (AttributeError, IndexError, KeyError, TypeError):
            self.refused.emit("The form can't change this part of the file. Edit it on the YAML page.")
            self.changed.emit()
            return False
        if new != old:
            self._replace(old, new)
            self.read()
        return True

    def _replace(self, old: str, new: str):
        """Replace only what differs, so the cursor and the scroll position stay."""
        start = len(os.path.commonprefix([old, new]))
        room = min(len(old), len(new)) - start
        end = 0
        while end < room and old[-1 - end] == new[-1 - end]:
            end += 1

        def units(text):  # QTextCursor counts UTF-16 units
            return len(text.encode("utf-16-le")) // 2

        cursor = QTextCursor(self.editor.document())
        cursor.setPosition(units(old[:start]))
        cursor.setPosition(units(old[:len(old) - end]), QTextCursor.MoveMode.KeepAnchor)
        cursor.insertText(new[start:len(new) - end])

    # --- values -----------------------------------------------------------

    def get(self, *path, default=None):
        value = self.data
        for key in path:
            try:
                value = value[key]
            except (KeyError, IndexError, TypeError):
                return default
        return value

    def items(self, *path) -> list:
        value = self.get(*path)
        return value if isinstance(value, list) else []

    def set(self, path: tuple, value) -> bool:
        """Set a value, or with None or "" remove it."""
        if value is None or value == "":
            if self.get(*path) is None:
                return True
            return self.edit(lambda text: yamledit.delete(text, path))
        if self.get(*path) == value and type(self.get(*path)) is type(value):
            return True
        return self.edit(lambda text: yamledit.set_value(text, path, value))

    def host_path(self, path: str) -> str:
        """A chosen file as the build file names it: relative if it is near."""
        if not self.path:
            return path
        relative = os.path.relpath(path, self.base_dir)
        return path if relative.startswith(os.path.join("..", "..", "..")) else relative
