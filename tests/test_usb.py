import sqlite3
import struct
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from mixxx_harness import db
from mixxx_harness.testing import make_db

from mixxx_rekordbox_export import anlz, pdb, usb
from mixxx_rekordbox_export.export import Mark
from test_export import beatgrid, mp3_bytes


def read_pdb(data: bytes) -> dict[int, list[bytes]]:
    """{table: [row bytes from its offset on]}, following page chains the way the ksy says."""
    n = struct.unpack_from("<I", data, 8)[0]
    out = {}
    for i in range(n):
        t, _, first, last = struct.unpack_from("<4I", data, 0x1C + 16 * i)
        rows, p = [], first
        while True:
            o = p * pdb.PAGE
            assert struct.unpack_from("<I", data, o + 4)[0] == p
            assert struct.unpack_from("<I", data, o + 8)[0] == t
            if not data[o + 0x1B] & 0x40:
                nro = int.from_bytes(data[o + 0x18:o + 0x1B], "little") & 0x1FFF
                for k in range(nro):
                    g, j = divmod(k, 16)
                    base = o + pdb.PAGE - g * 0x24
                    assert struct.unpack_from("<H", data, base - 4)[0] >> j & 1
                    rows.append(data[o + pdb.HEAP + struct.unpack_from("<H", data, base - 6 - 2 * j)[0]:])
            if p == last:
                break
            p = struct.unpack_from("<I", data, o + 12)[0]
        out[t] = rows
    return out


def read_string(row: bytes, at: int) -> str:
    k = row[at]
    if k & 1:
        return row[at + 1:at + (k >> 1)].decode("ascii")
    n = struct.unpack_from("<H", row, at + 1)[0]
    return row[at + 4:at + n].decode("ascii" if k == 0x40 else "utf-16-le")


class Pdb(unittest.TestCase):
    def test_strings(self):
        self.assertEqual(pdb.string(""), b"\x03")
        self.assertEqual(pdb.string("Pink"), b"\x0bPink")  # as in rekordbox's colour rows
        long = "x" * 200
        self.assertEqual(read_string(pdb.string(long), 0), long)
        self.assertEqual(read_string(pdb.string("Самурай"), 0), "Самурай")

    def test_many_rows_span_pages(self):
        rows = [pdb.genre_row(i, f"genre {i}" * 5) for i in range(1, 400)]
        data = pdb.build({pdb.GENRES: rows})
        got = read_pdb(data)[pdb.GENRES]
        self.assertEqual(len(got), 399)
        self.assertEqual(read_string(got[-1], 4), "genre 399" * 5)
        self.assertEqual(len(data) % pdb.PAGE, 0)

    def test_track_row_fields(self):
        t = dict(id=7, sample_rate=44100, file_size=123, bitrate=320, track_number=3, tempo=12800, duration=200,
                 year=2024, rating=4, color_id=2, file_type=1, artist_id=1, album_id=2, genre_id=3, key_id=4,
                 composer_id=0, play_count=9, date_added="2026-01-02", analyze_path="/PIONEER/USBANLZ/x.DAT",
                 analyze_date="2026-11-14", comment="", title="Track", filename="a.mp3", file_path="/Contents/a.mp3")
        row = pdb.track_row(t)
        self.assertEqual(struct.unpack_from("<I", row, 0x48)[0], 7)
        self.assertEqual(struct.unpack_from("<I", row, 0x38)[0], 12800)
        offsets = struct.unpack_from("<21H", row, 0x5E)
        self.assertEqual(read_string(row, offsets[17]), "Track")
        self.assertEqual(read_string(row, offsets[20]), "/Contents/a.mp3")
        self.assertEqual(read_string(row, offsets[14]), "/PIONEER/USBANLZ/x.DAT")


class Anlz(unittest.TestCase):
    def test_beats(self):
        self.assertEqual(anlz.beats(0.25, 3, 120, 1.5), [(3, 12000, 250), (4, 12000, 750), (1, 12000, 1250)])

    def test_files(self):
        marks = [Mark(0, False, 1.0, None, "drop", 0xFF8000), Mark(-1, True, 2.0, 3.0, "", 0)]
        dat, ext = anlz.files("/Contents/a.mp3", [(1, 12000, 250)], marks)
        for f in (dat, ext):
            self.assertEqual(f[:4], b"PMAI")
            self.assertEqual(struct.unpack(">I", f[8:12])[0], len(f))
        self.assertIn("/Contents/a.mp3".encode("utf-16-be"), dat)
        self.assertIn("drop\0".encode("utf-16-be"), ext)
        self.assertEqual(anlz.hot_cue_colour(0xFF8000), 0x25)  # orange


class Stick(unittest.TestCase):
    def test_write(self):
        d = Path(tempfile.mkdtemp())
        music, stick = d / "Music", d / "stick"
        music.mkdir()
        stick.mkdir()
        src = music / "a.mp3"
        src.write_bytes(mp3_bytes(True, True, 0x1234))
        make_db(d / "mixxx.sqlite", [(str(src), 1)], str(music))
        con = sqlite3.connect(d / "mixxx.sqlite")
        con.execute("UPDATE library SET filetype='mp3', samplerate=44100, duration=3, bpm=120, key='Am', "
                    "artist='Ärtist: X', album='LP', beats=?, beats_version='BeatGrid-2.0'", (beatgrid(120.0, 0),))
        con.execute("INSERT INTO Playlists (id, name, position, hidden) VALUES (1, 'Set', 1, 0)")
        con.execute("INSERT INTO PlaylistTracks (playlist_id, track_id, position) VALUES (1, 1, 1)")
        con.commit()
        con.close()
        with closing(db.connect(d / "mixxx.sqlite")) as c:
            self.assertEqual(usb.write(c, stick, dry_run=True)["to_copy"], 1)
            self.assertFalse((stick / "PIONEER").exists())
            counts = usb.write(c, stick)
        self.assertEqual((counts["tracks"], counts["playlists"]), (1, 1))
        audio = stick / "Contents" / "Ärtist_ X" / "LP" / "a.mp3"  # ':' isn't allowed on FAT
        self.assertEqual(audio.read_bytes(), src.read_bytes())
        tables = read_pdb((stick / "PIONEER/rekordbox/export.pdb").read_bytes())
        (track,) = tables[pdb.TRACKS]
        offsets = struct.unpack_from("<21H", track, 0x5E)
        self.assertEqual(read_string(track, offsets[20]), "/Contents/Ärtist_ X/LP/a.mp3")
        anlz_path = read_string(track, offsets[14])
        dat = (stick / anlz_path[1:]).read_bytes()
        self.assertIn(b"PQTZ", dat)
        self.assertEqual(len(tables[pdb.COLORS]), 8)
        self.assertEqual([read_string(r, 20) for r in tables[pdb.PLAYLIST_TREE]],
                         ["Mixxx playlists", "Set", "Mixxx crates"])
        with closing(db.connect(d / "mixxx.sqlite")) as c:  # again: nothing new to copy
            self.assertEqual(usb.write(c, stick)["to_copy"], 0)


if __name__ == "__main__":
    unittest.main()
