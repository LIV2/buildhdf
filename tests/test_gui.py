"""The window: its forms change the build file, and it runs the real command."""

import os
import plistlib
import shutil
import subprocess
import sys
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")

from PySide6.QtCore import QSettings, Qt
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from buildhdf.image import Image
from buildhdf_gui import app as gui
from buildhdf_gui import setuppage, softwarepage, yamledit
from buildhdf_gui.imagewindow import ImageWindow
from buildhdf_gui.runner import Runner
from buildhdf_gui.scriptwindow import ARCHIVE, IMAGE, ScriptWindow

BUILD = """\
# My disk
target:
  image: a.hdf   # here
  size: 20Mi
  partition:
    - {name: DH0, label: System, size: 10Mi, bootable: true}
    - {name: DH1, label: Work, size: rest}
step:
  # my files
  - host: files
    to: "Work:Files"
"""


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture(autouse=True)
def own_folders(tmp_path, monkeypatch):
    """Tests neither see nor change the user's settings and caches."""
    def settings():
        return QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)

    monkeypatch.setattr("buildhdf_gui.settings.settings", settings)
    monkeypatch.setattr("buildhdf_gui.app.settings", settings)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))

    def unexpected(*args, **kwargs):
        raise AssertionError(f"unexpected message: {args[1:]}")

    for name in ("critical", "question", "warning"):
        monkeypatch.setattr(QMessageBox, name, unexpected)


@pytest.fixture
def window(app, tmp_path):
    (tmp_path / "files").mkdir()
    (tmp_path / "files" / "Readme").write_text("hello\n")
    path = tmp_path / "a.yaml"
    path.write_text(BUILD)
    window = gui.MainWindow()
    window.load(path)
    window.show()
    yield window
    window.editor.document().setModified(False)
    window.close()


def wait(runner, seconds=60):
    end = time.monotonic() + seconds
    while runner.running:
        assert time.monotonic() < end, runner.output.toPlainText()
        QApplication.processEvents()
        time.sleep(0.01)
    QApplication.processEvents()
    return runner.output.toPlainText()


def pick(combo, value):
    index = combo.findData(value)
    combo.setCurrentIndex(index)
    combo.activated.emit(index)


def data(window):
    return yamledit.load(window.document.text)


# --- the forms --------------------------------------------------------------


def test_new_window_has_a_valid_build(app):
    window = gui.MainWindow()
    assert window.document.build and not window.document.problems
    assert window.setup.model.currentText() == "Amiga 1200"
    assert "glowicons" in window.options.rows
    assert not window.isWindowModified()


def test_opening_changes_nothing(window):
    assert window.document.text == BUILD
    assert not window.isWindowModified()


def test_target(window):
    window.setup.size.setEditText("2Gi")
    window.setup.size.lineEdit().editingFinished.emit()
    window.setup.overwrite.click()
    assert data(window)["target"]["size"] == "2Gi" and data(window)["target"]["overwrite"] is True
    window.setup.overwrite.click()
    assert data(window)["target"]["overwrite"] is False
    assert "image: a.hdf   # here" in window.document.text


def test_disk_and_image_exclude_each_other(window):
    window.setup.kind.setCurrentIndex(1)
    window.setup.disk.setEditText("/dev/none")
    window.setup._disk_edited()
    target = data(window)["target"]
    assert target["disk"] == "/dev/none" and "image" not in target and "size" not in target
    window.setup.kind.setCurrentIndex(0)
    window.setup.image.line.setText("b.hdf")
    window.setup.image.line.editingFinished.emit()
    assert data(window)["target"]["image"] == "b.hdf" and "disk" not in data(window)["target"]


def test_machine(window):
    setup = window.setup
    pick(setup.model, "A4000")
    pick(setup.cpu, 68040)
    setup.kickstart.setEditText("47.111")
    setup.kickstart.lineEdit().editingFinished.emit()
    assert data(window)["step"][0] == {"include": "machines/a4000"}
    assert data(window)["system"] == {"cpu": 68040, "kickstart": "47.111"}
    assert window.document.build.machine()["model"] == "A4000"
    pick(setup.model, "A1200")
    assert [s for s in data(window)["step"] if "include" in s] == [{"include": "machines/a1200"}]
    pick(setup.model, None)
    pick(setup.cpu, None)
    setup.kickstart.setEditText("")
    setup.kickstart.lineEdit().editingFinished.emit()
    assert window.document.data == yamledit.load(BUILD)


def test_partitions(window):
    setup = window.setup
    setup.table.item(0, 1).setText("Workbench")
    setup.table.item(1, 3).setCheckState(Qt.CheckState.Checked)
    setup.add_partition()
    parts = data(window)["target"]["partition"]
    assert parts[0]["label"] == "Workbench" and parts[2]["bootable"] is True
    assert [p["name"] for p in parts] == ["DH0", "DH2", "DH1"] and parts[2]["size"] == "rest"
    assert setup.driver.isHidden()
    pick(setup.table.cellWidget(2, 4), "PDS3")
    assert data(window)["target"]["partition"][2]["dostype"] == "PDS3" and not setup.driver.isHidden()
    setup.driver.line.setText("pfs3aio")
    setup.driver.line.editingFinished.emit()
    assert data(window)["target"]["filesystem"] == [{"dostype": "PDS3", "file": "pfs3aio"}]
    setup.table.setCurrentCell(1, 0)
    setup.remove_partition()
    assert [p["name"] for p in data(window)["target"]["partition"]] == ["DH0", "DH1"]


def test_partition_icon(window, tmp_path, monkeypatch):
    def icon(row=1):
        return data(window)["target"]["partition"][row].get("icon")

    combo = window.setup.table.cellWidget(1, setuppage.ICON_COLUMN)
    assert combo.currentText() == "Automatic"
    pick(combo, "none")
    assert icon() == "none" and window.document.build
    chosen = [str(tmp_path / "icons" / "Games.info"), ""]
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (chosen.pop(0), ""))
    pick(combo, setuppage.ICON_FILE)
    assert icon() == "icons/Games.info" and combo.currentText() == "icons/Games.info"
    pick(combo, setuppage.ICON_FILE)  # cancelled
    assert icon() == "icons/Games.info" and combo.currentText() == "icons/Games.info"
    pick(combo, "auto")
    assert window.document.text == BUILD


def test_partitions_of_a_file_without_any(window, tmp_path):
    window._set_document("target: {image: a.hdf}\n", tmp_path / "a.yaml")
    assert window.setup.table.item(0, 0).text() == "DH0"
    window.setup.table.item(0, 1).setText("Boot")
    assert data(window)["target"]["partition"] == [{"name": "DH0", "label": "Boot", "size": "rest", "bootable": True}]


def test_steps(window):
    software = window.software
    software.add_steps([{"include": "lha"}, {"url": "http://example.org/a.lha", "to": "Work:"}])
    assert software.current() == 2
    software.move(-1)
    assert [list(s)[0] for s in data(window)["step"]] == ["host", "url", "include"] and software.current() == 1
    software.update_package(1, {"name": "A", "host": "x", "to": ""})
    assert data(window)["step"][1] == {"name": "A", "host": "x"}
    software.remove()
    assert data(window)["step"] == [{"host": "files", "to": "Work:Files"}, {"include": "lha"}]
    assert "  # my files\n  - host" in window.document.text


def test_editing_another_kind_of_step_shows_its_yaml(window):
    window.software.add_steps([{"include": "lha"}])
    window.software.edit_step()
    assert window.tabs.currentWidget() is window.editor
    assert window.editor.textCursor().block().text() == "  - include: lha"


def test_dialogs(window):
    dialog = softwarepage.IncludeDialog(window, window.includes(), {"lha"})
    items = {i.text(0): i for i in dialog._items()}
    assert items["lha"].isDisabled() and not dialog.add_button.isEnabled()
    items["os323"].setCheckState(0, Qt.CheckState.Checked)
    assert dialog.chosen() == ["os323"] and dialog.add_button.isEnabled()
    package = softwarepage.PackageDialog(window, window.document)
    for source, key in (("http://x.org/get?f=1", "url"), ("../a.LHA", "url"), ("my files", "host")):
        package.source.setText(source)
        assert package.values()[key] == source


def test_options(window):
    window.software.add_steps([{"include": "os323"}, {"include": "datatypes"}, {"include": "wbdock2"}])
    rows = window.options.rows
    rows["glowicons"][0].widget.click()
    pick(rows["wbdock2-style"][0].widget, "lcars")
    drawer = rows["wbdock2-drawer"][0].widget
    drawer.setText("SYS:Tools/")
    drawer.editingFinished.emit()
    actions = {a.text(): a for a in rows["datatypes-pictures"][0].widget.menu().actions()}
    actions["svg"].trigger()
    assert data(window)["options"] == {"glowicons": False, "wbdock2-style": "lcars", "wbdock2-drawer": "SYS:Tools/",
                                       "datatypes-pictures": ["gif", "jpeg", "png", "webp"]}
    assert window.options.rows is rows  # not made again: the focus stays
    assert not window.document.problems
    rows["glowicons"][2].click()
    assert "glowicons" not in data(window)["options"] and rows["glowicons"][0].widget.isChecked()


def test_undo_takes_back_one_change(window):
    window.software.add_steps([{"include": "lha"}, {"include": "xsysinfo"}])
    window.editor.undo()
    window.document.read()
    assert window.document.text == BUILD and window.software.list.topLevelItemCount() == 1
    assert not window.isWindowModified()


def test_typed_yaml_reaches_the_forms(window):
    window.editor.setPlainText(BUILD.replace("a.hdf", "c.hdf"))
    window.document.read()
    assert window.setup.image.text() == "c.hdf"
    window.editor.setPlainText("target: [")
    window.document.read()
    assert "can't be read: line" in window.problem.text() and not window.setup.isEnabled()
    assert not window.build_action.isEnabled()
    window.editor.setPlainText(BUILD.replace("  - host: files", "  - include: nothere\n  - host: files"))
    window.document.read()
    assert "nothere" in window.problem.text() and window.setup.isEnabled()


@pytest.mark.parametrize("text", ["target: x", "step: x", "step: [1, null]", "system: 5", "target: {partition: 3}",
                                  "options: [a]", "target: {partition: [x]}", "- a", "step: {a: b}", "media: [a, b]",
                                  "target: {filesystem: [x]}", "step: [{url: 5}]", "system: {cpu: [1]}", "", "a: &x [*x]"])
def test_half_written_files_never_break_the_window(window, text, monkeypatch):
    window._set_document(text, window.document.path)
    pick(window.setup.cpu, 68030)
    window.setup.add_partition()
    window.software.add_steps([{"include": "lha"}])
    window.software.move(-1)
    window.software.remove()


# --- running ----------------------------------------------------------------


def test_check_build_and_browse(window, tmp_path):
    window.check_action.trigger()
    out = wait(window.runner)
    assert "check: 0 problems" in out and not (tmp_path / "a.hdf").exists()
    window.setup.table.item(0, 1).setText("Boot")  # not saved: Build saves it
    window.build_action.trigger()
    assert not window.build_action.isEnabled() and window.stop_action.isEnabled()
    out = wait(window.runner)
    assert "build: 1/1 steps completed" in out, out
    assert "label: Boot" in (tmp_path / "a.yaml").read_text()
    assert window.browse_action.isEnabled()
    with Image(str(tmp_path / "a.hdf")) as image:
        assert image.volumes[0].label == "Boot"
    window.browse_action.trigger()
    assert isinstance(window.windows[-1], ImageWindow)
    window.build_action.trigger()  # overwrite is off
    out = wait(window.runner)
    assert "exists (set target: overwrite: true" in out and "can't start" in window.runner.status.text()


def test_image_window(window, tmp_path, monkeypatch):
    window.build()
    wait(window.runner)
    images = ImageWindow()
    assert images.load(tmp_path / "a.hdf")
    work = images.tree.topLevelItem(1)
    work.setExpanded(True)
    files = work.child(0)
    files.setExpanded(True)
    images.tree.setCurrentItem(files.child(0))
    assert files.child(0).text(0) == "Readme" and images.text.toPlainText() == "hello\n"
    out = tmp_path / "out"
    out.mkdir()
    images.extract_to("DH1:Files", str(out))
    wait(images.runner)
    assert (out / "Files" / "Readme").read_text() == "hello\n"
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.No)
    images.extract_to("DH1:Files", str(out))
    assert not images.runner.running
    images.compare_with(str(tmp_path / "a.hdf"))
    wait(images.runner)
    assert "no differences" in images.runner.status.text()
    images.dates_action.trigger()
    images.compare_with(str(tmp_path / "a.hdf"))
    assert "--dates" in images.runner.process.arguments()
    wait(images.runner)
    images.versions()
    wait(images.runner)
    monkeypatch.setattr(QMessageBox, "critical", lambda *a, **k: None)
    (tmp_path / "bad.hdf").write_bytes(b"x" * 1000)
    images.load(tmp_path / "bad.hdf")
    images.load(tmp_path / "none.hdf")
    images.close()


def test_scripts(app, tmp_path):
    script = tmp_path / "Install"
    script.write_text('(set a (askbool (prompt "Really?") (help "h") (default 1)))\n(message "done")\n')
    job = tmp_path / "job.yaml"
    job.write_text("settings: {script: 'H:Install'}\nvolume:\n  - {host: ., name: H}\n")
    scripts = ScriptWindow(str(tmp_path))
    assert not scripts.ask_button.isEnabled()
    scripts.source.line.setText(str(script))
    scripts.parse_button.click()
    assert "2 top-level statements" in wait(scripts.runner)
    scripts.ask_button.click()
    assert "Really?" in wait(scripts.runner)
    scripts.job.line.setText(str(job))
    scripts.run_button.click()
    assert "result: ok" in wait(scripts.runner)
    scripts.kind.setCurrentIndex(ARCHIVE)
    assert scripts.question_args(True) == ["questions", "--language=english", "--yaml", f"--url={script}"]
    scripts.script.setText("Pkg/Install.info")
    assert scripts.question_args()[2:] == [f"--url={script}", "--icon=Pkg/Install.info"]
    scripts.script.clear()
    scripts.kind.setCurrentIndex(IMAGE)
    assert not scripts.ask_button.isEnabled()
    scripts.script.setText("Install/Install")
    scripts.part.setText("DH0:")
    assert scripts.question_args()[2:] == [f"--image={script}", "--part=DH0", "--", "Install/Install"]


def test_stop(app, tmp_path):
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)  # opening it waits for a writer that never comes
    runner = Runner()
    codes = []
    runner.finished.connect(codes.append)
    runner.run(["parse", str(fifo)], str(tmp_path), "Test")
    assert runner.process.waitForStarted()
    end = time.monotonic() + 1
    while time.monotonic() < end:
        QApplication.processEvents()
        time.sleep(0.01)
    assert runner.running
    runner.stop()
    out = wait(runner, 10)
    assert time.monotonic() - end < 4  # it stopped by itself, before it was killed
    assert codes == [-1] and out.strip() == "Stopped." and "stopped" in runner.status.text()


# --- real disks and files ----------------------------------------------------


def fake_diskutil(monkeypatch, disks):
    """disks: name -> what differs from a USB stick in its `diskutil info`."""
    stick = {"WholeDisk": True, "TotalSize": 32_000_000_000, "MediaName": "Stick", "BusProtocol": "USB",
             "VirtualOrPhysical": "Physical", "Internal": False, "Removable": True, "RemovableMedia": True,
             "Ejectable": True}

    def run(cmd, **kwargs):
        if cmd == ["diskutil", "list", "-plist", "physical"]:
            out = {"WholeDisks": list(disks)}
        elif disks[cmd[-1]] is None:
            raise subprocess.CalledProcessError(1, cmd)
        else:
            out = {**stick, **disks[cmd[-1]]}
        return subprocess.CompletedProcess(cmd, 0, plistlib.dumps(out))

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(setuppage.subprocess, "run", run)


def test_mac_disks_are_external_or_removable(monkeypatch):
    fixed = {"Removable": False, "RemovableMedia": False}
    fake_diskutil(monkeypatch, {
        "disk0": {**fixed, "Internal": True, "Ejectable": False, "VirtualOrPhysical": "Unknown"},
        "disk4": {},
        "disk5": {**fixed, "MediaName": "USB SSD ", "TotalSize": 500_000_000_000},
        "disk6": {"Internal": True, "BusProtocol": "Secure Digital", "VirtualOrPhysical": "Unknown",
                  "MediaName": ""},
        "disk7": None,  # unplugged
        "disk8": {"TotalSize": 0},
    })
    assert setuppage.removable_disks() == [("/dev/disk4", "/dev/disk4: Stick, 32.0 GB"),
                                           ("/dev/disk5", "/dev/disk5: USB SSD, 500.0 GB"),
                                           ("/dev/disk6", "/dev/disk6: card, 32.0 GB")]


@pytest.mark.parametrize("other", [
    {"BusProtocol": "Disk Image", "VirtualOrPhysical": "Virtual", "MediaName": "Disk Image"},
    {"BusProtocol": "Disk Image", "VirtualOrPhysical": "Unknown"},
    {"BusProtocol": "Virtual Interface"},
    {"VirtualOrPhysical": "Virtual"},  # an APFS container on a USB disk
    {"RAIDMaster": True},
    {"SystemImage": True},
    {"OSInternalMedia": True},
    {"WholeDisk": False},
])
def test_mac_disks_leave_out_images_and_virtual_disks(monkeypatch, other):
    fake_diskutil(monkeypatch, {"disk4": other})
    assert setuppage.removable_disks() == []


@pytest.mark.parametrize("out", [b"", plistlib.dumps({})[:60], plistlib.dumps({}), plistlib.dumps([])])
def test_mac_disks_when_diskutil_fails(monkeypatch, out):
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(setuppage.subprocess, "run", lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, out))
    assert setuppage.removable_disks() == []


@pytest.mark.skipif(sys.platform != "darwin" or not shutil.which("hdiutil"), reason="macOS disk images")
def test_mac_disks_leave_out_an_attached_image():
    r = subprocess.run(["hdiutil", "attach", "-nomount", "ram://8192"], capture_output=True, text=True)
    if r.returncode != 0:
        pytest.skip(f"hdiutil attach: {r.stderr.strip()}")
    dev = r.stdout.split()[0]
    try:
        assert dev not in [path for path, _ in setuppage.removable_disks()]
    finally:
        subprocess.run(["hdiutil", "detach", dev], capture_output=True)


def test_a_found_disk_can_be_picked(window, monkeypatch):
    with monkeypatch.context() as m:
        fake_diskutil(m, {"disk4": {}})
        window.setup.kind.setCurrentIndex(1)
    pick(window.setup.disk, "/dev/disk4")
    assert data(window)["target"]["disk"] == "/dev/disk4"


def test_a_disk_that_cant_be_written_never_starts(window, monkeypatch):
    errors = []
    monkeypatch.setattr(QMessageBox, "critical", lambda *a, **k: errors.append(a[2]))
    window.setup._set_target("disk", "/dev/null", ("image", "size"))
    window.build()
    assert errors and not window.runner.running


@pytest.mark.parametrize("agree", [False, True])
def test_a_disk_is_written_only_after_a_yes(window, monkeypatch, agree):
    class Disk:
        description = "sdz: Test Card, 4.0 GB"

    asked, runs = [], []
    monkeypatch.setattr(gui, "check", lambda path: Disk)
    monkeypatch.setattr(window.runner, "run", lambda *a: runs.append(a[0]))

    def answer(box):
        asked.append(box.text())
        box.clickedButton = lambda: next(
            b for b in box.buttons() if (box.buttonRole(b) == box.ButtonRole.DestructiveRole) == agree)

    monkeypatch.setattr(QMessageBox, "exec", answer)
    window.setup._set_target("disk", "/dev/sdz", ("image", "size"))
    window.build()
    assert "will be erased" in asked[0] and "sdz: Test Card" in asked[0]
    assert bool(runs) == agree


def test_save_and_unsaved_changes(window, tmp_path, monkeypatch):
    window.software.add_steps([{"include": "lha"}])
    assert window.isWindowModified()
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Cancel)
    assert not window.may_close()
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Save)
    assert window.may_close() and "include: lha" in (tmp_path / "a.yaml").read_text()
    from buildhdf_gui.settings import recent_files

    assert recent_files() == [str(tmp_path / "a.yaml")]
    window.new()
    assert window.document.path is None and not window.isWindowModified()
    monkeypatch.setattr(QFileDialog, "exec", lambda self: 0)
    window.build()  # a build needs a file: not saved, so not run
    assert not window.runner.running
