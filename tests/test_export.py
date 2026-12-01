import struct
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from mixxx_harness import db
from mixxx_harness.testing import make_db

from cratekeeper_rekordbox_export import export, mp3


def beatgrid(bpm: float, frame: int) -> bytes:
    """A Mixxx BeatGrid-2.0 blob: Bpm{1: double} as field 1, Beat{1: varint} as field 2."""
    bpm_msg = b"\x09" + struct.pack("<d", bpm)
    v = frame & ((1 << 64) - 1)
    var = bytearray()
    while True:
        b, v = v & 0x7F, v >> 7
        var.append(b | (0x80 if v else 0))
        if not v:
            break
    beat = b"\x08" + bytes(var)
    return b"\x0a" + bytes([len(bpm_msg)]) + bpm_msg + b"\x12" + bytes([len(beat)]) + beat


def mp3_bytes(xing: bool, lame: bool, crc: int) -> bytes:
    frame = bytearray(b"\xff\xfb\x90\x00" + bytes(32))  # MPEG1 layer III stereo: side info 32 bytes
    if xing:
        frame += b"Info" + bytes(8 + 100 + 4)
        if lame:
            tag = bytearray(b"LAME3.100" + bytes(27))
            tag[32:34] = crc.to_bytes(2, "big")
            frame += tag
    return b"ID3\x04\x00\x00\x00\x00\x00\x05" + bytes(5) + bytes(frame) + bytes(400)


class Mp3(unittest.TestCase):
    def test_cases(self):
        self.assertEqual(mp3.header_case(mp3_bytes(False, False, 0)), "A")
        self.assertEqual(mp3.header_case(mp3_bytes(True, False, 0)), "B")
        self.assertEqual(mp3.header_case(mp3_bytes(True, True, 0)), "C")
        self.assertEqual(mp3.header_case(mp3_bytes(True, True, 0x1234)), "D")


class Xml(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        music = self.dir / "Music"
        music.mkdir()
        self.paths = [str(music / "a.mp3"), str(music / "b.flac"), str(music / "c.ogg")]
        (music / "a.mp3").write_bytes(mp3_bytes(True, True, 0x1234))  # case D: 26 ms with MAD
        self.db = self.dir / "mixxxdb.sqlite"
        make_db(self.db, [(p, 0) for p in self.paths], str(music))
        import sqlite3
        con = sqlite3.connect(self.db)
        for i, ft in enumerate(["mp3", "flac", "ogg"], 1):
            con.execute("UPDATE library SET filetype=?, samplerate=44100, duration=200.4, bpm=120, key='Am', "
                        "rating=3, color=16711680, beats=?, beats_version='BeatGrid-2.0' WHERE id=?",
                        (ft, beatgrid(120.0, -11025), i))  # first beat 0.25 s before the start
        # hot cue A at 1 s (stereo samples), a loop on pad B, a main cue, an intro (ignored)
        con.executemany("INSERT INTO cues (track_id, type, position, length, hotcue, label, color) VALUES (1,?,?,?,?,?,?)",
                        [(1, 88200, 0, 0, "drop", 0xFF8000), (4, 176400, 88200, 1, "", 0x00FF00),
                         (2, 0, 0, -1, "", 0), (6, 44100, 0, -1, "", 0)])
        con.execute("INSERT INTO Playlists (id, name, position, hidden) VALUES (1, 'Set', 1, 0), (2, 'Auto DJ', 0, 1)")
        con.execute("INSERT INTO PlaylistTracks (playlist_id, track_id, position) VALUES (1, 2, 1), (1, 1, 2)")
        con.execute("INSERT INTO crates (id, name) VALUES (1, 'House')")
        con.execute("INSERT INTO crate_tracks VALUES (1, 1)")
        con.commit()
        con.close()

    def build(self, **kw):
        with closing(db.connect(self.db)) as con:
            return export.build(con, **kw)

    def test_exclude_crate_leaves_its_tracks_out_everywhere(self):
        tree, counts = self.build(exclude_crates=["House", "gone since"])  # a crate that no longer exists: ignored
        self.assertEqual(counts["tracks"], 1)  # track 1 is in House
        self.assertIsNone(tree.find(".//COLLECTION/TRACK[@TrackID='1']"))
        names = [n.get("Name") for n in tree.iter("NODE") if n.get("Type") == "1"]
        self.assertEqual(names, ["Set"])  # House itself is gone too
        set_node = next(n for n in tree.iter("NODE") if n.get("Name") == "Set")
        self.assertEqual([t.get("Key") for t in set_node], ["2"])  # and track 1 left the playlist

    def test_crates_mods_write_are_left_out(self):
        from unittest import mock
        from mixxx_harness.mods import Owns
        suggester = mock.Mock(owns=Owns(crates=frozenset({"House"})))
        with mock.patch("mixxx_harness.mods.load", return_value=([suggester], [])):
            _, counts = self.build()
        self.assertEqual(counts["playlists"], 1)  # 'Set' only; the mod's crate 'House' left out

    def test_collection(self):
        tree, counts = self.build()
        self.assertEqual(counts, {"tracks": 2, "skipped": 1, "playlists": 2})  # ogg skipped; Auto DJ left out
        t = tree.find(".//TRACK[@TrackID='1']")
        self.assertEqual(t.get("Tonality"), "Am")
        self.assertEqual(t.get("Rating"), "153")
        self.assertEqual(t.get("Colour"), "0xFF0000")
        self.assertEqual(t.get("TotalTime"), "200")
        self.assertTrue(t.get("Location").startswith("file://localhost/"))
        tempo = t.find("TEMPO")  # -0.25 s + 0.026 s offset -> next beat at 0.276 s, beat 2 of the bar
        self.assertEqual((tempo.get("Inizio"), tempo.get("Battito")), ("0.276", "2"))
        marks = [(m.get("Num"), m.get("Type"), m.get("Start"), m.get("End")) for m in t.findall("POSITION_MARK")]
        self.assertIn(("0", "0", "1.026", None), marks)  # hot cue A
        self.assertIn(("-1", "0", "1.026", None), marks)  # and its memory cue
        self.assertIn(("1", "4", "2.026", "3.026"), marks)  # hot loop on pad B
        self.assertIn(("-1", "0", "0.026", None), marks)  # main cue
        self.assertEqual(len(marks), 6)  # + memory loop + make_db's own main cue; intro not exported
        hot = t.find("POSITION_MARK[@Num='0']")
        self.assertEqual((hot.get("Name"), hot.get("Red"), hot.get("Green")), ("drop", "255", "128"))
        set_ = tree.find(".//NODE[@Name='Set']")
        self.assertEqual([k.get("Key") for k in set_], ["2", "1"])  # Mixxx's order

    def test_selection_and_map(self):
        tree, counts = self.build(crates=["House"], maps=[(str(self.dir / "Music"), "D:\\Music")])
        self.assertEqual(counts["tracks"], 1)
        self.assertEqual(tree.find(".//TRACK[@TrackID='1']").get("Location"), "file://localhost/D:/Music/a.mp3")
        self.assertIsNone(tree.find(".//NODE[@Name='Set']"))
        with self.assertRaises(ValueError):
            self.build(crates=["Nope"])

    def test_write_is_read_only(self):
        before = self.db.read_bytes()
        with closing(db.connect(self.db)) as con:
            export.write(con, self.dir / "out" / "rekordbox.xml")
        self.assertTrue((self.dir / "out" / "rekordbox.xml").read_text().startswith("<?xml"))
        self.assertEqual(self.db.read_bytes(), before)



class AlignBarsTest(unittest.TestCase):
    BEATS = [(i * 0.5, i % 4 + 1, 120.0) for i in range(32)]  # 120 BPM: a beat every 0.5 s

    def cue(self, num, sec):
        return export.Mark(num, False, sec, None, "", 0)

    def test_cues_on_beat_3_become_beat_1(self):
        out = export.align_bars(self.BEATS, [self.cue(0, 1.0), self.cue(1, 9.0)])  # beats 2 and 18: both "3"
        self.assertEqual([n for _, n, _ in out[:6]], [3, 4, 1, 2, 3, 4])
        self.assertEqual([s for s, _, _ in out], [s for s, _, _ in self.BEATS])  # times untouched

    def test_cue_a_breaks_a_tie_and_off_grid_cues_dont_vote(self):
        out = export.align_bars(self.BEATS, [self.cue(1, 1.0), self.cue(0, 1.5), self.cue(2, 2.75)])
        self.assertEqual(out[3][1], 1)  # A (1.5 s, beat index 3) wins over B; C is half a beat off
        self.assertEqual(export.align_bars(self.BEATS, [self.cue(-1, 0.5)])[1][1], 1)  # memory cue alone
        self.assertEqual(export.align_bars(self.BEATS, []), self.BEATS)

class KeyNotationTest(unittest.TestCase):
    def test_all_24_keys(self):
        # Mixxx's key_id order, against the published Camelot and Open Key wheels
        classic = "C Db D Eb E F F# G Ab A Bb B Cm C#m Dm Ebm Em Fm F#m Gm G#m Am Bbm Bm".split()
        camelot = "8B 3B 10B 5B 12B 7B 2B 9B 4B 11B 6B 1B 5A 12A 7A 2A 9A 4A 11A 6A 1A 8A 3A 10A".split()
        openkey = "1d 8d 3d 10d 5d 12d 7d 2d 9d 4d 11d 6d 10m 5m 12m 7m 2m 9m 4m 11m 6m 1m 8m 3m".split()
        for i in range(24):
            for notation, want in (("classic", classic), ("camelot", camelot), ("openkey", openkey)):
                self.assertEqual(export.key_name(i + 1, "x", notation), want[i], (i + 1, notation))
        self.assertEqual(export.key_name(22, "8A", "mixxx"), "8A")  # as stored
        self.assertEqual(export.key_name(0, "", "camelot"), "")  # no key: left alone

if __name__ == "__main__":
    unittest.main()
