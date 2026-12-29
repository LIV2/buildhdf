"""Small widgets the pages share."""

from __future__ import annotations

from PySide6.QtCore import QSignalBlocker, Signal
from PySide6.QtWidgets import QComboBox, QFileDialog, QHBoxLayout, QLineEdit, QPushButton, QWidget


class ChoiceCombo(QComboBox):
    """Choices whose first one, "automatic", is no value in the file."""

    picked = Signal(object)  # the value, or None for automatic

    def __init__(self, choices, editable=False):
        super().__init__()
        self.setEditable(editable)
        self.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.addItem("Automatic", None)
        for text, value in choices:
            self.addItem(text, value)
        self.known = self.count()
        self.activated.connect(lambda index: self.picked.emit(self.itemData(index)))
        if editable:
            self.lineEdit().editingFinished.connect(self._typed)

    def _typed(self):
        text = self.currentText().strip()
        index = self.findText(text)
        value = self.itemData(index) if index >= 0 else (text or None)
        if value != self.shown:
            self.picked.emit(value)

    def show_value(self, value, automatic=""):
        """Select ``value``, adding it if it isn't a known choice."""
        self.shown = value
        with QSignalBlocker(self):
            self.setItemText(0, f"Automatic ({automatic})" if automatic else "Automatic")
            while self.count() > self.known:
                self.removeItem(self.count() - 1)
            index = self.findData(value) if value is not None else 0
            if index < 0:
                self.addItem(str(value), value)
                index = self.count() - 1
            self.setCurrentIndex(index)
            if self.isEditable():
                self.setEditText(self.itemText(index))


class PathEdit(QWidget):
    """A line for a path, with a button to pick it. ``mode``: open, save or folder."""

    edited = Signal(str)

    def __init__(self, title, mode="open", file_filter="", convert=None, folder=None):
        super().__init__()
        self.title, self.mode, self.filter = title, mode, file_filter
        self.convert = convert or (lambda path: path)
        self.folder = folder or (lambda: "")
        self.line = QLineEdit()
        self.line.editingFinished.connect(self._typed)
        self.button = QPushButton("Browse…")
        self.button.clicked.connect(self.browse)
        self.shown = ""
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.line, 1)
        layout.addWidget(self.button)

    def text(self) -> str:
        return self.line.text().strip()

    def show_value(self, text):
        self.shown = str(text or "")
        if self.line.text() != self.shown:
            self.line.setText(self.shown)

    def _typed(self):
        if self.text() != self.shown:
            self.shown = self.text()
            self.edited.emit(self.shown)

    def browse(self):
        if self.mode == "folder":
            path = QFileDialog.getExistingDirectory(self, self.title, self.folder())
        elif self.mode == "save":  # the build itself refuses to replace a file unless told to
            path, _ = QFileDialog.getSaveFileName(self, self.title, self.folder(), self.filter,
                                                  options=QFileDialog.Option.DontConfirmOverwrite)
        else:
            path, _ = QFileDialog.getOpenFileName(self, self.title, self.folder(), self.filter)
        if path:
            self.line.setText(self.convert(path))
            self._typed()
