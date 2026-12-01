"""Write PIONEER/rekordbox/export.pdb, the DeviceSQL database Pioneer players read.

Layout from Deep Symmetry's analysis (crate-digger rekordbox_pdb.ksy and exports.adoc); every
constant not explained there is copied from what rekordbox itself writes (two real exports,
fragmede/rekordbox-pdb test data), and the result is laid out the way those are:
page 0 is the header; table i has its index page at 1 + 2i and its first data page (or, when
empty, a blank reserved page) at 2 + 2i; further data pages go after those. Little-endian.
"""
import struct

from cratekeeper_rekordbox_export.standard_rows import STANDARD

PAGE = 4096
HEAP = 0x28  # rows start after the 40-byte page header
TRACKS, GENRES, ARTISTS, ALBUMS, LABELS, KEYS, COLORS, PLAYLIST_TREE, PLAYLIST_ENTRIES = range(9)
ARTWORK, HISTORY_TABLE = 13, 19
EXT_TAGS, EXT_TAG_TRACKS, EXT_N_TABLES = 3, 4, 9  # exportExt.pdb
N_TABLES = 20
SHIFTED = {TRACKS, ARTISTS, ALBUMS, HISTORY_TABLE}  # export.pdb rows whose bytes 2-3 are index_shift: row number in page * 0x20
EMPTY_INDEX_ENTRY = 0x1FFFFFF8
INDEX_ENTRIES = 1004


def string(s: str | None) -> bytes:
    """A DeviceSQL string: short ASCII (up to 126 chars), long ASCII, or UTF-16LE."""
    s = s or ""
    if s.isascii():
        b = s.encode("ascii")
        if len(b) <= 126:
            return bytes([(len(b) + 1) << 1 | 1]) + b
        return struct.pack("<BHB", 0x40, len(b) + 4, 0) + b
    b = s.encode("utf-16-le")
    return struct.pack("<BHB", 0x90, len(b) + 4, 0) + b


def _pad4(b: bytes) -> bytes:
    return b + bytes(-len(b) % 4)


# --- rows --------------------------------------------------------------------------------------

def genre_row(id_: int, name: str) -> bytes:  # also labels
    return _pad4(struct.pack("<I", id_) + string(name))


def artist_row(id_: int, name: str) -> bytes:
    return _pad4(struct.pack("<HHIBB", 0x60, 0, id_, 3, 10) + string(name))


def album_row(id_: int, name: str, artist_id: int) -> bytes:
    return _pad4(struct.pack("<HHIIIIBB", 0x80, 0, 0, artist_id, id_, 0, 3, 0x16) + string(name))


def key_row(id_: int, name: str) -> bytes:
    return _pad4(struct.pack("<II", id_, id_) + string(name))


def artwork_row(id_: int, path: str) -> bytes:
    return _pad4(struct.pack("<I", id_) + string(path))


def tag_row(index: int, category: int, position: int, id_: int, is_category: bool, name: str) -> bytes:
    """exportExt.pdb My Tag (or category, which has category 0). index: the row's place in the table."""
    name_s = string(name)
    return _pad4(struct.pack("<HHQIIIIBBB", 0x0680, index * 0x20, 0, category, position, id_,
                             0x01000000 if is_category else 0, 3, 31, 31 + len(name_s)) + name_s + string(""))


def tag_track_row(track_id: int, tag_id: int) -> bytes:
    return struct.pack("<IIII", 0, track_id, tag_id, 3)


def playlist_tree_row(id_: int, parent: int, order: int, name: str, folder: bool) -> bytes:
    return _pad4(struct.pack("<IIIII", parent, 0, order, id_, int(folder)) + string(name))


def playlist_entry_row(index: int, track_id: int, playlist_id: int) -> bytes:
    return struct.pack("<III", index, track_id, playlist_id)


FILE_TYPES = {"mp3": 1, "m4a": 4, "mp4": 4, "aac": 4, "flac": 5, "wav": 0x0B, "aif": 0x0C, "aiff": 0x0C}
TRACK_FIXED = 0x5E  # bytes before the 21 string offsets


def track_row(t: dict) -> bytes:
    """t: id, sample_rate, file_size, bitrate, track_number, tempo (BPM x 100), duration (s), year,
    rating (0-5), color_id, file_type, artist_id, album_id, genre_id, key_id, composer_id,
    play_count, and the strings below."""
    strings = [
        "", "", "1", "1", "", "", "ON", "ON", "", "",  # isrc, lyricist, ?, ?, ?, message, publish info, autoload hot cues, ?, ?
        t["date_added"], "", "", "", t["analyze_path"], t["analyze_date"], t["comment"], t["title"], "",
        t["filename"], t["file_path"],
    ]
    fixed = struct.pack(
        "<HHIIIIIHHIIIIIIIIIIIIHHHHHHBBHH",
        0x24, 0, 0x000C0700,  # subtype, index_shift (set when packed), bitmask as rekordbox writes it
        t["sample_rate"], t["composer_id"], t["file_size"],
        0, 0, 0,  # unknowns that vary between rekordbox's own tracks
        t.get("artwork_id", 0), t["key_id"], 0, 0, 0,  # artwork, key, original artist, label, remixer
        t["bitrate"], t["track_number"], t["tempo"], t["genre_id"], t["album_id"], t["artist_id"], t["id"],
        0, t["play_count"], t["year"], 16, t["duration"],  # disc, plays, year, sample depth, seconds
        0x29, t["color_id"], t["rating"], t["file_type"], 3,
    )
    assert len(fixed) == TRACK_FIXED
    heap, offsets = b"", []
    for s in strings:
        offsets.append(TRACK_FIXED + 42 + len(heap))
        heap += string(s)
    return _pad4(fixed + struct.pack("<21H", *offsets) + heap)


# --- pages -------------------------------------------------------------------------------------

def _index_size(n: int) -> int:
    return 2 * n + 4 * ((n + 15) // 16) if n else 0


def _split(rows: list[bytes]) -> list[list[bytes]]:
    """Rows into pages, in order, each page's heap plus row index fitting in the page."""
    pages, cur, used = [], [], 0
    for r in rows:
        if len(r) + _index_size(1) > PAGE - HEAP:
            raise ValueError(f"a row of {len(r)} bytes can't fit in a page")
        if cur and HEAP + used + len(r) + _index_size(len(cur) + 1) > PAGE:
            pages.append(cur)
            cur, used = [], 0
        cur.append(r)
        used += len(r)
    if cur:
        pages.append(cur)
    return pages


def _data_page(index: int, table: int, next_page: int, seq: int, rows: list[bytes], shifted: bool) -> bytes:
    page = bytearray(PAGE)
    heap, offsets = bytearray(), []
    for i, r in enumerate(rows):
        if shifted:
            r = r[:2] + struct.pack("<H", i * 0x20) + r[4:]
        offsets.append(len(heap))
        heap += r
    n = len(rows)
    struct.pack_into("<IIIIII", page, 0, 0, index, table, next_page, seq, 0)
    page[0x18:0x1B] = (n | n << 13).to_bytes(3, "little")  # offsets ever allocated, rows present
    page[0x1B] = 0x24
    struct.pack_into("<HHHHHH", page, 0x1C, PAGE - HEAP - len(heap) - _index_size(n), len(heap), n, 0, 0, 0)
    page[HEAP:HEAP + len(heap)] = heap
    for g in range((n + 15) // 16):
        base = PAGE - g * 0x24
        in_group = min(16, n - 16 * g)
        flags = (1 << in_group) - 1
        struct.pack_into("<HH", page, base - 4, flags, flags)  # present, touched by the last transaction
        for k in range(in_group):
            struct.pack_into("<H", page, base - 6 - 2 * k, offsets[16 * g + k])
    return bytes(page)


def _index_page(index: int, table: int, next_page: int, first_data: int | None) -> bytes:
    page = bytearray(PAGE)
    struct.pack_into("<IIIIII", page, 0, 0, index, table, next_page, 1, 0)
    page[0x1B] = 0x64
    struct.pack_into("<HHHHIIIIHH", page, 0x20, 0x1FFF, 0x1FFF, INDEX_ENTRIES, 0, index,
                     0x03FFFFFF if first_data is None else first_data, 0x03FFFFFF, 0, 0, 0x1FFF)
    struct.pack_into(f"<{INDEX_ENTRIES}I", page, 0x3C, *[EMPTY_INDEX_ENTRY] * INDEX_ENTRIES)
    return bytes(page)


def build(tables: dict[int, list[bytes]], n_tables: int = N_TABLES) -> bytes:
    """The whole file from {table type: rows}; tables 0 to n_tables - 1, missing ones empty.
    export.pdb has 20 tables, exportExt.pdb 9."""
    split = {t: _split(tables.get(t, [])) for t in range(n_tables)}
    pages: dict[int, bytes] = {}
    next_free = 1 + 2 * n_tables
    chains = {}
    for t in range(n_tables):
        chain = [2 + 2 * t] if split[t] else []
        for _ in split[t][1:]:
            chain.append(next_free)
            next_free += 1
        chains[t] = chain
    # empty_candidate: a fresh page past the end for each table with data; the reserved page otherwise
    empty_c = {}
    for t in range(n_tables):
        if chains[t]:
            empty_c[t] = next_free
            next_free += 1
        else:
            empty_c[t] = 2 + 2 * t
    seq = 2
    pointers = []
    for t in range(n_tables):
        idx, chain = 1 + 2 * t, chains[t]
        pages[idx] = _index_page(idx, t, chain[0] if chain else empty_c[t], chain[0] if chain else None)
        for i, (p, rows) in enumerate(zip(chain, split[t])):
            nxt = chain[i + 1] if i + 1 < len(chain) else empty_c[t]
            pages[p] = _data_page(p, t, nxt, seq, rows, t in SHIFTED and n_tables == N_TABLES)
            seq += 1
        pointers.append((t, empty_c[t], idx, chain[-1] if chain else idx))
    header = bytearray(PAGE)
    struct.pack_into("<IIIIIII", header, 0, 0, PAGE, n_tables, next_free, 1, seq, 0)
    for i, ptr in enumerate(pointers):
        struct.pack_into("<IIII", header, 0x1C + 16 * i, *ptr)
    pages[0] = bytes(header)
    last = max(pages)
    return b"".join(pages.get(i, bytes(PAGE)) for i in range(last + 1))


def standard_tables() -> dict[int, list[bytes]]:
    return {t: list(rows) for t, rows in STANDARD.items()}
