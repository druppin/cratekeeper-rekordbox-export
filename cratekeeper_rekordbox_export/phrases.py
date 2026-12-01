"""Phrase analysis (the ANLZ PSSI tag: what CDJ-3000s and rekordbox show as Intro / Up / Down /
Chorus / Outro, and use for lighting).

Mixxx has no phrase analysis, so this is ours: the grid cut into 16-beat blocks from its first
downbeat (beat 1 of a bar, as export.align_bars() set it from your cues), each labelled by its energy and bass from the colour waveform,
with Mixxx's intro and outro markers deciding Intro and Outro when you've set them. Always
rekordbox's "high" mood (the EDM labels). A heuristic: it gets drops and breakdowns, not verses.

Layout per Deep Symmetry's anlz.adoc and crate-digger's ksy; header constants and the XOR mask
rekordbox 6+ applies are checked against a real rekordbox file.
"""
import struct

BLOCK = 16  # beats
INTRO, UP, DOWN, CHORUS, OUTRO = 1, 2, 3, 5, 6  # high mood phrase kinds
HIGH_MOOD = 1
_MASK = bytes.fromhex("CBE1EEFAE5EEADEEE9D2E9EBE1E9F3E8E9F4E1")


def energy(pwv5: bytes) -> list[tuple[int, int]]:
    """(height 0-31, bass 0-7) per 1/150 s, from a PWV5 (colour detail) tag's entries."""
    vals = struct.unpack(f">{len(pwv5) // 2}H", pwv5[:len(pwv5) // 2 * 2])
    return [(v >> 2 & 31, v >> 13) for v in vals]


def label(beats: list[tuple[float, int, float]], levels: list[tuple[int, int]],
          intro_end: float | None = None, outro_start: float | None = None) -> tuple[list[tuple[int, int]], int]:
    """([(first beat, kind)], end beat), beats numbered from 1 as in the beat grid. Empty for tracks
    shorter than two blocks."""
    first = next((k for k, b in enumerate(beats) if b[1] == 1), 0)  # beats before the first downbeat: no phrase
    blocks = (len(beats) - 1 - first) // BLOCK  # whole blocks only; a block ends on the next block's first beat
    if blocks < 2 or not levels:
        return [], 0
    starts = [beats[first + b * BLOCK][0] for b in range(blocks + 1)]

    def level(a: float, b: float) -> float:
        part = levels[int(a * 150):max(int(b * 150), int(a * 150) + 1)]
        return sum(h * (1 + bass / 7) for h, bass in part) / len(part) if part else 0.0

    e = [level(starts[b], starts[b + 1]) for b in range(blocks)]
    top = max(e) or 1.0
    kinds = [CHORUS if x >= 0.75 * top else DOWN if x < 0.45 * top else UP for x in e]
    for b in range(1, blocks - 1):  # a build: rising out of a quiet block into a drop
        if kinds[b] == DOWN and kinds[b + 1] == CHORUS and e[b] > 1.5 * e[b - 1]:
            kinds[b] = UP
    first_main = next((b for b, k in enumerate(kinds) if k != DOWN), 0)
    last_chorus = max((b for b, k in enumerate(kinds) if k == CHORUS), default=blocks - 1)
    for b in range(blocks):
        if (intro_end is not None and starts[b + 1] <= intro_end + 0.5) or (intro_end is None and b < max(first_main, 1)):
            kinds[b] = INTRO
        elif (outro_start is not None and starts[b] >= outro_start - 0.5) or (outro_start is None and b > last_chorus):
            kinds[b] = OUTRO
    out = []
    for b, k in enumerate(kinds):
        if not out or out[-1][1] != k:
            out.append((first + b * BLOCK + 1, k))
    return out, first + blocks * BLOCK + 1


def mask(body: bytes, entries: int) -> bytes:
    """XOR with the base pattern plus the entry count, from the mood field on (its own inverse)."""
    return bytes(b ^ (_MASK[k % len(_MASK)] + entries) & 0xFF for k, b in enumerate(body))


def tag(phrases: list[tuple[int, int]], end_beat: int) -> bytes:
    """The PSSI tag, masked the way rekordbox 6+ writes it."""
    entries = b"".join(
        struct.pack(">HHHBBBBBBHHHBBBBH", i + 1, beat, kind, 0, 1 if kind in (INTRO, CHORUS, OUTRO) else 0,
                    0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)  # k1 = 1: "Intro 1", "Chorus 1"...; Up is "Up 1"
        for i, (beat, kind) in enumerate(phrases))
    n = len(phrases)
    body = struct.pack(">H6sH2sBB", HIGH_MOOD, bytes(6), end_beat, b"\x01\x00", 0, 0) + entries
    masked = mask(body, n)
    head = struct.pack(">IH", 24, n) + masked[:14]
    return b"PSSI" + struct.pack(">II", 12 + len(head), 12 + len(head) + len(masked) - 14) + head + masked[14:]
