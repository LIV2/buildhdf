"""Runs the buildhdf command and shows its output while it works.

It is a process of its own, so the window stays responsive and a build can be stopped.
"""

from __future__ import annotations

import codecs
import os
import re
import signal
import sys

from PySide6.QtCore import QProcess, QProcessEnvironment, QTimer, Signal
from PySide6.QtGui import QColor, QFontDatabase, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPlainTextEdit, QProgressBar, QPushButton, QVBoxLayout, QWidget

ERROR = re.compile(r"^(\s*error\b|\[error\]|buildhdf: |parse error|build stopped|problems:|Traceback|\S*Error: )", re.I)
WARNING = re.compile(r"^(\s*warning\b|\[(warning|skipped)\]|warnings:)", re.I)
STEP = re.compile(r"^\[(\d+)/(\d+)\] ")
STOP_WAIT = 5000  # ms to clean up after Stop, before it is killed


class Runner(QWidget):
    started = Signal()
    finished = Signal(int)  # the exit status; -1 when stopped or killed

    def __init__(self, parent=None):
        super().__init__(parent)
        self.output = QPlainTextEdit(readOnly=True)
        self.output.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.output.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        self.output.setMaximumBlockCount(50000)
        self.status = QLabel()
        self.progress = QProgressBar()
        self.progress.setMaximumWidth(220)
        self.progress.hide()
        self.stop_button = QPushButton("Stop")
        self.stop_button.clicked.connect(self.stop)
        self.stop_button.hide()
        bar = QHBoxLayout()
        bar.addWidget(self.status, 1)
        bar.addWidget(self.progress)
        bar.addWidget(self.stop_button)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.addLayout(bar)
        layout.addWidget(self.output)

        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONIOENCODING", "utf-8:replace")
        self.process.setProcessEnvironment(env)
        # a session of its own: Stop reaches the programs buildhdf runs as well. A window
        # started in the background of a script ignores Ctrl+C, but buildhdf must not
        parameters = QProcess.UnixProcessParameters()
        parameters.flags = QProcess.UnixProcessFlag.CreateNewSession | QProcess.UnixProcessFlag.ResetSignalHandlers
        self.process.setUnixProcessParameters(parameters)
        self.process.readyRead.connect(self._read)
        self.process.finished.connect(self._finished)
        self.process.errorOccurred.connect(self._failed)
        self.kill_timer = QTimer(self, singleShot=True, interval=STOP_WAIT)
        self.kill_timer.timeout.connect(lambda: self._signal(signal.SIGKILL))
        self.stopping = False
        self.done_text = {}

    @property
    def running(self) -> bool:
        return self.process.state() != QProcess.ProcessState.NotRunning

    def run(self, args: list[str], folder: str, title: str, done: dict | None = None):
        """Run ``buildhdf ARGS`` in ``folder``. ``done`` is what to show for an exit status."""
        if self.running:
            return
        self.output.clear()
        self.decoder = codecs.getincrementaldecoder("utf-8")("replace")
        self.rest = ""
        self.stopping = False
        self.title, self.done_text = title, done or {}
        self.status.setText(f"{title} …")
        self.progress.setRange(0, 0)
        self.progress.show()
        self.stop_button.setEnabled(True)
        self.stop_button.show()
        self.process.setWorkingDirectory(folder)
        self.process.start(sys.executable, ["-u", "-P", "-m", "buildhdf.cli", *args])
        self.started.emit()

    def stop(self):
        if self.running and not self.stopping:
            self.stopping = True
            self.stop_button.setEnabled(False)
            self.status.setText(f"{self.title}: stopping …")
            self._signal(signal.SIGINT)  # like Ctrl+C: temporary files are removed
            self.kill_timer.start()

    def stop_and_wait(self):
        self.stop()
        if self.running and not self.process.waitForFinished(STOP_WAIT):
            self._signal(signal.SIGKILL)
            self.process.waitForFinished(1000)

    def _signal(self, number):
        pid = self.process.processId()
        if pid:
            try:
                os.killpg(pid, number)
            except (ProcessLookupError, PermissionError):  # not its own group yet, or gone
                self.process.kill()

    def _read(self):
        text = self.rest + self.decoder.decode(bytes(self.process.readAll().data()))
        *lines, self.rest = text.split("\n")
        if not self.stopping:  # then only the interrupted program's traceback comes
            self._append(lines)

    def _append(self, lines: list[str]):
        bar = self.output.verticalScrollBar()
        at_end = bar.value() >= bar.maximum() - 2
        cursor = QTextCursor(self.output.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        for line in lines:
            line = line.rstrip("\r")
            style = QTextCharFormat()
            if ERROR.match(line):
                style.setForeground(QColor("#d64545"))
            elif WARNING.match(line):
                style.setForeground(QColor("#c07a00"))
            step = STEP.match(line)
            if step:
                self.progress.setRange(0, int(step[2]))
                self.progress.setValue(int(step[1]) - 1)
                self.status.setText(f"{self.title}: {line}")
            cursor.insertText(line + "\n", style)
        if at_end:
            bar.setValue(bar.maximum())

    def _end(self, text: str):
        self.kill_timer.stop()
        self.progress.hide()
        self.stop_button.hide()
        self.status.setText(f"{self.title}: {text}")

    def _finished(self, code, status):
        self._read()
        if self.rest and not self.stopping:
            self._append([self.rest])
        if self.stopping:
            self._end("stopped")
            self._append(["Stopped."])
            code = -1
        elif status != QProcess.ExitStatus.NormalExit:
            self._end("ended unexpectedly")
            code = -1
        else:
            self._end(self.done_text.get(code) or ("done" if code == 0 else "failed"))
        self.finished.emit(code)

    def _failed(self, error):
        if error == QProcess.ProcessError.FailedToStart:  # finished doesn't come
            self._end(f"can't start: {self.process.errorString()}")
            self.finished.emit(-1)
