"""Straight to a Pioneer USB stick (PIONEER/rekordbox/export.pdb + ANLZ files + audio), via
openboxxx's `openboxxx_from_mixxx` (https://github.com/sparkly-quasar/openboxxx, GPLv2).

openboxxx reads mixxxdb.sqlite itself; we hand it a harness backup (a consistent copy, so Mixxx
may even be running) and turn crate/playlist names into its --ids.
"""
import shutil
import subprocess
import tempfile
from contextlib import closing
from pathlib import Path

from mixxx_harness import db

from mixxx_rekordbox_export.export import selected_tracks

BINARY = "openboxxx_from_mixxx"


def find_binary(given: str | None) -> str:
    path = given or shutil.which(BINARY)
    if not path or not Path(path).is_file():
        raise FileNotFoundError(f"{BINARY} not found: build openboxxx (see README) and put it on PATH, or pass --openboxxx")
    return path


def export(db_path, out: str | None, crates=(), playlists=(), binary: str | None = None,
           no_intro_outro: bool = False) -> int:
    """out=None: openboxxx's dry run (counts only, writes nothing). Returns its exit code."""
    exe = find_binary(binary)
    if out is not None and not Path(out).is_dir():
        raise FileNotFoundError(f"{out}: not a mounted folder")
    with tempfile.TemporaryDirectory() as tmp:
        snap = db.backup(db_path, Path(tmp) / "mixxxdb.sqlite")
        with closing(db.connect(snap)) as con:
            ids = selected_tracks(con, crates, playlists)
        if ids is not None and not ids:
            raise ValueError("the selected crates/playlists are empty")
        cmd = [exe, "--db", str(snap)]
        if ids is not None:
            cmd += ["--ids", ",".join(map(str, sorted(ids)))]
        if out is not None:
            cmd += ["--out", str(out), "--copy-audio"]
        if no_intro_outro:
            cmd.append("--no-intro-outro")
        return subprocess.run(cmd).returncode
