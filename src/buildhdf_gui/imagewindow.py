"""Look inside a hard disk image, floppy image or CD image."""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QFontDatabase, QKeySequence
from PySide6.QtWidgets import (
    QFileDialog, QMainWindow, QMessageBox, QPlainTextEdit, QSplitter, QToolBar, QTreeWidget, QTreeWidgetItem,
)

from buildhdf.image import HUNK, Image, _is_text, date_str, protect_str, size_str, version_string

from .runner import Runner

FILTER = "Amiga images (*.hdf *.adf *.iso);;All files (*)"
PREVIEW = 256 * 1024  # bytes of a text file to show
DUMP = 4096  # bytes of any other file
PATH = Qt.ItemDataRole.UserRole  # "DH0:C/Copy"
LOADED = Qt.ItemDataRole.UserRole + 1


def hex_dump(data: bytes) -> str:
    rows = []
    for at in range(0, len(data), 16):
        row = data[at:at + 16]
        text = "".join(chr(b) if 32 <= b < 127 else "." for b in row)
        rows.append(f"{at:06x}  {row.hex(' '):<47}  {text}")
    return "\n".join(rows)


def preview(data: bytes) -> str:
    if _is_text(data):
        more = f"\n\n… {len(data) - PREVIEW} more bytes" if len(data) > PREVIEW else ""
        return data[:PREVIEW].decode("latin-1") + more
    version = version_string(data) if data[:4] == HUNK else ""
    more = f"\n… {len(data) - DUMP} more bytes" if len(data) > DUMP else ""
    return (f"Version: {version}\n\n" if version else "") + hex_dump(data[:DUMP]) + more


class ImageWindow(QMainWindow):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.image: Image | None = None
        self.path: Path | None = None
        self.resize(1000, 680)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Name", "Size", "Protection", "Date", "Comment"])
        self.tree.setSortingEnabled(False)
        for column, width in enumerate((280, 90, 90, 150)):
            self.tree.setColumnWidth(column, width)
        self.tree.itemExpanded.connect(self._fill)
        self.tree.currentItemChanged.connect(lambda item, _: self._selected(item))
        self.text = QPlainTextEdit(readOnly=True)
        self.text.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.text.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.runner = Runner()
        self.runner.started.connect(self._update_actions)
        self.runner.finished.connect(lambda _: self._update_actions())
        self.runner.hide()
        top = QSplitter()
        top.addWidget(self.tree)
        top.addWidget(self.text)
        top.setSizes([620, 380])
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(top)
        split.addWidget(self.runner)
        split.setSizes([460, 220])
        self.setCentralWidget(split)

        bar = QToolBar("Image", movable=False)
        self.addToolBar(bar)
        bar.addAction("Open…", self.ask_open).setShortcut(QKeySequence.StandardKey.Open)
        self.refresh_action = bar.addAction("Reload", self.reload)
        self.refresh_action.setShortcut(QKeySequence.StandardKey.Refresh)
        bar.addSeparator()
        self.extract_action = bar.addAction("Copy out…", self.extract)
        self.extract_action.setToolTip("Copy the selected file or drawer to this computer")
        self.versions_action = bar.addAction("Versions", self.versions)
        self.versions_action.setToolTip("List the versions of the commands and libraries on the image")
        self.compare_action = bar.addAction("Compare…", self.compare)
        self.compare_action.setToolTip("Show what is different in another image")
        self.dates_action = bar.addAction("Compare dates")
        self.dates_action.setCheckable(True)
        self.dates_action.setToolTip("Compare… also reports files whose dates differ")
        self._update_actions()
        self._title()

    def _title(self):
        self.setWindowTitle(f"{self.path.name if self.path else 'No image'} – buildhdf")

    def _update_actions(self):
        ready = self.image is not None and not self.runner.running
        self.refresh_action.setEnabled(self.path is not None)
        self.versions_action.setEnabled(ready)
        self.compare_action.setEnabled(ready)
        item = self.tree.currentItem()
        self.extract_action.setEnabled(ready and item is not None and bool(item.data(0, PATH)))

    # --- opening ----------------------------------------------------------

    def ask_open(self):
        folder = str(self.path.parent if self.path else Path.home())
        name, _ = QFileDialog.getOpenFileName(self, "Open image", folder, FILTER)
        if name:
            self.load(Path(name))

    def load(self, path: Path) -> bool:
        try:
            image = Image(str(path))
        except Exception as error:  # noqa: BLE001 - amitools raises all kinds for a damaged image
            QMessageBox.critical(self, "Cannot open image", f"{path}\n\n{error}")
            return False
        self._close_image()
        self.image, self.path = image, path
        self.tree.clear()
        self.text.clear()
        for volume in image.volumes:
            name = f"{volume.name}: {volume.label}" if volume.label else f"{volume.name}:"
            item = QTreeWidgetItem([name, size_str(volume.size) if volume.size else ""])
            if volume.error:
                item.setText(4, f"Can't be read: {volume.error}")
            else:
                item.setText(4, f"{volume.dostype}, {size_str(volume.used)} used")
                item.setData(0, PATH, f"{volume.name}:")
                item.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
            self.tree.addTopLevelItem(item)
        if self.tree.topLevelItemCount():
            first = self.tree.topLevelItem(0)
            self.tree.setCurrentItem(first)
            first.setExpanded(True)
        self._title()
        self._update_actions()
        return True

    def reload(self):
        if self.path:
            self.load(self.path)

    def _close_image(self):
        if self.image:
            self.image.close()
            self.image = None

    def _fill(self, item):
        """Read a drawer when it is opened the first time."""
        if item.data(0, LOADED) or not item.data(0, PATH):
            return
        item.setData(0, LOADED, True)
        path = item.data(0, PATH)
        try:
            volume, parts = self.image.resolve(path)
            entries = self.image.backend(volume).listdir(parts)
        except Exception as error:  # noqa: BLE001
            item.setText(4, f"Can't be read: {error}")
            return
        for entry in sorted(entries, key=lambda e: (not e.is_dir, e.name.lower())):
            child = QTreeWidgetItem([entry.name, "" if entry.is_dir else str(entry.size), protect_str(entry.protect),
                                     date_str(entry.date), entry.comment or ""])
            child.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            child.setData(0, PATH, path + ("" if path.endswith(":") else "/") + entry.name)
            if entry.is_dir:
                child.setChildIndicatorPolicy(QTreeWidgetItem.ChildIndicatorPolicy.ShowIndicator)
            item.addChild(child)

    def _selected(self, item):
        self._update_actions()
        self.text.clear()
        path = item.data(0, PATH) if item else None
        if not path or path.endswith(":"):
            return
        try:
            volume, parts, entry = self.image.stat(path)
            if not entry.is_dir:
                self.text.setPlainText(preview(self.image.backend(volume).read(parts)))
        except Exception as error:  # noqa: BLE001
            self.text.setPlainText(f"Can't be read: {error}")

    # --- commands ---------------------------------------------------------

    def _run(self, args, title, done=None):
        self.runner.show()
        self.runner.run(args, str(self.path.parent), title, done)

    def extract(self):
        path = self.tree.currentItem().data(0, PATH)
        folder = QFileDialog.getExistingDirectory(self, f"Copy {path} to", str(self.path.parent))
        if folder:
            self.extract_to(path, folder)

    def extract_to(self, path: str, folder: str):
        volume, parts = self.image.resolve(path)
        target = os.path.join(folder, parts[-1] if parts else volume.label or volume.name)
        if os.path.exists(target) and QMessageBox.question(
                self, "Already there", f"{target} exists. Replace the files in it that have the same names?"
                if os.path.isdir(target) else f"{target} exists. Replace it?") != QMessageBox.StandardButton.Yes:
            return
        self._run(["get", "-R", str(self.path), path, folder], f"Copying {path}", {0: f"copied to {target}"})

    def versions(self):
        self._run(["manifest", str(self.path)], "Versions")

    def compare(self):
        name, _ = QFileDialog.getOpenFileName(self, f"Compare {self.path.name} with", str(self.path.parent), FILTER)
        if name:
            self.compare_with(name)

    def compare_with(self, name: str):
        dates = ["--dates"] if self.dates_action.isChecked() else []
        self._run(["diff", "--text", *dates, str(self.path), name], f"{self.path.name} → {os.path.basename(name)}",
                  {0: "no differences", 1: "different (- only in the first, + only in the second, ~ changed)"})

    def closeEvent(self, event):
        self.runner.stop_and_wait()
        self._close_image()
        event.accept()
