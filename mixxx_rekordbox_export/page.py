"""The mod's dashboard tab: pick what to export, then write a stick (check it first) or a
rekordbox.xml for rekordbox on another computer. Runs the command in a separate process
(`python -m mixxx_rekordbox_export ... usb STICK | xml OUT`), so the dashboard stays responsive;
reads Mixxx's database only."""
import getpass
import sys
from contextlib import closing
from pathlib import Path

from PySide6.QtCore import QProcess, QSettings, Qt
from PySide6.QtWidgets import (QComboBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QVBoxLayout, QWidget)

from mixxx_harness import db

from mixxx_rekordbox_export import export

_HOW = ("Writes a USB stick a CDJ/XDJ reads, no rekordbox needed. Tick playlists and crates to put "
        "only those on it; tick none for the whole library. Check first: it counts what would be "
        "copied and writes nothing. Use a FAT32 or exFAT stick. Or write a rekordbox.xml: give where your music "
        "folder is on the rekordbox computer (with several Mixxx music folders: the folder holding them).")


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
        how = QLabel(_HOW)
        how.setWordWrap(True)
        self.stick = QLineEdit(_default_stick())
        self.stick.setPlaceholderText("The stick's folder, e.g. /run/media/you/STICK")
        self.stick.setAccessibleName("USB stick folder")
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        stick_row = QHBoxLayout()
        stick_row.addWidget(QLabel("Stick:"))
        stick_row.addWidget(self.stick, 1)
        stick_row.addWidget(browse)
        self.error = QLabel()
        try:
            with closing(db.connect(self._db_path)) as con:
                playlists, crates = export._playlists(con), export._crates(con)
                all_crates = [(n, [None] * k) for n, k in con.execute(  # mods' crates too: theirs can be left out
                    "SELECT c.name, count(ct.track_id) FROM crates c LEFT JOIN crate_tracks ct ON ct.crate_id = c.id "
                    "WHERE c.show = 1 GROUP BY c.id ORDER BY c.name COLLATE NOCASE")]
                self._music_dirs = [r[0] for r in con.execute("SELECT directory FROM directories")]
        except Exception as e:  # locked or missing database: say so, show empty lists
            self.error.setText(f"Can't read the database: {e}")
            playlists, crates, all_crates, self._music_dirs = [], [], [], []
        self._settings = QSettings("mixxx-harness", "rekordbox-export")  # ~/.config/mixxx-harness/rekordbox-export.conf
        self.playlists = _tick_list(playlists, "Playlists", self._settings.value("playlists", [], type=list))
        self.crates = _tick_list(crates, "Crates", self._settings.value("crates", [], type=list))
        self.exclude = _tick_list(all_crates, "Leave out tracks in these crates",
                                  self._settings.value("exclude_crates", [], type=list))
        self.selection = QLabel()
        for key, w in (("playlists", self.playlists), ("crates", self.crates), ("exclude_crates", self.exclude)):
            w.itemChanged.connect(lambda _item, key=key, w=w: self._settings.setValue(key, _ticked(w)))
            w.itemChanged.connect(self._show_selection)
        self._show_selection()
        untick = QPushButton("Untick all (whole library)")
        untick.clicked.connect(self.untick_all)
        selection_row = QHBoxLayout()
        selection_row.addWidget(self.selection, 1)
        selection_row.addWidget(untick)
        lists = QHBoxLayout()
        for title, w in (("Playlists:", self.playlists), ("Crates:", self.crates),
                         ("Leave out tracks in:", self.exclude)):
            col = QVBoxLayout()
            col.addWidget(QLabel(title))
            col.addWidget(w)
            lists.addLayout(col)
        self.key_notation = QComboBox()
        self.key_notation.setAccessibleName("Key notation")
        for value, text in (("mixxx", "As in Mixxx"), ("camelot", "Camelot (8A)"), ("openkey", "Open Key (1m)"),
                            ("classic", "Classic (Am)")):
            self.key_notation.addItem(text, value)
        self.key_notation.setCurrentIndex(max(0, self.key_notation.findData(self._settings.value("key_notation", "mixxx"))))
        self.key_notation.currentIndexChanged.connect(
            lambda: self._settings.setValue("key_notation", self.key_notation.currentData()))
        self.check_button = QPushButton("Check (dry run)")
        self.check_button.clicked.connect(lambda: self.run(dry_run=True))
        self.write_button = QPushButton("Write stick")
        self.write_button.clicked.connect(lambda: self.run(dry_run=False))
        buttons = QHBoxLayout()
        buttons.addWidget(QLabel("Keys:"))
        buttons.addWidget(self.key_notation)
        buttons.addWidget(self.check_button)
        buttons.addWidget(self.write_button)
        buttons.addStretch()
        self.xml_out = QLineEdit(self._settings.value("xml_out", str(Path.home() / "rekordbox.xml")))
        self.xml_out.setAccessibleName("Where to write rekordbox.xml")
        self.xml_out.textChanged.connect(lambda v: self._settings.setValue("xml_out", v))
        browse_xml = QPushButton("Browse…")
        browse_xml.clicked.connect(self._browse_xml)
        self.music_there = QLineEdit(self._settings.value("music_there", ""))
        self.music_there.setPlaceholderText("e.g. D:/Music")
        self.music_there.setAccessibleName("Your music folder on the rekordbox computer")
        self.music_there.textChanged.connect(lambda v: self._settings.setValue("music_there", v))
        self.map_hint = QLabel()
        self.music_there.textChanged.connect(self._show_maps)
        self._show_maps()
        self.xml_button = QPushButton("Write rekordbox.xml")
        self.xml_button.clicked.connect(self.run_xml)
        xml_row = QHBoxLayout()
        xml_row.addWidget(QLabel("rekordbox.xml:"))
        xml_row.addWidget(self.xml_out, 1)
        xml_row.addWidget(browse_xml)
        xml_row.addWidget(QLabel("Music folder there:"))
        xml_row.addWidget(self.music_there)
        xml_row.addWidget(self.xml_button)
        self.progress = QProgressBar(visible=False, format="%v of %m steps (%p%)")
        self.progress.setAccessibleName("Export progress")
        self.output = QPlainTextEdit(readOnly=True)
        self.output.setAccessibleName("Export output")
        self.output.setPlaceholderText("A first write takes about 0.7 s a track (waveforms and art); "
                                       "re-runs only copy new audio.")
        layout = QVBoxLayout(self)
        layout.addWidget(how)
        layout.addLayout(stick_row)
        layout.addWidget(self.error)
        layout.addLayout(lists, 1)
        layout.addLayout(selection_row)
        layout.addLayout(buttons)
        layout.addLayout(xml_row)
        layout.addWidget(self.map_hint)
        layout.addWidget(self.progress)
        layout.addWidget(self.output, 1)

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
                              "Paths in the xml: as on this computer (set where the music sits on the rekordbox computer)")

    def _common_args(self) -> list[str]:
        """The filters and options, which go before the subcommand."""
        a = ["-m", "mixxx_rekordbox_export", "--db", self._db_path, "--key-notation", self.key_notation.currentData()]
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
        for b in (self.check_button, self.write_button, self.xml_button):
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
        for b in (self.check_button, self.write_button, self.xml_button):
            b.setEnabled(True)
        if self.progress.maximum() == 0:  # never got a step: stop the busy animation
            self.progress.setRange(0, 1)
            self.progress.setValue(1 if code == 0 else 0)
        self.output.appendPlainText("Done." if code == 0 else f"Stopped with exit code {code}.")
