"""The page for the disk to make and the machine it is for."""

from __future__ import annotations

import json
import plistlib
import subprocess
import sys
from xml.parsers.expat import ExpatError

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QHeaderView, QLabel,
    QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from buildhdf.build import Build
from buildhdf.machine import CPUS, cpu_name

from . import yamledit
from .widgets import ChoiceCombo, PathEdit

IMAGE, DISK = 0, 1
FPUS = [("None", "NOFPU"), ("68881", "68881"), ("68882", "68882"), ("68040", "FPU40"), ("68060", "68060")]
KICKSTARTS = [("40.68 (3.1)", "40.68"), ("47.96 (3.2)", "47.96"), ("47.111 (3.2.2)", "47.111")]
FILE_SYSTEMS = [("FFS", "DOS3"), ("PFS3", "PDS3")]
ICONS = [("Automatic", "auto"), ("Hard disk", "harddisk"), ("Work", "work"), ("System", "sys"), ("None", "none")]
ICON_FILE = "\0file"  # the entry that asks for a file: never a path
COLUMNS = ("Device", "Label", "Size", "Bootable", "File system", "Icon")
FILE_SYSTEM_COLUMN, ICON_COLUMN = 4, 5
KEYS = ("name", "label", "size", "bootable", "dostype")


DISKUTIL_ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError, ExpatError,
                   subprocess.SubprocessError)


def _diskutil(*args) -> dict:
    return plistlib.loads(subprocess.run(["diskutil", *args], capture_output=True, timeout=5, check=True).stdout)


def _mac_disks() -> list[tuple[str, str]]:
    """External disks and cards in a built-in slot. Disk images say they are external
    and removable too, so they, APFS containers and other virtual disks are left out."""
    try:
        names = list(_diskutil("list", "-plist", "physical")["WholeDisks"])
    except DISKUTIL_ERRORS:
        return []
    found = []
    for name in names:
        try:
            info = _diskutil("info", "-plist", name)
            size = int(info.get("TotalSize") or info.get("Size") or 0)
        except DISKUTIL_ERRORS:  # unplugged meanwhile
            continue
        virtual = (info.get("VirtualOrPhysical") == "Virtual"
                   or info.get("BusProtocol") in ("Disk Image", "Virtual Interface")
                   or any(info.get(key) for key in ("RAIDMaster", "SystemImage", "OSInternalMedia")))
        # Many USB disks and card readers call their media fixed: being external is enough.
        removable = info.get("Internal") is False or info.get("RemovableMedia") or info.get("Removable")
        if info.get("WholeDisk") and size and removable and not virtual:
            path = f"/dev/{name}"
            model = str(info.get("MediaName") or "").strip() or "card"
            found.append((path, f"{path}: {model}, {size / 1e9:.1f} GB"))
    return found


def removable_disks() -> list[tuple[str, str]]:
    """(device, description) of the cards and USB disks in this computer. Fixed disks
    are left out on purpose; their path can still be typed."""
    if sys.platform == "darwin":
        return _mac_disks()
    if not sys.platform.startswith("linux"):
        return []
    try:
        out = subprocess.run(["lsblk", "-J", "-b", "-d", "-o", "PATH,SIZE,MODEL,RM,HOTPLUG,TRAN,TYPE"],
                             capture_output=True, timeout=5, check=True).stdout
        disks = json.loads(out)["blockdevices"]
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        return []
    return [(d["path"], f"{d['path']}: {(d.get('model') or 'card').strip()}, {int(d['size']) / 1e9:.1f} GB")
            for d in disks if d.get("type") == "disk" and int(d.get("size") or 0)
            and (d.get("rm") or d.get("hotplug") or d.get("tran") in ("usb", "mmc"))]


class SetupPage(QWidget):
    def __init__(self, document, includes):
        super().__init__()
        self.document, self.includes = document, includes
        top = QHBoxLayout()
        top.addWidget(self._target_box(), 1)
        top.addWidget(self._machine_box(), 1)
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self._partition_box(), 1)
        document.changed.connect(self.refresh)

    # --- construction -----------------------------------------------------

    def _path(self, *args, **kwargs):
        return PathEdit(*args, convert=self.document.host_path, folder=lambda: self.document.base_dir, **kwargs)

    def _target_box(self):
        box = QGroupBox("Disk to make")
        self.form = form = QFormLayout(box)
        self.kind = QComboBox()
        self.kind.addItems(["Hard disk image", "Real disk (CF card, SD card, USB)"])
        self.kind.currentIndexChanged.connect(self._show_kind)
        self.image = self._path("Image to make", mode="save", file_filter="Hard disk images (*.hdf);;All files (*)")
        self.image.edited.connect(lambda path: self._set_target("image", path, ("disk",)))
        self.size = QComboBox(editable=True)
        self.size.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.size.addItems(["500Mi", "1Gi", "2Gi", "4Gi"])
        self.size.setToolTip("For example 500Mi or 2Gi")
        self.size.activated.connect(lambda _: self._size_edited())
        self.size.lineEdit().editingFinished.connect(self._size_edited)
        self.disk = QComboBox(editable=True)
        self.disk.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.disk.activated.connect(lambda _: self._disk_edited())
        self.disk.lineEdit().editingFinished.connect(self._disk_edited)
        self.disk.lineEdit().setPlaceholderText("Choose a disk, or type /dev/…")
        self.find = QPushButton("Refresh")
        self.find.clicked.connect(self._find_disks)
        self.disk_row = QWidget()
        row = QHBoxLayout(self.disk_row)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.disk, 1)
        row.addWidget(self.find)
        self.overwrite = QCheckBox()
        self.overwrite.clicked.connect(lambda on: self.document.set(("target", "overwrite"), on))
        self.media = self._path("Folder with your AmigaOS files", mode="folder")
        self.media.edited.connect(lambda path: self.document.set(("media",), path))
        self.media.setToolTip("Where your AmigaOS CD image, floppy images and updates are")
        form.addRow("Make a:", self.kind)
        form.addRow("File:", self.image)
        form.addRow("Size:", self.size)
        form.addRow("Disk:", self.disk_row)
        form.addRow("", self.overwrite)
        form.addRow("AmigaOS files:", self.media)
        return box

    def _machine_box(self):
        box = QGroupBox("Amiga")
        form = QFormLayout(box)
        models = [(summary.removeprefix("An "), name.split("/")[1].upper())
                  for name, _, summary in self.includes() if name.startswith("machines/a")]
        self.model = ChoiceCombo(models)
        self.model.picked.connect(self._pick_model)
        self.cpu = ChoiceCombo([(cpu, int(cpu)) for cpu in CPUS])
        self.cpu.picked.connect(lambda value: self.document.set(("system", "cpu"), value))
        self.fpu = ChoiceCombo(FPUS)
        self.fpu.picked.connect(lambda value: self.document.set(("system", "fpu"), value))
        self.kickstart = ChoiceCombo(KICKSTARTS, editable=True)
        self.kickstart.picked.connect(lambda value: self.document.set(("system", "kickstart"), value))
        self.rom = self._path("Kickstart ROM", file_filter="Kickstart ROMs (*.rom *.bin);;All files (*)")
        self.rom.edited.connect(lambda path: self.document.set(("system", "rom"), path))
        self.rom.line.setPlaceholderText("Optional: read the versions from a ROM image")
        self.vblank = ChoiceCombo([("PAL (50 Hz)", 50), ("NTSC (60 Hz)", 60)])
        self.vblank.picked.connect(lambda value: self.document.set(("system", "vblank"), value))
        for label, widget in (("Model:", self.model), ("Processor:", self.cpu), ("FPU:", self.fpu),
                              ("Kickstart:", self.kickstart), ("ROM file:", self.rom), ("Video:", self.vblank)):
            form.addRow(label, widget)
        return box

    def _partition_box(self):
        box = QGroupBox("Partitions")
        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.table.itemChanged.connect(self._cell_edited)
        add, remove = QPushButton("Add"), QPushButton("Remove")
        add.clicked.connect(self.add_partition)
        remove.clicked.connect(self.remove_partition)
        self.remove_button = remove
        self.driver_label = QLabel("PFS3 driver:")
        self.driver = self._path("PFS3 driver (pfs3aio)")
        self.driver.edited.connect(self._driver_edited)
        self.driver.line.setPlaceholderText("Kickstart needs pfs3aio on the disk to start from PFS3")
        buttons = QHBoxLayout()
        buttons.addWidget(add)
        buttons.addWidget(remove)
        buttons.addWidget(QLabel("Sizes: 300Mi, 2Gi, 50%, or rest for the last one"))
        buttons.addStretch()
        buttons.addWidget(self.driver_label)
        buttons.addWidget(self.driver, 2)
        layout = QVBoxLayout(box)
        layout.addWidget(self.table)
        layout.addLayout(buttons)
        return box

    # --- showing the file -------------------------------------------------

    def refresh(self):
        get = self.document.get
        kind = DISK if get("target", "disk") else IMAGE if get("target", "image") else self.kind.currentIndex()
        self.kind.setCurrentIndex(kind)
        self._show_kind()
        self.image.show_value(get("target", "image"))
        self.size.setEditText(str(get("target", "size", default="500Mi")))
        self.disk.setEditText(str(get("target", "disk", default="")))
        self.overwrite.setChecked(get("target", "overwrite") is True)
        media = get("media")
        self.media.show_value(", ".join(map(str, media)) if isinstance(media, list) else media)
        self.media.setEnabled(not isinstance(media, list))  # several folders: on the YAML page
        self._show_machine()
        self._show_partitions()

    def _show_kind(self):
        disk = self.kind.currentIndex() == DISK
        for widget, shown in ((self.image, not disk), (self.size, not disk), (self.disk_row, disk)):
            self.form.setRowVisible(widget, shown)
        self.overwrite.setText("Erase the disk" if disk else "Replace the image if it exists")
        if disk and not self.disk.count():
            self._find_disks()

    def _show_machine(self):
        actual, defaults = {}, {}
        if self.document.build:
            try:
                actual = self.document.build.machine()
                defaults = self.document.build.system()
            except (OSError, ValueError):  # a ROM that can't be read: the check says so
                pass
        system = self.document.get("system", default={})
        system = system if isinstance(system, dict) else {}
        include = self._machine_include()
        model = system.get("model") or (include[1] if include else None)
        self.model.show_value(model, actual.get("model", ""))
        cpu = system.get("cpu")
        name = cpu_name(cpu) if cpu is not None else None
        plain = name and str(cpu).strip() in (name, name[2:])  # not an EC or LC one
        self.cpu.show_value(int(name) if plain else cpu, actual.get("cpu", ""))
        fpu = system.get("fpu")
        automatic = str(defaults.get("fpu", "NOFPU"))
        self.fpu.show_value(str(fpu) if fpu is not None else None, "none" if automatic == "NOFPU" else automatic)
        self.kickstart.show_value(system.get("kickstart"), actual.get("kickstart", ""))
        self.rom.show_value(system.get("rom"))
        self.vblank.show_value(system.get("vblank"), "PAL")

    def _partitions(self) -> list:
        """The file's partitions, or buildhdf's default. One that isn't a mapping (half
        typed) is shown as an empty one."""
        return [p if isinstance(p, dict) else {} for p in self.document.items("target", "partition")] or \
            [dict(p) for p in Build.partitions(_NoPartitions)]

    def _show_partitions(self):
        parts = self._partitions()
        row = self.table.currentRow()
        pfs = False
        with QSignalBlocker(self.table):
            self.table.setRowCount(len(parts))
            for i, part in enumerate(parts):
                dostype = str(part.get("dostype", "DOS3"))
                pfs = pfs or Build._is_pfs(dostype)
                for column, text in enumerate((part.get("name", ""), part.get("label", part.get("name", "")),
                                               part.get("size", "rest"))):
                    self.table.setItem(i, column, QTableWidgetItem(str(text)))
                boot = QTableWidgetItem()
                boot.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsUserCheckable)
                boot.setCheckState(Qt.CheckState.Checked if part.get("bootable") else Qt.CheckState.Unchecked)
                self.table.setItem(i, 3, boot)
                self._show_choices(i, FILE_SYSTEM_COLUMN, "dostype", FILE_SYSTEMS, dostype)
                self._show_choices(i, ICON_COLUMN, "icon", ICONS, str(part.get("icon", "auto")))
            if parts:
                self.table.setCurrentCell(min(max(row, 0), len(parts) - 1), max(self.table.currentColumn(), 0))
        self.remove_button.setEnabled(len(parts) > 1)
        drivers = self.document.items("target", "filesystem")
        driver = drivers[0] if drivers and isinstance(drivers[0], dict) else {}
        self.driver_label.setVisible(pfs or bool(drivers))
        self.driver.setVisible(pfs or bool(drivers))
        from_image = "image" in driver
        self.driver.setEnabled(len(drivers) < 2 and not from_image)
        self.driver.show_value(f"{driver.get('path')} in {driver['image']}" if from_image else driver.get("file"))

    def _show_choices(self, row, column, key, choices, value):
        combo = self.table.cellWidget(row, column)
        if combo is None:  # kept from then on: it may be the one that was just used
            combo = QComboBox()
            combo.activated.connect(lambda _: self._choice_picked(row, key, combo.currentData()))
            if key == "icon":
                combo.setToolTip("The icon Workbench shows for this volume. Automatic keeps the one the OS's "
                                 "installer wrote, or uses a hard disk icon from the OS")
            self.table.setCellWidget(row, column, combo)
        combo.clear()
        for text, data in choices:
            combo.addItem(text, data)
        if combo.findData(value) < 0:
            combo.addItem(value, value)
        combo.setCurrentIndex(combo.findData(value))
        if key == "icon":
            combo.addItem("File…", ICON_FILE)

    # --- changing the file ------------------------------------------------

    def _set_target(self, key, value, others):
        """Set image: or disk:, which exclude each other."""
        if not value:
            return self.refresh()

        def change(text):
            text = yamledit.set_value(text, ("target", key), value)
            for other in others:
                text = yamledit.delete(text, ("target", other))
            return text

        self.document.edit(change)

    def _size_edited(self):
        text = self.size.currentText().strip()
        if text != str(self.document.get("target", "size", default="500Mi")):
            self.document.set(("target", "size"), text)

    def _find_disks(self):
        text = self.disk.currentText()
        self.disk.clear()
        for path, description in removable_disks():
            self.disk.addItem(description, path)
        self.disk.setEditText(text)

    def _disk_edited(self):
        text = self.disk.currentText().strip()
        index = self.disk.findText(text)
        path = self.disk.itemData(index) if index >= 0 else text
        if path and path != self.document.get("target", "disk"):
            self._set_target("disk", path, ("image", "size"))

    def _machine_include(self) -> tuple[int, str] | None:
        """(step index, model) of the build's own include of a machine file."""
        for i, step in enumerate(self.document.items("step")):
            name = step.get("include") if isinstance(step, dict) else None
            if isinstance(name, str) and name.startswith("machines/a"):
                return i, name.split("/")[1].removesuffix(".yaml").upper()
        return None

    def _pick_model(self, model):
        """The model comes from an include, which knows its chipset and CD drive too."""
        include = self._machine_include()
        written = self.document.get("system", "model") is not None

        def change(text):
            if written:
                text = yamledit.delete(text, ("system", "model"))
            if include and model:
                return yamledit.set_value(text, ("step", include[0], "include"), f"machines/{model.lower()}")
            if include:
                return yamledit.delete(text, ("step", include[0]))
            if model:
                return yamledit.insert_item(text, ("step",), 0, {"include": f"machines/{model.lower()}"})
            return text

        self.document.edit(change)

    def _own_partitions(self, text):
        """The text with the default partition written out, if the file has none."""
        if self.document.items("target", "partition"):
            return text
        return yamledit.set_value(text, ("target", "partition"), self._partitions())

    def _set_partition(self, row, key, value):
        path = ("target", "partition", row, key)

        def change(text):
            text = self._own_partitions(text)
            if value in (None, "", False) or (key, value) in (("dostype", "DOS3"), ("icon", "auto")):
                return yamledit.delete(text, path)
            return yamledit.set_value(text, path, value)

        self.document.edit(change)

    def _choice_picked(self, row, key, value):
        if value == ICON_FILE:
            path, _ = QFileDialog.getOpenFileName(self, "Choose an icon", self.document.base_dir,
                                                  "Amiga icons (*.info);;All files (*)")
            if not path:
                return self.refresh()
            value = self.document.host_path(path)
        self._set_partition(row, key, value)

    def _cell_edited(self, item):
        key = KEYS[item.column()]
        if key == "bootable":
            value = item.checkState() == Qt.CheckState.Checked
        else:
            value = item.text().strip().rstrip(":" if key == "name" else "")
        if key == "name" and not value:
            return self.refresh()
        self._set_partition(item.row(), key, value)

    def add_partition(self):
        parts = self._partitions()
        names = {str(p.get("name", "")).upper() for p in parts}
        name = next(f"DH{i}" for i in range(100) if f"DH{i}" not in names)
        takes_rest = str(parts[-1].get("size", "rest")) == "rest"

        def change(text):  # the last one stays last if it takes the rest
            text = self._own_partitions(text)
            new = {"name": name, "label": f"Disk{len(parts)}", "size": "100Mi" if takes_rest else "rest"}
            return yamledit.insert_item(text, ("target", "partition"), len(parts) - takes_rest, new)

        self.document.edit(change)

    def remove_partition(self):
        row = self.table.currentRow()
        if row >= 0 and self.table.rowCount() > 1:
            self.document.edit(lambda text: yamledit.delete(text, ("target", "partition", row)))

    def _driver_edited(self, path):
        if not path:
            return self.document.set(("target", "filesystem"), None)
        dostype = next((p["dostype"] for p in self._partitions() if Build._is_pfs(p.get("dostype", "DOS3"))), "PDS3")
        self.document.set(("target", "filesystem"), [{"dostype": dostype, "file": path}])


class _NoPartitions:
    target: dict = {}
