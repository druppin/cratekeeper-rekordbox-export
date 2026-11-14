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
