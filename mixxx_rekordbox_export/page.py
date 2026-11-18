"""The mod's dashboard tab: pick a stick and what goes on it, check it, write it. Runs the usb
command in a separate process (`python -m mixxx_rekordbox_export ... usb STICK`), so the
dashboard stays responsive; reads Mixxx's database only."""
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
        "copied and writes nothing. Use a FAT32 or exFAT stick.")


def _tick_list(rows, label) -> QListWidget:
    w = QListWidget()
    w.setAccessibleName(label)
    for name, tids in rows:
        item = QListWidgetItem(f"{name} ({len(tids)})", w)
        item.setData(Qt.ItemDataRole.UserRole, name)
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(Qt.CheckState.Unchecked)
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
        except Exception as e:  # locked or missing database: say so, show empty lists
            self.error.setText(f"Can't read the database: {e}")
            playlists, crates = [], []
        self.playlists = _tick_list(playlists, "Playlists")
        self.crates = _tick_list(crates, "Crates")
        lists = QHBoxLayout()
        for title, w in (("Playlists:", self.playlists), ("Crates:", self.crates)):
            col = QVBoxLayout()
            col.addWidget(QLabel(title))
            col.addWidget(w)
            lists.addLayout(col)
        self.key_notation = QComboBox()
        self.key_notation.setAccessibleName("Key notation")
        for value, text in (("mixxx", "As in Mixxx"), ("camelot", "Camelot (8A)"), ("openkey", "Open Key (1m)"),
                            ("classic", "Classic (Am)")):
            self.key_notation.addItem(text, value)
        self._settings = QSettings("mixxx-harness", "rekordbox-export")  # ~/.config/mixxx-harness/rekordbox-export.conf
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
        layout.addLayout(buttons)
        layout.addWidget(self.progress)
        layout.addWidget(self.output, 1)

    def _browse(self):
        d = QFileDialog.getExistingDirectory(self, "The USB stick", self.stick.text() or str(Path.home()))
        if d:
            self.stick.setText(d)

    def args(self, dry_run: bool) -> list[str]:
        """The command line for the current choices (the filters go before the subcommand)."""
        a = ["-m", "mixxx_rekordbox_export", "--db", self._db_path, "--key-notation", self.key_notation.currentData()]
        for name in _ticked(self.playlists):
            a += ["--playlist", name]
        for name in _ticked(self.crates):
            a += ["--crate", name]
        return a + ["usb", self.stick.text().strip(), "--progress"] + (["--dry-run"] if dry_run else [])

    def run(self, dry_run: bool):
        stick = self.stick.text().strip()
        if not stick or not Path(stick).is_dir():
            self.output.setPlainText(f"No such folder: {stick!r}. Mount the stick and pick its folder.")
            return
        if not dry_run and QMessageBox.question(
                self, "Write stick", f"Write to {stick}?\n\nThis replaces any rekordbox library already on the "
                "stick (PIONEER/rekordbox) and copies audio into Contents/.") != QMessageBox.StandardButton.Yes:
            return
        self.output.clear()
        self._partial = ""
        self.progress.setVisible(not dry_run)
        self.progress.setRange(0, 0)  # busy until the first step: reading the library, checking space
        self._proc = QProcess(self)
        self._proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self._proc.readyReadStandardOutput.connect(
            lambda: self.show_output(bytes(self._proc.readAllStandardOutput()).decode(errors="replace")))
        self._proc.finished.connect(self._done)
        for b in (self.check_button, self.write_button):
            b.setEnabled(False)
        self._proc.start(sys.executable, ["-u", *self.args(dry_run)])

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
        for b in (self.check_button, self.write_button):
            b.setEnabled(True)
        if self.progress.maximum() == 0:  # never got a step: stop the busy animation
            self.progress.setRange(0, 1)
            self.progress.setValue(1 if code == 0 else 0)
        self.output.appendPlainText("Done." if code == 0 else f"Stopped with exit code {code}.")
