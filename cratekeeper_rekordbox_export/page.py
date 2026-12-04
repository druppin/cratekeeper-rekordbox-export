"""The mod's dashboard tab: pick what to export, then write a rekordbox.xml for rekordbox on
another computer (or, in dev mode, a stick: check it first). Runs the command in a separate process
(`python -m cratekeeper_rekordbox_export ... usb STICK | xml OUT`), so the dashboard stays responsive;
reads Mixxx's database only."""
import getpass
import sys
from contextlib import closing
from pathlib import Path

from PySide6.QtCore import QProcess, QSettings, Qt
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (QComboBox, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QTabWidget,
                               QVBoxLayout, QWidget)

from cratekeeper import db

from cratekeeper_rekordbox_export import dev, export

def _hint(text: str) -> QLabel:
    """Grey, wrapping help text."""
    label = QLabel(text, wordWrap=True)
    label.setForegroundRole(QPalette.ColorRole.PlaceholderText)
    return label


def _row(*widgets) -> QWidget:
    """Widgets in a row; a None first pushes the rest to the right."""
    w = QWidget()
    row = QHBoxLayout(w)
    row.setContentsMargins(0, 0, 0, 0)
    for x in widgets:
        row.addStretch() if x is None else row.addWidget(x, 1 if isinstance(x, QLineEdit) else 0)
    return w


def _tick_list(rows, label, ticked) -> QListWidget:
    w = QListWidget()
    w.setAccessibleName(label)
    for name, tids in rows:
        item = QListWidgetItem(f"{name} ({len(tids)})", w)
        item.setData(Qt.ItemDataRole.UserRole, name)
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(Qt.CheckState.Checked if name in ticked else Qt.CheckState.Unchecked)
    return w


def _ticked(w: QListWidget) -> list[str]:
    return [w.item(i).data(Qt.ItemDataRole.UserRole) for i in range(w.count())
            if w.item(i).checkState() == Qt.CheckState.Checked]


def _default_stick() -> str:
    media = Path("/run/media") / getpass.getuser()
    sticks = sorted(p for p in media.iterdir() if p.is_dir()) if media.is_dir() else []
    return str(sticks[0]) if sticks else ""


class Page(QWidget):
    def __init__(self, db_path):
        super().__init__()
        self._db_path, self._proc, self._partial = str(db_path), None, ""
        self.stick = QLineEdit(_default_stick())
        self.stick.setPlaceholderText("The stick's folder, e.g. /run/media/you/STICK")
        self.stick.setAccessibleName("USB stick folder")
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        self.error = QLabel(visible=False, wordWrap=True)
        try:
            with closing(db.connect(self._db_path)) as con:
                playlists, crates = export._playlists(con), export._crates(con)
                all_crates = [(n, [None] * k) for n, k in con.execute(  # mods' crates too: theirs can be left out
                    "SELECT c.name, count(ct.track_id) FROM crates c LEFT JOIN crate_tracks ct ON ct.crate_id = c.id "
                    "WHERE c.show = 1 GROUP BY c.id ORDER BY c.name COLLATE NOCASE")]
                self._music_dirs = [r[0] for r in con.execute("SELECT directory FROM directories")]
        except Exception as e:  # locked or missing database: say so, show empty lists
            self.error.setText(f"Can't read the database: {e}")
            self.error.setVisible(True)
            playlists, crates, all_crates, self._music_dirs = [], [], [], []
        self._settings = QSettings("cratekeeper", "rekordbox-export")  # ~/.config/cratekeeper/rekordbox-export.conf
        self.playlists = _tick_list(playlists, "Playlists", self._settings.value("playlists", [], type=list))
        self.crates = _tick_list(crates, "Crates", self._settings.value("crates", [], type=list))
        self.exclude = _tick_list(all_crates, "Leave out tracks in these crates",
                                  self._settings.value("exclude_crates", [], type=list))
        self.selection = QLabel()
        for key, w in (("playlists", self.playlists), ("crates", self.crates), ("exclude_crates", self.exclude)):
            w.itemChanged.connect(lambda _item, key=key, w=w: self._settings.setValue(key, _ticked(w)))
            w.itemChanged.connect(self._show_selection)
        self._show_selection()
        untick = QPushButton("Untick all")
        untick.setToolTip("Export the whole library")
        untick.clicked.connect(self.untick_all)
        self.key_notation = QComboBox()
        self.key_notation.setAccessibleName("Key notation")
        for value, text in (("mixxx", "As in Mixxx"), ("camelot", "Camelot (8A)"), ("openkey", "Open Key (1m)"),
                            ("classic", "Classic (Am)")):
            self.key_notation.addItem(text, value)
        self.key_notation.setCurrentIndex(max(0, self.key_notation.findData(self._settings.value("key_notation", "mixxx"))))
        self.key_notation.currentIndexChanged.connect(
            lambda: self._settings.setValue("key_notation", self.key_notation.currentData()))

        # 1. What to export: three lists side by side, a summary and the key notation under them
        lists = QHBoxLayout()
        for title, w in (("Playlists", self.playlists), ("Crates", self.crates),
                         ("Leave out tracks in", self.exclude)):
            col = QVBoxLayout()
            col.addWidget(QLabel(f"<b>{title}</b>"))
            col.addWidget(w)
            lists.addLayout(col)
        summary = QHBoxLayout()
        summary.addWidget(self.selection, 1)
        summary.addWidget(untick)
        summary.addSpacing(16)
        summary.addWidget(QLabel("Keys:"))
        summary.addWidget(self.key_notation)
        what = QGroupBox("What to export — tick none for the whole library")
        what_layout = QVBoxLayout(what)
        what_layout.addLayout(lists, 1)
        what_layout.addLayout(summary)

        # 2. Where to: a tab per destination
        self.check_button = QPushButton("Check (dry run)")
        self.check_button.setToolTip("Counts what would be copied; writes nothing")
        self.check_button.clicked.connect(lambda: self.run(dry_run=True))
        self.write_button = QPushButton("Write stick")
        self.write_button.clicked.connect(lambda: self.run(dry_run=False))
        usb = QWidget()
        usb_form = QFormLayout(usb)
        usb_form.addRow(_hint("For a CDJ/XDJ, no rekordbox needed. Use a FAT32 or exFAT stick."))
        usb_form.addRow("Stick:", _row(self.stick, browse))
        usb_form.addRow(_row(None, self.check_button, self.write_button))

        self.xml_out = QLineEdit(self._settings.value("xml_out", str(Path.home() / "rekordbox.xml")))
        self.xml_out.setAccessibleName("Where to write rekordbox.xml")
        self.xml_out.textChanged.connect(lambda v: self._settings.setValue("xml_out", v))
        browse_xml = QPushButton("Browse…")
        browse_xml.clicked.connect(self._browse_xml)
        self.music_there = QLineEdit(self._settings.value("music_there", ""))
        self.music_there.setPlaceholderText("e.g. D:/Music (with several Mixxx music folders: the one holding them)")
        self.music_there.setAccessibleName("Your music folder on the rekordbox computer")
        self.music_there.textChanged.connect(lambda v: self._settings.setValue("music_there", v))
        self.map_hint = _hint("")
        self.music_there.textChanged.connect(self._show_maps)
        self._show_maps()
        self.xml_button = QPushButton("Write rekordbox.xml")
        self.xml_button.clicked.connect(self.run_xml)
        xml = QWidget()
        xml_form = QFormLayout(xml)
        xml_form.addRow(_hint("For rekordbox on another computer: import this file there."))
        xml_form.addRow("Save to:", _row(self.xml_out, browse_xml))
        xml_form.addRow("Music folder there:", self.music_there)
        xml_form.addRow(self.map_hint)
        xml_form.addRow(_row(None, self.xml_button))

        self.where = QTabWidget()
        if dev():  # the stick doesn't work yet: only with MIXXX_REKORDBOX_DEV=1
            self.where.addTab(usb, "USB stick (dev)")
        self.where.addTab(xml, "rekordbox.xml")
        # the usb tab's buttons only exist in dev mode: outside it Qt deletes them with the unused tab
        self._buttons = [self.xml_button] + ([self.check_button, self.write_button] if dev() else [])
        self.where.setCurrentIndex(int(self._settings.value("tab", 0)))
        self.where.currentChanged.connect(lambda i: self._settings.setValue("tab", i))

        # 3. What happened
        self.progress = QProgressBar(visible=False, format="%v of %m steps (%p%)")
        self.progress.setAccessibleName("Export progress")
        self.output = QPlainTextEdit(readOnly=True)
        self.output.setAccessibleName("Export output")
        self.output.setPlaceholderText("A first write takes about 0.7 s a track (waveforms and art); "
                                       "re-runs only copy new audio.")
        log = QGroupBox("Output")
        log_layout = QVBoxLayout(log)
        log_layout.addWidget(self.progress)
        log_layout.addWidget(self.output)

        layout = QVBoxLayout(self)
        layout.addWidget(self.error)
        layout.addWidget(what, 3)
        layout.addWidget(self.where)
        layout.addWidget(log, 2)

    def _show_selection(self):
        p, c, x = len(_ticked(self.playlists)), len(_ticked(self.crates)), len(_ticked(self.exclude))
        self.selection.setText(("Exporting: the whole library" if not p + c else
                                f"Exporting only: {p} playlist{'s' * (p != 1)}, {c} crate{'s' * (c != 1)}") +
                               (f", leaving out the tracks in {x} crate{'s' * (x != 1)}" if x else ""))

    def untick_all(self):
        for w in (self.playlists, self.crates):
            for i in range(w.count()):
                w.item(i).setCheckState(Qt.CheckState.Unchecked)

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, "The USB stick", self.stick.text() or str(Path.home()))
        if d:
            self.stick.setText(d)

    def _browse_xml(self):
        f, _ = QFileDialog.getSaveFileName(self, "Write rekordbox.xml", self.xml_out.text(), "rekordbox xml (*.xml)")
        if f:
            self.xml_out.setText(f)

    def maps(self) -> list[str]:
        """--map FROM=TO: Mixxx's music folder is the one given; with several, each is a same-named
        folder inside it."""
        there = self.music_there.text().strip().replace("\\", "/").rstrip("/")
        if not there:
            return []
        if len(self._music_dirs) == 1:
            return [f"{self._music_dirs[0]}={there}"]
        return [f"{d}={there}/{Path(d).name}" for d in self._music_dirs]

    def _show_maps(self):
        m = self.maps()
        self.map_hint.setText("Paths in the xml: " + "; ".join(x.replace("=", " → ") for x in m) if m else
                              "Paths in the xml: as on this computer")

    def _common_args(self) -> list[str]:
        """The filters and options, which go before the subcommand."""
        a = ["-m", "cratekeeper_rekordbox_export", "--db", self._db_path, "--key-notation", self.key_notation.currentData()]
        for name in _ticked(self.playlists):
            a += ["--playlist", name]
        for name in _ticked(self.crates):
            a += ["--crate", name]
        for name in _ticked(self.exclude):
            a += ["--exclude-crate", name]
        return a

    def args(self, dry_run: bool) -> list[str]:
        """The usb command line for the current choices."""
        return self._common_args() + ["usb", self.stick.text().strip(), "--progress"] + (["--dry-run"] if dry_run else [])

    def xml_args(self) -> list[str]:
        a = self._common_args() + ["xml", str(Path(self.xml_out.text().strip()).expanduser())]
        for m in self.maps():
            a += ["--map", m]
        return a

    def run_xml(self):
        out = self.xml_out.text().strip()
        if not Path(out).expanduser().is_absolute():  # a relative path lands wherever the dashboard was started
            self.output.setPlainText(f"Give rekordbox.xml's full path, starting with / or ~ (not {out!r}).")
            return
        self._start(self.xml_args(), progress=False)

    def run(self, dry_run: bool):
        stick = self.stick.text().strip()
        if not stick or not Path(stick).is_dir():
            self.output.setPlainText(f"No such folder: {stick!r}. Mount the stick and pick its folder.")
            return
        if not dry_run and QMessageBox.question(
                self, "Write stick", f"Write to {stick}?\n\nThis replaces any rekordbox library already on the "
                "stick (PIONEER/rekordbox) and copies audio into Contents/.") != QMessageBox.StandardButton.Yes:
            return
        self._start(self.args(dry_run), progress=not dry_run)

    def _start(self, args: list[str], progress: bool):
        self.output.clear()
        self._partial = ""
        self.progress.setVisible(progress)
        self.progress.setRange(0, 0)  # busy until the first step: reading the library, checking space
        self._proc = QProcess(self)
        self._proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self._proc.readyReadStandardOutput.connect(
            lambda: self.show_output(bytes(self._proc.readAllStandardOutput()).decode(errors="replace")))
        self._proc.finished.connect(self._done)
        for b in self._buttons:
            b.setEnabled(False)
        self._proc.start(sys.executable, ["-u", *args])

    def show_output(self, text: str):
        """Output arrives in chunks: 'progress N/TOTAL' lines move the bar, the rest go to the log."""
        *lines, self._partial = (self._partial + text).split("\n")
        for line in lines:
            if line.startswith("progress "):
                done, total = map(int, line.split()[1].split("/"))
                self.progress.setRange(0, total)
                self.progress.setValue(done)
            elif line.strip():
                self.output.appendPlainText(line.rstrip())

    def _done(self, code, _status):
        self.show_output("\n")  # flush a last line with no newline
        for b in self._buttons:
            b.setEnabled(True)
        if self.progress.maximum() == 0:  # never got a step: stop the busy animation
            self.progress.setRange(0, 1)
            self.progress.setValue(1 if code == 0 else 0)
        self.output.appendPlainText("Done." if code == 0 else f"Stopped with exit code {code}.")
