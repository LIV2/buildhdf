"""Look into an Installer script, or run one job without a build."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFormLayout, QGroupBox, QHBoxLayout, QLineEdit, QPushButton, QVBoxLayout, QWidget,
)

from .runner import Runner
from .widgets import PathEdit

FILE, ARCHIVE, IMAGE = range(3)


class ScriptWindow(QWidget):
    def __init__(self, folder: str):
        super().__init__()
        self.folder = folder
        self.setWindowTitle("Installer scripts – buildhdf")
        self.resize(860, 720)
        self.runner = Runner()
        self.runner.started.connect(self._update)
        self.runner.finished.connect(lambda _: self._update())
        top = QHBoxLayout()
        top.addWidget(self._script_box(), 1)
        top.addWidget(self._job_box(), 1)
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.runner, 1)
        self._update()

    def _script_box(self):
        box = QGroupBox("What a script asks")
        self.form = form = QFormLayout(box)
        self.kind = QComboBox()
        self.kind.addItems(["A script file", "A package (URL or archive)", "A disk image"])
        self.kind.currentIndexChanged.connect(self._update)
        self.source = PathEdit("Choose a file", folder=lambda: self.folder)
        self.source.line.textChanged.connect(self._update)
        self.script = QLineEdit()
        self.script.textChanged.connect(self._update)
        self.part = QLineEdit(placeholderText="DH0 (only for a hard disk image)")
        self.language = QLineEdit("english")
        form.addRow("Look in:", self.kind)
        form.addRow("File:", self.source)
        form.addRow("Script inside it:", self.script)
        form.addRow("Partition:", self.part)
        form.addRow("Language:", self.language)
        self.ask_button = QPushButton("List questions")
        self.ask_button.clicked.connect(lambda: self.questions())
        self.yaml_button = QPushButton("As answers")
        self.yaml_button.setToolTip("The questions as an answer: list for a job or build file")
        self.yaml_button.clicked.connect(lambda: self.questions(True))
        self.parse_button = QPushButton("Check syntax")
        self.parse_button.clicked.connect(self.parse)
        row = QHBoxLayout()
        for button in (self.ask_button, self.yaml_button, self.parse_button):
            row.addWidget(button)
        form.addRow(row)
        return box

    def _job_box(self):
        box = QGroupBox("Run a job file")
        form = QFormLayout(box)
        self.job = PathEdit("Choose a job file", file_filter="Job files (*.yaml *.yml *.toml)",
                            folder=lambda: self.folder)
        self.job.line.textChanged.connect(self._update)
        self.pretend = QCheckBox("Dry run: change nothing")
        self.pretend.setChecked(True)
        self.strict = QCheckBox("Strict error checking")
        self.list_questions = QCheckBox("Show every question and its answer")
        self.list_questions.setChecked(True)
        self.log = QCheckBox("Show everything it does")
        self.level = QComboBox()
        self.level.addItems(["As the job says", "Novice", "Average", "Expert"])
        form.addRow("Job file:", self.job)
        form.addRow("User level:", self.level)
        for tick in (self.pretend, self.strict, self.list_questions, self.log):
            form.addRow("", tick)
        self.run_button = QPushButton("Run")
        self.run_button.clicked.connect(self.run_job)
        form.addRow("", self.run_button)
        return box

    def _update(self, *_):
        kind, idle = self.kind.currentIndex(), not self.runner.running
        self.form.setRowVisible(self.script, kind != FILE)
        self.form.setRowVisible(self.part, kind == IMAGE)
        self.script.setPlaceholderText("Install/Install" if kind == IMAGE else "Script or installer icon (empty: found)")
        ready = idle and bool(self.source.text()) and (kind != IMAGE or bool(self.script.text().strip()))
        self.ask_button.setEnabled(ready)
        self.yaml_button.setEnabled(ready)
        self.parse_button.setEnabled(ready and kind == FILE)
        self.run_button.setEnabled(idle and bool(self.job.text()))

    def question_args(self, as_yaml=False) -> list[str]:
        kind, source, script = self.kind.currentIndex(), self.source.text(), self.script.text().strip()
        args = ["questions", f"--language={self.language.text().strip() or 'english'}"]
        if as_yaml:
            args.append("--yaml")
        if kind == ARCHIVE:
            args.append(f"--url={source}")
            if script.lower().endswith(".info"):  # an installer icon, which names its script
                args.append(f"--icon={script}")
                script = ""
        elif kind == IMAGE:
            args.append(f"--image={source}")
            if self.part.text().strip():
                args.append(f"--part={self.part.text().strip().rstrip(':')}")
        else:
            script = source
        return args + (["--", script] if script else [])

    def questions(self, as_yaml=False):
        self.runner.run(self.question_args(as_yaml), self.folder, "Questions")

    def parse(self):
        self.runner.run(["parse", "--", self.source.text()], self.folder, "Syntax check")

    def job_args(self) -> list[str]:
        args = ["run", f"--config={self.job.text()}"]
        for tick, option in ((self.pretend, "--pretend"), (self.strict, "--strict"),
                             (self.list_questions, "--list-questions"), (self.log, "--log")):
            if tick.isChecked():
                args.append(option)
        if self.level.currentIndex():
            args.append(f"--user-level={self.level.currentIndex() - 1}")
        return args

    def run_job(self):
        self.runner.run(self.job_args(), str(Path(self.job.text()).parent), "Dry run" if self.pretend.isChecked() else "Job")

    def closeEvent(self, event):
        self.runner.stop_and_wait()
        event.accept()
