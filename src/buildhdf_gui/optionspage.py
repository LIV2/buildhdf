"""The page for the choices that the build's include files offer."""

from __future__ import annotations

import yaml
from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QGridLayout, QGroupBox, QLabel, QLineEdit, QMenu, QScrollArea, QToolButton, QVBoxLayout,
    QWidget,
)

from buildhdf import machine
from buildhdf.search import include_label

from .yamledit import flow


def parse(text: str, default):
    """What was typed, as the kind of value the option has."""
    if isinstance(default, str):
        return text
    try:
        value = yaml.safe_load(text)
    except yaml.YAMLError:
        return text
    return value if isinstance(value, (bool, int, list)) else text


class Option(QWidget):
    """The widget for one option: a tick, a list of choices, or a line of text."""

    picked = Signal(object)

    def __init__(self, declared: dict):
        super().__init__()
        self.default, choices = declared["default"], declared["choices"]
        self.value = self.default
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        if choices is not None and {machine._text(c).lower() for c in choices} == {"true", "false"}:
            self.widget = QCheckBox()
            self.widget.clicked.connect(lambda on: self.picked.emit(on))
        elif choices is not None and isinstance(self.default, list):
            self.widget = QToolButton(popupMode=QToolButton.ToolButtonPopupMode.InstantPopup)
            self.widget.setMaximumWidth(260)
            menu = QMenu(self.widget)
            for choice in choices:
                action = menu.addAction(str(choice))
                action.setCheckable(True)
                action.setData(choice)
                action.triggered.connect(self._list_picked)
            self.widget.setMenu(menu)
        elif choices is not None:
            self.widget = QComboBox()
            for choice in choices:
                self.widget.addItem(machine._text(choice), choice)
            self.widget.activated.connect(lambda i: self.picked.emit(self.widget.itemData(i)))
        else:
            self.widget = QLineEdit()
            self.widget.editingFinished.connect(self._typed)
        layout.addWidget(self.widget)

    def show_value(self, value):
        self.value = value
        text = value if isinstance(value, str) else flow(value) if isinstance(value, list) else machine._text(value)
        with QSignalBlocker(self.widget):
            if isinstance(self.widget, QCheckBox):
                self.widget.setChecked(machine._text(value).lower() == "true")
            elif isinstance(self.widget, QToolButton):
                chosen = value if isinstance(value, list) else [value]
                for action in self.widget.menu().actions():
                    action.setChecked(machine.option_allows(chosen, action.data()))
                self.widget.setText(", ".join(map(str, chosen)) or "none")
                self.widget.setToolTip(self.widget.text())
            elif isinstance(self.widget, QComboBox):
                index = next((i for i in range(self.widget.count())
                              if machine.option_allows([self.widget.itemData(i)], value)), -1)
                self.widget.setCurrentIndex(index)  # none of them: empty, and a problem is shown
            elif self.widget.text() != text:
                self.widget.setText(text)

    def _typed(self):
        value = parse(self.widget.text().strip(), self.default)
        if value != self.value:
            self.picked.emit(value)

    def _list_picked(self):
        self.picked.emit([a.data() for a in self.widget.menu().actions() if a.isChecked()])


class OptionsPage(QWidget):
    def __init__(self, document):
        super().__init__()
        self.document = document
        self.shown = None  # the declarations the rows are for
        self.rows: dict = {}
        self.filter = QLineEdit(placeholderText="Search")
        self.filter.setClearButtonEnabled(True)
        self.filter.textChanged.connect(self._filter)
        self.area = QScrollArea(widgetResizable=True)
        layout = QVBoxLayout(self)
        layout.addWidget(self.filter)
        layout.addWidget(self.area)
        document.changed.connect(self.refresh)

    def refresh(self):
        build = self.document.build
        if build is None:
            return  # the last ones stay until the build's includes can be read again
        declared = build.option_declarations()
        shown = [(name, d["default"], d["choices"], d["help"], d["files"]) for name, d in declared.items()]
        if shown != self.shown:  # else the rows stay, and with them the keyboard focus
            self.shown = shown
            self._make_rows(declared)
        values = build.config.get("options") or {}
        for name, (option, title, reset, _) in self.rows.items():
            own = name in build.build_options
            option.show_value(values.get(name, declared[name]["default"]))
            font = title.font()
            font.setBold(own)
            title.setFont(font)
            reset.setEnabled(own)

    def _make_rows(self, declared: dict):
        self.rows = {}
        content = QWidget()
        layout = QVBoxLayout(content)
        groups: dict = {}
        for name, d in declared.items():
            label = include_label(d["files"][0])
            if label not in groups:
                box = QGroupBox(label)
                groups[label] = QGridLayout(box)
                groups[label].setColumnMinimumWidth(0, 170)
                groups[label].setColumnMinimumWidth(1, 200)
                groups[label].setColumnStretch(3, 1)
                layout.addWidget(box)
            grid = groups[label]
            row = grid.rowCount()
            title, text, option = QLabel(name), QLabel(d["help"]), Option(d)
            text.setWordWrap(True)
            text.setTextFormat(Qt.TextFormat.PlainText)
            reset = QToolButton(text="↺")
            reset.setToolTip(f"Back to the default: {flow(d['default'])}")
            reset.clicked.connect(lambda _=False, n=name: self.document.set(("options", n), None))
            option.picked.connect(lambda value, n=name: self.set_option(n, value))
            for column, widget in enumerate((title, option, reset, text)):
                grid.addWidget(widget, row, column)
            self.rows[name] = (option, title, reset, text)
        if not declared:
            layout.addWidget(QLabel("The software in this build has no options."))
        layout.addStretch()
        self.area.setWidget(content)
        self._filter(self.filter.text())

    def set_option(self, name, value):
        """An empty text is a value here, unlike in the other forms."""
        from . import yamledit

        self.document.edit(lambda text: yamledit.set_value(text, ("options", name), value))

    def _filter(self, text):
        for name, widgets in self.rows.items():
            for widget in widgets:
                widget.setVisible(text.lower() in f"{name} {widgets[3].text()}".lower())
