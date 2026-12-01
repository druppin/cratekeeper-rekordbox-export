"""Write the per-track analysis files players load with a track (ANLZ0000.DAT and .EXT).

Layout from Deep Symmetry's analysis (crate-digger rekordbox_anlz.ksy, anlz.adoc) and pyrekordbox's
structs; the file header values are copied from real rekordbox files. Big-endian.
We write the path, seek index, beat grid, cues and waveforms (blue and colour, preview and detail).
Phrases (PSSI) come from phrases.py. shortcut: no .2EX file (CDJ-3000 3-band waveforms); the
CDJ-3000 then shows the colour waveform. Add it if wanted.
"""
import struct

from cratekeeper_rekordbox_export.export import Mark

# rekordbox's 4x4 hot cue palettes: code -> RGB (Beat Link's CueList.findRekordboxColor)
HOT_CUE_COLOURS = {
    0x01: 0x305AFF, 0x02: 0x5073FF, 0x03: 0x508CFF, 0x04: 0x50A0FF, 0x05: 0x50B4FF, 0x06: 0x50B0F2,
    0x07: 0x50AEE8, 0x08: 0x45ACDB, 0x09: 0x00E0FF, 0x0A: 0x19DAF0, 0x0B: 0x32D2E6, 0x0C: 0x21B4B9,
    0x0D: 0x20AAA0, 0x0E: 0x1FA392, 0x0F: 0x19A08C, 0x10: 0x14A584, 0x11: 0x14AA7D, 0x12: 0x10B176,
    0x13: 0x30D26E, 0x14: 0x37DE5A, 0x15: 0x3CEB50, 0x16: 0x28E214, 0x17: 0x7DC13D, 0x18: 0x8CC832,
    0x19: 0x9BD723, 0x1A: 0xA5E116, 0x1B: 0xA5DC0A, 0x1C: 0xAAD208, 0x1D: 0xB4C805, 0x1E: 0xB4BE04,
    0x1F: 0xBAB404, 0x20: 0xC3AF04, 0x21: 0xE1AA00, 0x22: 0xFFA000, 0x23: 0xFF9600, 0x24: 0xFF8C00,
    0x25: 0xFF7500, 0x26: 0xE0641B, 0x27: 0xE0461E, 0x28: 0xE0301E, 0x29: 0xE02823, 0x2A: 0xE62828,
    0x2B: 0xFF376F, 0x2C: 0xFF2D6F, 0x2D: 0xFF127B, 0x2E: 0xF51E8C, 0x2F: 0xEB2DA0, 0x30: 0xE637B4,
    0x31: 0xDE44CF, 0x32: 0xDE448D, 0x33: 0xE630B4, 0x34: 0xE619DC, 0x35: 0xE600FF, 0x36: 0xDC00FF,
    0x37: 0xCC00FF, 0x38: 0xB432FF, 0x39: 0xB93CFF, 0x3A: 0xC542FF, 0x3B: 0xAA5AFF, 0x3C: 0xAA72FF,
    0x3D: 0x8272FF, 0x3E: 0x6473FF,
}
NO_LOOP = 0xFFFFFFFF


def hot_cue_colour(rgb: int) -> int:
    """The palette code nearest a Mixxx hot cue colour."""
    r, g, b = rgb >> 16, rgb >> 8 & 255, rgb & 255
    return min(HOT_CUE_COLOURS, key=lambda c: ((HOT_CUE_COLOURS[c] >> 16) - r) ** 2
               + ((HOT_CUE_COLOURS[c] >> 8 & 255) - g) ** 2 + ((HOT_CUE_COLOURS[c] & 255) - b) ** 2)


def _tag(fourcc: bytes, head: bytes, body: bytes = b"") -> bytes:
    return fourcc + struct.pack(">II", 12 + len(head), 12 + len(head) + len(body)) + head + body


def _file(tags: list[bytes]) -> bytes:
    body = b"".join(tags)
    return b"PMAI" + struct.pack(">IIIIII", 0x1C, 0x1C + len(body), 1, 0x10000, 0x10000, 0) + body


def _path(path: str) -> bytes:
    p = (path + "\0").encode("utf-16-be")
    return _tag(b"PPTH", struct.pack(">I", len(p)), p)


def _grid(entries) -> bytes:
    return _tag(b"PQTZ", struct.pack(">III", 0, 0x80000, len(entries)),
                b"".join(struct.pack(">HHI", *e) for e in entries))


def _ms(seconds: float | None) -> int:
    return NO_LOOP if seconds is None else round(seconds * 1000)


def _cue_list(hot: bool, marks: list[Mark]) -> bytes:
    """PCOB: the original cue list (3 hot cues on older players; we write all, as hot_cue numbers)."""
    entries = []
    for i, m in enumerate(marks):
        first, last = 0xFFFF if i == 0 else i - 1, 0xFFFF if i == len(marks) - 1 else i + 1
        entries.append(b"PCPT" + struct.pack(">IIIIIHHBBHII", 0x1C, 0x38, m.num + 1 if hot else 0, 0, 0x10000,
                                             first, last, 2 if m.loop else 1, 0, 1000, _ms(m.start),
                                             _ms(m.end) if m.loop else NO_LOOP) + bytes(16))
    # memory_count: unknown; -1 is what rekordbox writes for an empty list
    return _tag(b"PCOB", struct.pack(">IHHi", int(hot), 0, len(entries), -1), b"".join(entries))


def _cue_list_2(hot: bool, marks: list[Mark]) -> bytes:
    """PCO2 (nxs2 and later): adds names and hot cue colours."""
    entries = []
    for m in marks:
        comment = (m.label + "\0").encode("utf-16-be") if m.label else b""
        code = hot_cue_colour(m.rgb) if hot else 0
        rgb = HOT_CUE_COLOURS[code] if hot else 0
        body = struct.pack(">IB3sIIB7sHHI", m.num + 1 if hot else 0, 2 if m.loop else 1, b"\x00\x03\xe8",
                           _ms(m.start), _ms(m.end) if m.loop else NO_LOOP, 0, b"\x01" + bytes(6), 0, 0,
                           len(comment)) + comment + bytes([code, rgb >> 16, rgb >> 8 & 255, rgb & 255])
        entries.append(b"PCP2" + struct.pack(">II", 0x10, 12 + len(body)) + body)
    return _tag(b"PCO2", struct.pack(">IHH", int(hot), len(entries), 0), b"".join(entries))


def folder(audio_path: str) -> str:
    """The folder a player looks in for a track's analysis: it computes it from the audio path, and
    ignores the path in export.pdb (cdj2000-emulator#53; checked here against all 13 tracks of two
    real rekordbox exports). Two tracks can share one; the second gets ANLZ0001, and so on."""
    n = 0
    units = audio_path.encode("utf-16-le")
    for k in range(0, len(units), 2):
        c = units[k] | units[k + 1] << 8
        n = ((n * 0x5BC9 + c) * 0x93B5 + c) & 0xFFFFFFFF
    n %= 200003
    p = sum((n >> bit & 1) << i for i, bit in enumerate((0, 2, 6, 7, 9, 13, 16)))
    return f"/PIONEER/USBANLZ/P{p:03X}/{n:08X}"


# --- waveforms -----------------------------------------------------------------------------------
# From audio.levels() (full, low, mid, high per 1/150 s). Bit layouts per Deep Symmetry; how tall
# and how white is ours: scaled so the averages match a real rekordbox file (detail height ~6 of 31,
# preview ~15 of 31, tiny ~11 of 15, colour mostly bass red), since rekordbox's own maths is unknown.

def _columns(rows: list, n: int) -> list[list]:
    size = len(rows)
    return [rows[c * size // n:max(c * size // n + 1, (c + 1) * size // n)] for c in range(n)] if size else [[]] * n


def waveforms(levels: list[tuple[float, float, float, float]]) -> tuple[list[bytes], list[bytes]]:
    """([PWAV, PWV2] for .DAT, [PWV3, PWV5, PWV4] for .EXT)."""
    mean = sum(lv[0] for lv in levels) / len(levels) if levels else 0
    heights, whites, colours = [], [], []
    for full, low, mid, high in levels:
        h = min(31, round(6.2 * full / mean)) if mean else 0
        bands = low + mid + high
        top = max(low, mid, high) or 1
        heights.append(h)
        whites.append(min(7, round(7 * 2.5 * high / bands)) if bands else 0)
        colours.append((round(7 * low / top), round(7 * mid / top), round(7 * high / top)))
    avg = lambda xs: sum(xs) / len(xs) if xs else 0
    preview = bytes(min(31, round(2.4 * avg(hs))) | round(avg(ws)) << 5
                    for hs, ws in zip(_columns(heights, 400), _columns(whites, 400)))
    tiny = bytes(min(15, round(1.8 * avg(hs))) for hs in _columns(heights, 100))
    detail = bytes(h | w << 5 for h, w in zip(heights, whites))
    colour = b"".join(struct.pack(">H", r << 13 | g << 10 | b << 7 | h << 2) for (r, g, b), h in zip(colours, heights))
    # colour preview, 6 bytes a column; Beat Link reads bytes 3-5 as low, mid, high heights
    cols = [tuple(avg([lv[c] for lv in col]) for c in range(4)) for col in _columns(levels, 1200)]
    peak = [max((col[c] for col in cols), default=0) or 1.0 for c in range(4)]
    colour_preview = b"".join(bytes([
        min(255, round(120 * col[3] / peak[3])), round(255 * col[0] / peak[0]), round(120 * col[0] / peak[0]),
        round(110 * col[1] / peak[1]), round(72 * col[2] / peak[2]), round(39 * col[3] / peak[3])]) for col in cols)
    dat = [_tag(b"PWAV", struct.pack(">II", len(preview), 0x10000), preview),
           _tag(b"PWV2", struct.pack(">II", len(tiny), 0x10000), tiny)]
    ext = [_tag(b"PWV3", struct.pack(">III", 1, len(detail), 0x960000), detail),
           _tag(b"PWV5", struct.pack(">III", 2, len(heights), 0x960305), colour),
           _tag(b"PWV4", struct.pack(">III", 6, len(cols), 0), colour_preview)]
    return dat, ext


def files(audio_path: str, beats, marks: list[Mark], seek: list[int], waves=([], []),
          song_structure: bytes | None = None) -> tuple[bytes, bytes]:
    """(ANLZ DAT, EXT) contents. audio_path: the track's path on the stick; beats: export.grid();
    seek: mp3.seek_index(); waves: waveforms() or ([], []) for none; song_structure: phrases.tag().
    Tags in rekordbox's order."""
    hot = sorted((m for m in marks if m.num >= 0), key=lambda m: m.num)
    mem = sorted((m for m in marks if m.num < 0), key=lambda m: m.start)
    wave_dat, wave_ext = waves
    grid = _grid([(n, round(bpm * 100), round(sec * 1000)) for sec, n, bpm in beats])
    dat = _file([_path(audio_path), _tag(b"PVBR", struct.pack(">I", 0), struct.pack(">401I", *seek)), grid,
                 *wave_dat, _cue_list(True, hot), _cue_list(False, mem)])
    ext = _file([_path(audio_path), *wave_ext[:1], _cue_list(True, hot), _cue_list(False, mem),
                 _cue_list_2(True, hot), _cue_list_2(False, mem), *wave_ext[1:],
                 *([song_structure] if song_structure else [])])
    return dat, ext


def read_tags(data: bytes) -> dict[bytes, bytes]:
    """{fourcc: whole tag} of an ANLZ file, to reuse waveforms already on the stick."""
    out, i = {}, struct.unpack(">I", data[4:8])[0] if data[:4] == b"PMAI" else len(data)
    while i + 12 <= len(data):
        size = struct.unpack(">I", data[i + 8:i + 12])[0]
        if size < 12:
            break
        out[data[i:i + 4]] = data[i:i + size]
        i += size
    return out
