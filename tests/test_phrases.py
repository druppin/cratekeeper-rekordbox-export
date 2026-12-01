import struct
import unittest

from cratekeeper_rekordbox_export import phrases as ph

# 32 beats a phrase pair at 120 BPM: 16 beats = 8 s
BEATS = [(i * 0.5, i % 4 + 1, 120.0) for i in range(16 * 8 + 1)]


def levels(*blocks):
    """(height, bass) per 1/150 s; each block is 16 beats = 8 s = 1200 entries."""
    return [lv for b in blocks for lv in [b] * 1200]


class Label(unittest.TestCase):
    def test_shape(self):
        lv = levels((4, 1), (12, 3), (25, 7), (25, 7), (5, 1), (25, 7), (4, 1), (3, 0))
        found, end = ph.label(BEATS, lv)
        self.assertEqual(found, [(1, ph.INTRO), (17, ph.UP), (33, ph.CHORUS), (65, ph.DOWN), (81, ph.CHORUS),
                                 (97, ph.OUTRO)])
        self.assertEqual(end, 129)

    def test_mixxx_markers_win(self):
        lv = levels(*[(25, 7)] * 8)
        found, _ = ph.label(BEATS, lv, intro_end=16.0, outro_start=48.0)  # 2 blocks of intro, outro from block 6
        self.assertEqual(found, [(1, ph.INTRO), (33, ph.CHORUS), (97, ph.OUTRO)])

    def test_blocks_start_on_the_first_downbeat(self):
        beats = [(i * 0.5, (i + 2) % 4 + 1, 120.0) for i in range(16 * 8 + 1)]  # beat 0 is a "3": downbeat at index 2
        found, end = ph.label(beats, [(25, 7)] * 1200 * 9, intro_end=None, outro_start=None)
        self.assertEqual(found[0][0], 3)  # beat numbers count from 1: the third beat
        self.assertEqual(end, 3 + 7 * 16)  # 7 whole blocks fit after it

    def test_too_short(self):
        self.assertEqual(ph.label(BEATS[:20], levels((5, 1))), ([], 0))


class Tag(unittest.TestCase):
    def test_mask_matches_rekordbox(self):
        # a real rekordbox PSSI header (pyrekordbox test data): 19 entries, mood 2, end beat 353
        real = bytes.fromhex("de f6 01 0d f8 01 c0 01 fd 84 fd fe f4 fc")
        plain = struct.pack(">H6sH2sBB", 2, bytes(6), 353, b"\x01\x00", 0, 0)
        self.assertEqual(ph.mask(plain, 19), real)

    def test_round_trip(self):
        t = ph.tag([(1, ph.INTRO), (33, ph.CHORUS)], 129)
        self.assertEqual(t[:4], b"PSSI")
        lh, lt = struct.unpack(">II", t[4:12])
        self.assertEqual((lh, lt), (32, len(t)))
        self.assertEqual(struct.unpack(">IH", t[12:18]), (24, 2))
        body = ph.mask(t[18:], 2)
        self.assertEqual(struct.unpack(">H", body[:2])[0], ph.HIGH_MOOD)
        self.assertEqual(struct.unpack(">H", body[8:10])[0], 129)
        entries = [struct.unpack(">HHH", body[14 + 24 * i:20 + 24 * i]) for i in range(2)]
        self.assertEqual(entries, [(1, 1, ph.INTRO), (2, 33, ph.CHORUS)])
        self.assertEqual(body[14 + 7], 1)  # k1: "Intro 1"


if __name__ == "__main__":
    unittest.main()
