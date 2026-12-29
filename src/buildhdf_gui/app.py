"""Main window: the build file, its pages, and running it."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction, QFontDatabase, QIcon, QKeySequence
from PySide6.QtWidgets import (
    QApplication, QFileDialog, QInputDialog, QLabel, QMainWindow, QMessageBox, QPlainTextEdit, QSplitter, QTabWidget,
    QToolBar, QVBoxLayout, QWidget,
)

from buildhdf import stepcache
from buildhdf.cli import _size
from buildhdf.realdisk import RealDiskError, check
from buildhdf.search import list_includes

from .document import NEW, Document
from .imagewindow import ImageWindow
from .optionspage import OptionsPage
from .runner import Runner
from .scriptwindow import ScriptWindow
from .settings import add_recent, recent_files, settings
from .setuppage import SetupPage
from .softwarepage import SoftwarePage

FILTER = "Build files (*.yaml *.yml);;All files (*)"


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.windows: list[QWidget] = []  # image and script windows
        self._includes: tuple[str, list] | None = None
        self.editor = QPlainTextEdit()
        self.editor.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.editor.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.document = Document(self.editor, self)
        self.setup = SetupPage(self.document, self.includes)
        self.software = SoftwarePage(self.document, self.includes)
        self.software.show_line.connect(self.show_line)
        self.options = OptionsPage(self.document)
        self.tabs = QTabWidget()
        self.forms = (self.setup, self.software, self.options)
        for page, title in zip((*self.forms, self.editor), ("Disk and Amiga", "Software", "Options", "YAML")):
            self.tabs.addTab(page, title)
        self.problem = QLabel(wordWrap=True, textFormat=Qt.TextFormat.PlainText)
        self.problem.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.problem.setStyleSheet("background: #8a5a00; color: white; padding: 6px; border-radius: 4px;")
        top = QWidget()
        layout = QVBoxLayout(top)
        layout.addWidget(self.problem)
        layout.addWidget(self.tabs)
        self.runner = Runner()
        self.runner.started.connect(self._update_actions)
        self.runner.finished.connect(self._run_finished)
        self.runner.status.setText("Check shows what the build will do. Build makes the disk.")
        self.split = QSplitter(Qt.Orientation.Vertical)
        self.split.addWidget(top)
        self.split.addWidget(self.runner)
        self.split.setSizes([520, 220])
        self.split.setCollapsible(0, False)
        self.setCentralWidget(self.split)

        self._build_menus()
        self.document.changed.connect(self._show_problems)
        self.document.refused.connect(lambda text: self.statusBar().showMessage(text, 10000))
        self.editor.document().modificationChanged.connect(self.setWindowModified)
        self.building = False
        self.resize(1080, 820)
        geometry = settings().value("geometry")
        if geometry:
            self.restoreGeometry(geometry)
        self._set_document(NEW, None)

    # --- construction -----------------------------------------------------

    def _action(self, menu, text, slot, shortcut=None, tip=None, checkable=False):
        action = QAction(text, self)
        action.setCheckable(checkable)
        if slot:
            action.triggered.connect(lambda _=False: slot())
        if shortcut:
            action.setShortcut(shortcut)
        if tip:
            action.setToolTip(tip)
            action.setStatusTip(tip)
        menu.addAction(action)
        return action

    def _build_menus(self):
        keys = QKeySequence.StandardKey
        menu = self.menuBar().addMenu("&File")
        new = self._action(menu, "&New", self.new, keys.New)
        open_ = self._action(menu, "&Open…", self.open, keys.Open)
        self.recent = menu.addMenu("Open &recent")
        self.recent.aboutToShow.connect(self._fill_recent)
        save = self._action(menu, "&Save", self.save, keys.Save)
        self._action(menu, "Save &as…", self.save_as, "Ctrl+Shift+S")
        menu.addSeparator()
        self._action(menu, "&Quit", self.close, "Ctrl+Q")

        edit = self.menuBar().addMenu("&Edit")
        self.undo = self._action(edit, "&Undo", self.editor.undo, keys.Undo)
        self.redo = self._action(edit, "&Redo", self.editor.redo, keys.Redo)
        self.undo.setEnabled(False)
        self.redo.setEnabled(False)
        self.editor.undoAvailable.connect(self.undo.setEnabled)
        self.editor.redoAvailable.connect(self.redo.setEnabled)

        build = self.menuBar().addMenu("&Build")
        self.check_action = self._action(build, "&Check", self.check, "F7",
                                         "Show what the build will do and what would stop it, without writing anything")
        self.build_action = self._action(build, "&Build", self.build, "F5", "Make the disk and install everything on it")
        self.from_action = self._action(build, "Build again &from step…", self.build_from,
                                        tip="Run this step and the ones after it again, even if nothing changed")
        self.stop_action = self._action(build, "&Stop", self.runner.stop, "Ctrl+.")
        build.addSeparator()
        self.no_cache = self._action(build, "Run e&very step", None, checkable=True,
                                     tip="Don't use the saved results of earlier builds")
        self.updates = self._action(build, "Look for newer &downloads", None, checkable=True,
                                    tip="Ask the servers for newer files. Without it, Check doesn't use the network")
        self.updates.setChecked(True)
        self.full_log = self._action(build, "Show the full &log", None, checkable=True,
                                     tip="After the build, list everything that each step did")

        tools = self.menuBar().addMenu("&Tools")
        self.browse_action = self._action(tools, "&Browse the built image", self.browse_built, "Ctrl+B",
                                          "Look at the files on the image this build makes")
        self._action(tools, "Browse an &image…", self.browse, "Ctrl+Shift+B")
        self._action(tools, "Installer &scripts…", self.scripts)
        tools.addSeparator()
        self.cache_action = self._action(tools, "Step &cache…", self.step_cache)

        bar = QToolBar("Main", movable=False)
        self.addToolBar(bar)
        bar.addActions([new, open_, save])
        bar.addSeparator()
        bar.addActions([self.check_action, self.build_action, self.stop_action])
        bar.addSeparator()
        bar.addAction(self.browse_action)

    def includes(self) -> list:
        """The include files this build can use: (name, path, summary)."""
        folder = str(self.document.path.parent) if self.document.path else None
        if self._includes is None or self._includes[0] != folder:
            self._includes = (folder, list_includes(folder))
        return self._includes[1]

    # --- state ------------------------------------------------------------

    def _show_problems(self):
        document = self.document
        if document.error:
            text = f"The YAML can't be read: {document.error}"
        else:
            text = "\n".join(document.problems)
        self.problem.setText(text)
        self.problem.setVisible(bool(text))
        for page in self.forms:  # they show the last readable text: changing it would be wrong
            page.setEnabled(not document.error)
        self._update_actions()

    def _update_actions(self):
        idle = not self.runner.running
        ready = idle and not self.document.error
        for action in (self.check_action, self.build_action, self.from_action):
            action.setEnabled(ready)
        self.stop_action.setEnabled(not idle)
        self.cache_action.setEnabled(idle)
        image = self.image_path()
        self.browse_action.setEnabled(idle and image is not None and image.exists())

    def image_path(self) -> Path | None:
        image = self.document.get("target", "image")
        if not isinstance(image, str) or not image:
            return None
        return Path(self.document.base_dir, os.path.expanduser(image))

    def show_line(self, line: int):
        self.tabs.setCurrentWidget(self.editor)
        cursor = self.editor.textCursor()
        cursor.setPosition(self.editor.document().findBlockByNumber(line).position())
        self.editor.setTextCursor(cursor)
        self.editor.centerCursor()
        self.editor.setFocus()

    # --- files ------------------------------------------------------------

    def _update_title(self):
        name = self.document.path.name if self.document.path else "Untitled"
        self.setWindowTitle(f"{name}[*] – buildhdf")
        self.setWindowModified(self.editor.document().isModified())

    def _set_document(self, text: str, path: Path | None):
        self._includes = None
        self.document.set_text(text, path)
        self._update_title()

    def _error(self, title, error):
        QMessageBox.critical(self, title, str(error))

    def may_close(self) -> bool:
        if not self.editor.document().isModified():
            return True
        buttons = QMessageBox.StandardButton
        answer = QMessageBox.question(self, "Unsaved build file", "Save changes to this build file?",
                                      buttons.Save | buttons.Discard | buttons.Cancel)
        if answer == buttons.Save:
            return self.save()
        return answer == buttons.Discard

    def _folder(self) -> str:
        return self.document.base_dir

    def new(self):
        if self.may_close():
            self._set_document(NEW, None)

    def open(self):
        if self.may_close():
            name, _ = QFileDialog.getOpenFileName(self, "Open build file", self._folder(), FILTER)
            if name:
                self.load(Path(name))

    def load(self, path: Path) -> bool:
        path = Path(os.path.abspath(path))
        try:
            text = path.read_text(encoding="utf-8-sig")
        except (OSError, ValueError) as error:
            self._error("Cannot open build file", f"{path}\n\n{error}")
            return False
        if path.suffix.lower() == ".toml":
            self._error("Cannot open build file", f"{path}\n\nTOML files can be built with the buildhdf command, "
                        "but not edited here.")
            return False
        self._set_document(text, path)
        add_recent(path)
        if "settings" in self.document.data and "target" not in self.document.data:
            self.statusBar().showMessage("This looks like a job file: run it with Tools → Installer scripts.")
        return True

    def _fill_recent(self):
        self.recent.clear()
        for name in recent_files():
            self.recent.addAction(name.replace("&", "&&"), lambda name=name: self.may_close() and self.load(Path(name)))
        self.recent.setEnabled(True)
        if self.recent.isEmpty():
            self.recent.addAction("No files yet").setEnabled(False)

    def save(self) -> bool:
        return self._write(self.document.path) if self.document.path else self.save_as()

    def save_as(self) -> bool:
        dialog = QFileDialog(self, "Save build file", self._folder(), FILTER)
        dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptSave)
        dialog.setDefaultSuffix("yaml")
        dialog.selectFile(self.document.path.name if self.document.path else "amiga.yaml")
        return self._write(Path(dialog.selectedFiles()[0])) if dialog.exec() else False

    def _write(self, path: Path) -> bool:
        try:
            path.write_text(self.document.text, encoding="utf-8")
        except OSError as error:
            self._error("Cannot save build file", error)
            return False
        moved = path != self.document.path
        self.document.path = path
        self.editor.document().setModified(False)
        if moved:  # relative paths and includes start at the new folder
            self._includes = None
            self.document.read()
        add_recent(path)
        self._update_title()
        return True

    # --- building ---------------------------------------------------------

    def _ready(self) -> bool:
        """The command reads the file, so what is on the screen must be in it."""
        if self.runner.running:
            return False
        self.document.read()
        if self.document.error:
            return False
        return self.save() if self.editor.document().isModified() or not self.document.path else True

    def check(self):
        if self._ready():
            offline = [] if self.updates.isChecked() else ["--offline"]
            self._run(["check", *offline], "Check", {0: "nothing in the way of this build", 1: "found problems"})

    def _run(self, args: list[str], title: str, done: dict):
        self.runner.run([*args, os.path.join(".", self.document.path.name)], self.document.base_dir, title, done)

    def build(self, from_step: int | None = None):
        if not self._ready() or not self._disk_confirmed():
            return
        args = ["build"]
        if self.no_cache.isChecked():
            args.append("--no-cache")
        if not self.updates.isChecked():
            args.append("--no-update-check")
        if self.full_log.isChecked():
            args.append("--log")
        if from_step:
            args.append(f"--from-step={from_step}")
        self.building = True
        self._run(args, "Build", {0: "finished", 1: "stopped at a problem", 2: "can't start"})

    def build_from(self):
        self.document.read()
        if not self.document.build:
            self.statusBar().showMessage("Solve the problem shown above first.", 10000)
            return
        steps = self.document.build.config.get("step") or []
        names = [f"{i}. {self.document.build.step_name(step, i)}" if isinstance(step, dict) else f"{i}."
                 for i, step in enumerate(steps, 1)]
        name, ok = QInputDialog.getItem(self, "Build again from step", "Run this step and the ones after it again:",
                                        names, 0, False)
        if ok and name:
            self.build(names.index(name) + 1)

    def _disk_confirmed(self) -> bool:
        """Writing a real disk is always asked, with the disk's name and size."""
        device = self.document.get("target", "disk")
        if not device:
            return True
        try:
            disk = check(str(device))
        except RealDiskError as error:
            self._error("Cannot write this disk", error)
            return False
        new = self.document.get("target", "create", default=True)
        box = QMessageBox(QMessageBox.Icon.Warning, "Write to a real disk",
                          f"Everything on this disk will be erased:\n\n{disk.description}" if new else
                          f"The files on this disk will be changed:\n\n{disk.description}", parent=self)
        go = box.addButton("Erase and build" if new else "Build", QMessageBox.ButtonRole.DestructiveRole)
        box.setDefaultButton(box.addButton(QMessageBox.StandardButton.Cancel))
        box.exec()
        return box.clickedButton() is go

    def _run_finished(self, code: int):
        self._update_actions()
        if self.building and code == 0:
            for window in self.windows:  # an image window may show the old image
                if isinstance(window, ImageWindow) and window.path == self.image_path() and window.isVisible():
                    window.reload()
        self.building = False

    # --- tools ------------------------------------------------------------

    def _show(self, window):
        self.windows = [w for w in self.windows if w.isVisible()] + [window]
        window.show()

    def browse_built(self):
        self._browse(self.image_path())

    def browse(self):
        from .imagewindow import FILTER as IMAGES

        name, _ = QFileDialog.getOpenFileName(self, "Browse an image", self._folder(), IMAGES)
        if name:
            self._browse(Path(name))

    def _browse(self, path: Path):
        window = ImageWindow()
        if window.load(path):
            self._show(window)

    def scripts(self):
        self._show(ScriptWindow(self._folder()))

    def step_cache(self):
        cache = stepcache.StepCache("")
        entries = cache.entries()
        text = f"{len(entries)} saved images, {_size(sum(entries.values()))}\nin {stepcache.cache_root()}"
        box = QMessageBox(QMessageBox.Icon.Information, "Step cache",
                          "buildhdf keeps the image after each step, so the next build runs only what changed.",
                          parent=self)
        box.setInformativeText(text)
        empty = box.addButton("Empty the cache", QMessageBox.ButtonRole.DestructiveRole)
        empty.setEnabled(bool(entries))
        box.setDefaultButton(box.addButton(QMessageBox.StandardButton.Close))
        box.exec()
        if box.clickedButton() is empty:
            try:
                stepcache.clean()
            except OSError as error:
                self._error("Cannot empty the step cache", error)
            else:
                self.statusBar().showMessage("The step cache is empty.", 10000)

    def closeEvent(self, event):
        if self.runner.running:
            title = "Build" if self.building else "Check"
            if QMessageBox.question(self, f"{title} is running", "Stop it and quit?") != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        if not self.may_close():
            event.ignore()
            return
        self.runner.stop_and_wait()
        for window in self.windows:
            window.close()
        settings().setValue("geometry", self.saveGeometry())
        event.accept()


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("buildhdf")
    app.setDesktopFileName("buildhdf-gui")  # Linux desktops find the icon through this
    app.setWindowIcon(QIcon(str(Path(__file__).with_name("icon.svg"))))
    window = MainWindow()
    arguments = app.arguments()[1:]
    if arguments:
        window.load(Path(arguments[0]))
    window.show()
    sys.exit(app.exec())
