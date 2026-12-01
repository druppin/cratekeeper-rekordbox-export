import sqlite3
import struct
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from mixxx_harness import db
from mixxx_harness.testing import make_db

from cratekeeper_rekordbox_export import anlz, export, mp3, pdb, usb
from cratekeeper_rekordbox_export.export import Mark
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


def vbr_mp3(bitrates) -> bytes:
    """MPEG1 layer III 44.1 kHz frames at the given bitrate indexes (no Xing header)."""
    out = b""
    for br in bitrates:
        kbps = mp3._KBPS[True][br]
        out += bytes([0xFF, 0xFB, br << 4, 0x00]) + bytes(144000 * kbps // 44100 - 4)
    return out


class Mp3(unittest.TestCase):
    def test_seek_index(self):
        d = Path(tempfile.mkdtemp())
        (d / "v.mp3").write_bytes(vbr_mp3([9, 11] * 400))  # 800 frames alternating 128/192 kbps
        words = mp3.seek_index(d / "v.mp3")
        offs, spf, vbr = mp3.frames((d / "v.mp3").read_bytes())
        self.assertTrue(vbr)
        self.assertEqual(words[400], 800 * 1152)
        self.assertEqual(words[0], 0)  # frame floor(1*800/400) - 8 < 0: the first
        self.assertEqual(words[99], offs[100 * 800 // 400 - 8])
        (d / "c.mp3").write_bytes(vbr_mp3([9] * 100))
        self.assertEqual(mp3.seek_index(d / "c.mp3"), [0] * 400 + [100 * 1152])


class Pdb(unittest.TestCase):
    def test_tag_row_is_rekordboxs(self):  # the first row of a real exportExt.pdb
        real = bytes.fromhex("80060000000000000000000000000000000000000100000000000001031f250d47656e726503")
        self.assertEqual(pdb.tag_row(0, 0, 0, 1, True, "Genre")[:len(real)], real)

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


class Grid(unittest.TestCase):
    def test_constant(self):  # first beat 0.25 s before the start: begins on beat 2 of the bar
        self.assertEqual(export.grid([-11025], 120, 44100, 0, 1.5), [(0.25, 2, 120), (0.75, 3, 120), (1.25, 4, 120)])

    def test_variable(self):  # a BeatMap: each beat keeps Mixxx's position and the tempo to the next
        beats = export.grid([0, 22050, 33075, 44100], 120, 44100, 0, 10)
        self.assertEqual([(s, n, round(b)) for s, n, b in beats], [(0, 1, 120), (0.5, 2, 240), (0.75, 3, 240), (1.0, 4, 240)])


class Anlz(unittest.TestCase):
    def test_folder_hash(self):  # pairs from real rekordbox exports (fragmede/rekordbox-pdb test data)
        self.assertEqual(anlz.folder("/Contents/BABY GRAVY_Yung Gravy_bbno$/Baby Gravy 3/"
                                     "BABY GRAVY, Yung Gravy, bbno$ - Super Smash .mp3"), "/PIONEER/USBANLZ/P011/00005719")
        self.assertEqual(anlz.folder("/Contents/[a]pendics.shuffle/Framed And Defamed/01 A1 - It's In The Eyes.mp3"),
                         "/PIONEER/USBANLZ/P017/0000CA47")

    def test_waveforms(self):
        levels = [(i % 300 / 300, 0.3, 0.1, 0.03) for i in range(4500)]  # 30 s
        dat, ext = anlz.waveforms(levels)
        self.assertEqual([t[:4] for t in dat], [b"PWAV", b"PWV2"])
        self.assertEqual([len(t) for t in dat], [20 + 400, 20 + 100])
        self.assertEqual([t[:4] for t in ext], [b"PWV3", b"PWV5", b"PWV4"])
        self.assertEqual([len(t) for t in ext], [24 + 4500, 24 + 9000, 24 + 7200])
        self.assertTrue(all(b & 31 <= 31 and b >> 5 <= 7 for b in dat[0][20:]))

    def test_files(self):
        marks = [Mark(0, False, 1.0, None, "drop", 0xFF8000), Mark(-1, True, 2.0, 3.0, "", 0)]
        dat, ext = anlz.files("/Contents/a.mp3", [(0.25, 1, 120.0)], marks, [0] * 401)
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
        con.execute("INSERT INTO crates (id, name) VALUES (1, 'Peak time')")
        con.execute("INSERT INTO crate_tracks VALUES (1, 1)")
        con.commit()
        con.close()
        with closing(db.connect(d / "mixxx.sqlite")) as c:
            self.assertEqual(usb.write(c, stick, dry_run=True)["to_copy"], 1)
            self.assertFalse((stick / "PIONEER").exists())
            steps = []
            counts = usb.write(c, stick, progress=lambda n, t: steps.append((n, t)))
            self.assertEqual(steps, [(1, 2), (2, 2)])  # copy, then analyse, the one track
        self.assertEqual((counts["tracks"], counts["playlists"]), (1, 2))
        audio = stick / "Contents" / "Ärtist_ X" / "LP" / "a.mp3"  # ':' isn't allowed on FAT
        self.assertEqual(audio.read_bytes(), src.read_bytes())
        tables = read_pdb((stick / "PIONEER/rekordbox/export.pdb").read_bytes())
        (track,) = tables[pdb.TRACKS]
        offsets = struct.unpack_from("<21H", track, 0x5E)
        self.assertEqual(read_string(track, offsets[20]), "/Contents/Ärtist_ X/LP/a.mp3")
        anlz_path = read_string(track, offsets[14])
        dat = (stick / anlz_path[1:]).read_bytes()
        self.assertIn(b"PQTZ", dat)
        self.assertTrue(anlz_path.startswith(anlz.folder("/Contents/Ärtist_ X/LP/a.mp3")))
        ext_tables = read_pdb((stick / "PIONEER/rekordbox/exportExt.pdb").read_bytes())
        tag_names = [read_string(r, 31) for r in ext_tables[pdb.EXT_TAGS]]
        self.assertIn("Mixxx crates", tag_names)
        self.assertNotIn("Untitled Column", tag_names)
        crate_row = ext_tables[pdb.EXT_TAGS][tag_names.index("Peak time")]
        (link,) = ext_tables[pdb.EXT_TAG_TRACKS]
        self.assertEqual(struct.unpack_from("<II", link, 4), (1, struct.unpack_from("<I", crate_row, 20)[0]))
        self.assertEqual(len(tables[pdb.COLORS]), 8)
        self.assertEqual([read_string(r, 20) for r in tables[pdb.PLAYLIST_TREE]],
                         ["Mixxx playlists", "Set", "Mixxx crates", "Peak time"])
        with closing(db.connect(d / "mixxx.sqlite")) as c:  # again: nothing new to copy
            self.assertEqual(usb.write(c, stick)["to_copy"], 0)


if __name__ == "__main__":
    unittest.main()
