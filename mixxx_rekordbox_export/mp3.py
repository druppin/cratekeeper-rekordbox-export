"""How far rekordbox's decoder is from Mixxx's, in ms, so grids and cues land on the same beat.

The numbers are mixxx-utils' calibration (encoder_tools.py, measured against rekordbox),
keyed on the MP3's header case. eyed3 found the case there; this reads the same headers with
the standard library:
  A: no Xing/Info header   B: Xing but no LAME tag   C: LAME tag, music CRC 0   D: LAME tag with CRC
"""
from pathlib import Path

DECODERS = ("MAD", "FFmpeg", "CoreAudio")
OFFSETS = {"MAD": {"A": 26, "D": 26}, "FFmpeg": {"D": 26}, "CoreAudio": {"A": 13, "B": 11, "C": 26, "D": 50}}
M4A_MS = 48


def header_case(data: bytes) -> str | None:
    """A-D from the file's first bytes, or None if no MPEG frame is found."""
    i = 0
    if data[:3] == b"ID3":
        size = 0
        for b in data[6:10]:
            size = size << 7 | (b & 0x7F)
        i = 10 + size + (10 if data[5] & 0x10 else 0)
    while i + 4 <= len(data):
        if data[i] == 0xFF and data[i + 1] & 0xE0 == 0xE0 and data[i + 1] >> 1 & 3 and data[i + 2] >> 4 != 15:
            break
        i += 1
    else:
        return None
    mpeg1 = data[i + 1] >> 3 & 3 == 3
    mono = data[i + 3] >> 6 == 3
    side = (17 if mono else 32) if mpeg1 else (9 if mono else 17)
    x = i + 4 + side
    if data[x:x + 4] not in (b"Xing", b"Info"):
        return "A"
    lame = data.find(b"LAME", x, x + 200)  # eyed3 looks for "LAME" in the first frame too
    if lame < 0:
        return "B"
    crc = data[lame + 32:lame + 34]
    return "D" if len(crc) == 2 and int.from_bytes(crc, "big") > 0 else "C"


def offset_ms(path: str | Path, decoder: str = "MAD") -> int:
    if decoder not in DECODERS:
        raise ValueError(f"mp3 decoder must be one of {DECODERS}")
    suffix = Path(path).suffix.lower()
    if suffix == ".m4a":
        return M4A_MS
    if suffix != ".mp3":
        return 0
    try:
        with open(path, "rb") as f:
            head = f.read(10)
            if head[:3] == b"ID3":  # skip past a (possibly large, cover art) ID3v2 tag
                size = 0
                for b in head[6:10]:
                    size = size << 7 | (b & 0x7F)
                f.seek(0)
                head = f.read(10 + size + 10 + 4096)
            else:
                head += f.read(4096)
    except OSError:
        return 0  # missing file: rekordbox will report it anyway
    case = header_case(head)
    return OFFSETS[decoder].get(case, 0) if case else 0


# --- frames, for the players' seek index (ANLZ PVBR) -----------------------------------------

_KBPS = {True: [0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320],
         False: [0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160]}
_RATES = {3: (44100, 48000, 32000), 2: (22050, 24000, 16000), 0: (11025, 12000, 8000)}


def frames(data: bytes) -> tuple[list[int], int, bool]:
    """(byte offsets of the audio frames on a player's timeline, samples per frame, VBR?).
    The timeline starts at the first frame after the ID3v2 tag; a Xing/Info header frame counts
    only when LAME wrote it (rekordbox's behaviour, per open-sustain/sustain#290). Layer III only."""
    i = 0
    if data[:3] == b"ID3":
        i = 10 + sum((b & 0x7F) << (7 * (3 - k)) for k, b in enumerate(data[6:10])) + (10 if data[5] & 0x10 else 0)
    while i + 4 <= len(data) and not (data[i] == 0xFF and data[i + 1] & 0xE6 == 0xE2):  # sync + layer III
        i += 1
    out, kbps, spf = [], [], 1152
    while i + 4 <= len(data):
        b1, b2 = data[i + 1], data[i + 2]
        version, br, sr = b1 >> 3 & 3, b2 >> 4, b2 >> 2 & 3
        if data[i] != 0xFF or b1 & 0xE6 != 0xE2 or version == 1 or br in (0, 15) or sr == 3:
            break  # end of audio (ID3v1, APE tag, garbage)
        mpeg1 = version == 3
        spf = 1152 if mpeg1 else 576
        out.append(i)
        kbps.append(_KBPS[mpeg1][br])
        i += (144000 if mpeg1 else 72000) * kbps[-1] // _RATES[version][sr] + (b2 >> 1 & 1)
    if out:
        mono = data[out[0] + 3] >> 6 == 3
        x = out[0] + 4 + ((17 if mono else 32) if spf == 1152 else (9 if mono else 17))
        if data[x:x + 4] in (b"Xing", b"Info"):  # a header frame: its own bitrate says nothing
            kbps = kbps[1:]
            if data.find(b"LAME", x, x + 200) < 0:
                out = out[1:]  # an FFmpeg (or other) header frame isn't audio on the player's timeline
    return [o - out[0] for o in out], spf, len(set(kbps)) > 1


def seek_index(path: str | Path) -> list[int]:
    """The 401 words of an ANLZ PVBR tag: for VBR, word i is the byte offset of frame
    floor((i+1)n/400) - 8 (open-sustain/sustain#290, exact on 57 of 58 files); for CBR, zeros;
    word 400 is the track's length in samples. All zeros for non-MP3s, as rekordbox writes them."""
    if Path(path).suffix.lower() != ".mp3":
        return [0] * 401
    try:
        data = Path(path).read_bytes()
    except OSError:
        return [0] * 401
    offs, spf, vbr = frames(data)
    n = len(offs)
    words = [offs[max(0, (i + 1) * n // 400 - 8)] for i in range(400)] if vbr and n else [0] * 400
    return words + [n * spf]
