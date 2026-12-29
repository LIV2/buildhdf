"""The page for what goes on the disk: the build's steps, in order."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout, QHeaderView, QLabel, QLineEdit, QPushButton,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

from buildhdf.build import Build
from buildhdf.fetch import is_url

from . import yamledit

ARCHIVES = (".lha", ".lzh", ".zip")


def describe(step, number: int, summaries: dict) -> tuple[str, str]:
    """(name, what it does) of a step, as the list shows it."""
    if not isinstance(step, dict):
        return str(step), "Not a step"
    when = ", only on some machines" if "when" in step else ""
    if "include" in step:
        names = step["include"] if isinstance(step["include"], list) else [step["include"]]
        names = [str(n).removesuffix(".yaml") for n in names]
        return ", ".join(names), "; ".join(summaries.get(n, "Include file") for n in names) + when
    try:
        name = Build.step_name(step, number)
    except (KeyError, IndexError, TypeError):  # half typed
        return f"step {number}", "Not a complete step"
    if "base" in step:
        return name, "Copies an existing disk" + when
    if "fail" in step:
        return name, "Stops the build" + when
    if "job" in step:
        return name, "Job file" + when
    source = step.get("url") or step.get("host")
    if source:
        text = source if isinstance(source, str) else "Several packages" if isinstance(source, list) else \
            str(source.get("url") or source.get("host"))
        return name, text + (f" → {step['to']}" if step.get("to") else "") + when
    return name, "Custom step" + when


class IncludeDialog(QDialog):
    """Choose from the include files that come with buildhdf, and the user's own."""

    def __init__(self, parent, includes, used: set):
        super().__init__(parent)
        self.setWindowTitle("Add software")
        self.resize(720, 560)
        self.filter = QLineEdit(placeholderText="Search")
        self.filter.setClearButtonEnabled(True)
        self.filter.textChanged.connect(self._filter)
        self.list = QTreeWidget(rootIsDecorated=False)
        self.list.setHeaderLabels(["Name", "What it is"])
        for name, path, summary in includes:
            item = QTreeWidgetItem([name, summary])
            item.setToolTip(1, summary)
            item.setToolTip(0, path)
            if name in used:
                item.setDisabled(True)
                item.setText(1, f"{summary} (already in the build)")
            else:
                item.setCheckState(0, Qt.CheckState.Unchecked)
            self.list.addTopLevelItem(item)
        self.list.resizeColumnToContents(0)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.add_button = buttons.addButton("Add", QDialogButtonBox.ButtonRole.AcceptRole)
        self.add_button.setEnabled(False)
        self.list.itemChanged.connect(lambda *_: self.add_button.setEnabled(bool(self.chosen())))
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(self.filter)
        layout.addWidget(self.list)
        layout.addWidget(buttons)

    def _items(self):
        return [self.list.topLevelItem(i) for i in range(self.list.topLevelItemCount())]

    def _filter(self, text):
        for item in self._items():
            item.setHidden(text.lower() not in f"{item.text(0)} {item.text(1)}".lower())

    def chosen(self) -> list[str]:
        return [i.text(0) for i in self._items() if not i.isDisabled() and i.checkState(0) == Qt.CheckState.Checked]


class PackageDialog(QDialog):
    """A package to install: an archive on the internet or here, or a folder."""

    def __init__(self, parent, document, step: dict | None = None):
        super().__init__(parent)
        self.document = document
        step = step or {}
        self.setWindowTitle("Edit package" if step else "Add package")
        self.setMinimumWidth(620)
        self.source = QLineEdit(str(step.get("url") or step.get("host") or ""))
        self.source.setPlaceholderText("http://aminet.net/util/moni/xSysInfo.lha")
        archive, folder = QPushButton("File…"), QPushButton("Folder…")
        archive.clicked.connect(self._pick_file)
        folder.clicked.connect(self._pick_folder)
        row = QHBoxLayout()
        row.addWidget(self.source, 1)
        row.addWidget(archive)
        row.addWidget(folder)
        self.to = QLineEdit(str(step.get("to") or ""))
        self.to.setPlaceholderText("Work:SnoopDos")
        self.name = QLineEdit(str(step.get("name") or ""))
        self.name.setPlaceholderText("Optional")
        hint = QLabel("Leave “Copy to” empty to run the package's own installer. For a package without an "
                      "installer, give the drawer to copy it to.")
        hint.setWordWrap(True)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.ok = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.source.textChanged.connect(self._update)
        form = QFormLayout(self)
        form.addRow("URL, file or folder:", row)
        form.addRow("Copy to:", self.to)
        form.addRow("Name:", self.name)
        form.addRow(hint)
        form.addRow(buttons)
        self._update()

    def _update(self):
        self.ok.setEnabled(bool(self.source.text().strip()))

    def _pick_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Choose a package", self.document.base_dir,
                                              "Archives (*.lha *.lzh *.zip);;All files (*)")
        if path:
            self.source.setText(self.document.host_path(path))

    def _pick_folder(self):
        path = QFileDialog.getExistingDirectory(self, "Choose a folder", self.document.base_dir)
        if path:
            self.source.setText(self.document.host_path(path))

    def values(self) -> dict:
        source = self.source.text().strip()
        key = "url" if is_url(source) or source.lower().endswith(ARCHIVES) else "host"
        return {"name": self.name.text().strip(), key: source, "to": self.to.text().strip()}


class SoftwarePage(QWidget):
    show_line = Signal(int)  # show this line of the file

    def __init__(self, document, includes):
        super().__init__()
        self.document, self.includes = document, includes
        self.list = QTreeWidget(rootIsDecorated=False)
        self.list.setHeaderLabels(["", "Step", "What it does"])
        self.list.header().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.list.header().resizeSection(1, 260)
        self.list.itemDoubleClicked.connect(lambda *_: self.edit_step())
        self.list.currentItemChanged.connect(lambda *_: self._update_buttons())
        self.buttons = {}
        side = QVBoxLayout()
        for text, slot in (("Add software…", self.add_software), ("Add package…", self.add_package),
                           ("Add include or job file…", self.add_file), (None, None), ("Edit…", self.edit_step),
                           ("Remove", self.remove), ("Move up", lambda: self.move(-1)),
                           ("Move down", lambda: self.move(1))):
            if text is None:
                side.addSpacing(16)
                continue
            self.buttons[text] = button = QPushButton(text)
            button.clicked.connect(lambda _=False, slot=slot: slot())
            side.addWidget(button)
        side.addStretch()
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel("These are installed on the new disk, from top to bottom."))
        row = QHBoxLayout()
        row.addWidget(self.list, 1)
        row.addLayout(side)
        layout.addLayout(row)
        document.changed.connect(self.refresh)

    @property
    def steps(self) -> list:
        return self.document.items("step")

    def refresh(self, select: int | None = None):
        row = self.current() if select is None else select
        summaries = {name: summary for name, _, summary in self.includes()}
        self.list.clear()
        for i, step in enumerate(self.steps, 1):
            name, text = describe(step, i, summaries)
            item = QTreeWidgetItem([str(i), name, text])
            item.setToolTip(2, text)
            self.list.addTopLevelItem(item)
        if self.steps:
            self.list.setCurrentItem(self.list.topLevelItem(min(max(row, 0), len(self.steps) - 1)))
        self._update_buttons()

    def current(self) -> int:
        return self.list.indexOfTopLevelItem(self.list.currentItem()) if self.list.currentItem() else -1

    def _update_buttons(self):
        row, count = self.current(), self.list.topLevelItemCount()
        self.buttons["Edit…"].setEnabled(row >= 0)
        self.buttons["Remove"].setEnabled(row >= 0)
        self.buttons["Move up"].setEnabled(row > 0)
        self.buttons["Move down"].setEnabled(0 <= row < count - 1)

    def add_steps(self, steps: list[dict]):
        """Add the steps after the last one."""
        def change(text):
            for i, step in enumerate(steps, len(self.steps)):
                text = yamledit.insert_item(text, ("step",), i, step)
            return text

        if self.document.edit(change):
            self.refresh(len(self.steps) - 1)

    def add_software(self):
        used = set()
        for step in self.steps:
            names = step.get("include", []) if isinstance(step, dict) else []
            used |= {str(n).removesuffix(".yaml") for n in (names if isinstance(names, list) else [names])}
        dialog = IncludeDialog(self, self.includes(), used)
        if dialog.exec():
            self.add_steps([{"include": name} for name in dialog.chosen()])

    def add_package(self):
        dialog = PackageDialog(self, self.document)
        if dialog.exec():
            self.add_steps([{k: v for k, v in dialog.values().items() if v}])

    def add_file(self):
        path, _ = QFileDialog.getOpenFileName(self, "Add an include or job file", self.document.base_dir,
                                              "YAML files (*.yaml *.yml)")
        if path:
            from buildhdf.search import _is_include

            key = "include" if _is_include(path) else "job"
            self.add_steps([{key: self.document.host_path(path)}])

    def edit_step(self):
        row = self.current()
        if row < 0:
            return
        step = self.steps[row]
        source = (step.get("url") or step.get("host")) if isinstance(step, dict) else None
        if not isinstance(source, str) or ("url" in step and "host" in step):
            self.show_line.emit(yamledit.line_of(self.document.text, ("step", row)))
            return
        dialog = PackageDialog(self, self.document, step)
        if dialog.exec():
            self.update_package(row, dialog.values())

    def update_package(self, row: int, values: dict):
        old = self.steps[row]

        def change(text):  # set before deleting: the step is never empty
            for key, value in values.items():
                if value and str(old.get(key) or "") != value:
                    text = yamledit.set_value(text, ("step", row, key), value)
            for key in ("url", "host", "to", "name"):
                if key in old and not values.get(key):
                    text = yamledit.delete(text, ("step", row, key))
            return text

        self.document.edit(change)

    def remove(self):
        row = self.current()
        if row >= 0:
            self.document.edit(lambda text: yamledit.delete(text, ("step", row)))

    def move(self, by: int):
        row = self.current()
        if row >= 0 and 0 <= row + by < len(self.steps):
            if self.document.edit(lambda text: yamledit.move_item(text, ("step",), row, row + by)):
                self.refresh(row + by)
