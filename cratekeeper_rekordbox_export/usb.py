"""Write a Pioneer DJ USB stick straight from Mixxx: audio under /Contents, per track an ANLZ pair
(beat grid, cues, seek index, waveforms) under /PIONEER/USBANLZ, cover art under /PIONEER/Artwork,
/PIONEER/rekordbox/export.pdb, and exportExt.pdb with your crates as My Tags. No rekordbox needed.

Re-running updates the stick: audio already there (same size) isn't copied again, and its waveforms
are reused rather than decoded again; both databases are rewritten whole. Files from tracks no
longer exported are left in place. Waveforms and art need the ffmpeg command; without it they're
skipped with a warning.
"""
import datetime
import hashlib
import logging
import os
import re
import shutil
import zlib
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from cratekeeper_rekordbox_export import anlz, audio, export, mp3, pdb, phrases
from cratekeeper_rekordbox_export.standard_rows import DATE_AT, EXT_TABLE_7, EXT_TAGS, HISTORY

log = logging.getLogger("cratekeeper_rekordbox_export")
# rekordbox's colour ids: 1 pink, 2 red, 3 orange, 4 yellow, 5 green, 6 aqua, 7 blue, 8 purple
COLOUR_IDS = dict(zip(export.TRACK_COLOURS, [2, 3, 4, 5, 6, 7, 8, 1]))
_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')  # not allowed in FAT32/exFAT names
CRATE_CATEGORY = 4  # rekordbox's fourth My Tag category ("Untitled Column") becomes "Mixxx crates"
WAVE_TAGS = ((b"PWAV", b"PWV2"), (b"PWV3", b"PWV5", b"PWV4"))  # in the .DAT, in the .EXT


def _safe(name: str | None, fallback: str) -> str:
    name = _BAD.sub("_", (name or "").strip()).rstrip(". ")[:120]
    return name or fallback


def _int(s) -> int:
    m = re.match(r"\d+", str(s or ""))
    return int(m.group()) if m else 0


def plan(tracks: list[dict]) -> dict[int, str]:
    """{track id: path on the stick}, unique, FAT-safe: /Contents/<artist>/<album>/<file>."""
    out, taken = {}, set()
    for t in tracks:
        src = Path(t["source"])
        folder = f"/Contents/{_safe(t['album_artist'] or t['artist'], 'UnknownArtist')}/{_safe(t['album'], 'UnknownAlbum')}"
        dest = f"{folder}/{_safe(src.stem, str(t['id']))}{src.suffix.lower()}"
        if dest.lower() in taken:  # FAT is case-insensitive
            dest = f"{folder}/{_safe(src.stem, '')}_{t['id']}{src.suffix.lower()}"
        taken.add(dest.lower())
        out[t["id"]] = dest
    return out


def analysis_paths(dest: dict[int, str]) -> dict[int, str]:
    """{track id: its ANLZ .DAT path}: the folder players compute from the audio path, numbered
    ANLZ0000, ANLZ0001, ... when two tracks land in the same one."""
    out, used = {}, {}
    for tid, path in dest.items():
        folder = anlz.folder(path)
        out[tid] = f"{folder}/ANLZ{used.get(folder, 0):04X}.DAT"
        used[folder] = used.get(folder, 0) + 1
    return out


def _same_size(src: str, dest: Path) -> bool:
    return dest.is_file() and dest.stat().st_size == os.path.getsize(src)


def _copy(src: str, dest: Path) -> bool:
    """Copy unless an identical-size file is there. True if copied."""
    if _same_size(src, dest):
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    shutil.copyfile(src, tmp)
    tmp.replace(dest)
    return True


def _art_source(t: dict) -> tuple[str, str] | None:
    """(identity, image source) for a track's cover in Mixxx: an image file beside it (type 2) or
    embedded in it (type 1). Identity is Mixxx's image digest, so shared covers are written once."""
    kind = t.get("coverart_type")
    if kind == 2 and t.get("coverart_location"):
        src = str(Path(t["source"]).parent / t["coverart_location"])
    elif kind == 1:
        src = t["source"]
    else:
        return None
    key = bytes(t["coverart_digest"]).hex() if t.get("coverart_digest") else f"{kind}:{src}:{t.get('coverart_hash')}"
    return key, src


def _artwork(stick: Path, tracks: list[dict], pool, use_ffmpeg: bool) -> dict[str, tuple[int, str]]:
    """Write each distinct cover once (skipping ones already there); {identity: (artwork id, path)}."""
    sources = {}
    for t in tracks:
        art = _art_source(t)
        if art and use_ffmpeg:
            sources.setdefault(art[0], art[1])

    def one(item):
        key, src = item
        path = f"/PIONEER/Artwork/00001/a{hashlib.sha1(key.encode()).hexdigest()[:12]}.jpg"
        small = stick / path[1:]
        large = small.with_name(small.stem + "_m.jpg")
        return key, path, (small.is_file() and large.is_file()) or audio.artwork(src, small, large)

    out = {}
    for key, path, ok in pool.map(one, sorted(sources.items())):
        if ok:
            out[key] = (len(out) + 1, path)
    return out


def _track_files(stick: Path, t: dict, dest: str, dat_path: str, copied: bool, use_ffmpeg: bool) -> bool:
    """Write a track's ANLZ .DAT and .EXT (with phrases when it has a waveform). Returns whether it has waveforms."""
    dat_file = stick / dat_path[1:]
    ext_file = dat_file.with_suffix(".EXT")
    waves = ([], [])
    if not copied and dat_file.is_file() and ext_file.is_file():  # same audio as last time: keep its waveforms
        old = anlz.read_tags(dat_file.read_bytes()), anlz.read_tags(ext_file.read_bytes())
        if all(tag in old[i] for i in (0, 1) for tag in WAVE_TAGS[i]):
            waves = tuple([old[i][tag] for tag in WAVE_TAGS[i]] for i in (0, 1))
    if not waves[0] and use_ffmpeg:
        levels = audio.levels(t["source"], mp3.offset_ms(t["source"], "FFmpeg"))
        if levels:
            waves = anlz.waveforms(levels)
        else:
            log.warning("no waveform, ffmpeg couldn't decode %s", t["source"])
    song_structure = None
    if waves[1]:  # phrases from the colour waveform (PWV5, after its 24-byte tag header)
        found, end = phrases.label(t["beats"], phrases.energy(waves[1][1][24:]), t["intro_end"], t["outro_start"])
        song_structure = phrases.tag(found, end) if found else None
    dat, ext = anlz.files(dest, t["beats"], t["marks"], mp3.seek_index(t["source"]), waves, song_structure)
    dat_file.parent.mkdir(parents=True, exist_ok=True)
    dat_file.write_bytes(dat)
    ext_file.write_bytes(ext)
    return bool(waves[0])


def tables(tracks: list[dict], dest: dict[int, str], analyze: dict[int, str],
           folders: list[tuple[str, list[tuple[str, list[int]]]]], today: str,
           artwork: dict[str, tuple[int, str]] | None = None) -> dict[int, list[bytes]]:
    """export.pdb's rows."""
    artwork = artwork or {}
    t_rows = pdb.standard_tables()
    names: dict[tuple, int] = {}

    def ref(kind: str, name: str | None, *extra) -> int:
        if not name:
            return 0
        key = (kind, name, *extra)
        if key not in names:
            names[key] = sum(1 for k in names if k[0] == kind) + 1
        return names[key]

    rows = []
    for t in tracks:
        artist = ref("artist", t["artist"])
        album_artist = ref("artist", t["album_artist"]) or artist
        colour = export.nearest_colour(t["color"])
        art = _art_source(t)
        rows.append(pdb.track_row({
            "id": t["id"], "sample_rate": t["samplerate"] or 0, "file_size": t["filesize"] or 0,
            "bitrate": t["bitrate"] or 0, "track_number": _int(t["tracknumber"]),
            "tempo": round((t["bpm"] or 0) * 100), "duration": round(t["duration"] or 0), "year": _int(t["year"]),
            "rating": t["rating"] or 0, "color_id": COLOUR_IDS[int(colour, 16)] if colour else 0,
            "file_type": pdb.FILE_TYPES[t["filetype"].lower()], "artist_id": artist,
            "album_id": ref("album", t["album"], album_artist), "genre_id": ref("genre", t["genre"]),
            "key_id": ref("key", t["key"]), "composer_id": ref("artist", t["composer"]),
            "artwork_id": artwork[art[0]][0] if art and art[0] in artwork else 0,
            "play_count": min(t["timesplayed"] or 0, 0xFFFF), "date_added": (t["datetime_added"] or today)[:10],
            "analyze_path": analyze[t["id"]], "analyze_date": today, "comment": t["comment"],
            "title": t["title"], "filename": dest[t["id"]].rsplit("/", 1)[1], "file_path": dest[t["id"]],
        }))
    t_rows[pdb.TRACKS] = rows
    by_kind = lambda kind: [(i, k) for k, i in names.items() if k[0] == kind]
    t_rows[pdb.ARTISTS] = [pdb.artist_row(i, k[1]) for i, k in by_kind("artist")]
    t_rows[pdb.ALBUMS] = [pdb.album_row(i, k[1], k[2]) for i, k in by_kind("album")]
    t_rows[pdb.GENRES] = [pdb.genre_row(i, k[1]) for i, k in by_kind("genre")]
    t_rows[pdb.KEYS] = [pdb.key_row(i, k[1]) for i, k in by_kind("key")]
    t_rows[pdb.ARTWORK] = [pdb.artwork_row(i, path) for i, path in sorted(artwork.values())]

    tree, entries, next_id = [], [], 1
    for order, (folder, lists) in enumerate(folders):
        folder_id, next_id = next_id, next_id + 1
        tree.append(pdb.playlist_tree_row(folder_id, 0, order, folder, True))
        for pos, (name, ids) in enumerate(lists):
            pl, next_id = next_id, next_id + 1
            tree.append(pdb.playlist_tree_row(pl, folder_id, pos, name, False))
            entries += [pdb.playlist_entry_row(i + 1, tid, pl) for i, tid in enumerate(ids)]
    t_rows[pdb.PLAYLIST_TREE], t_rows[pdb.PLAYLIST_ENTRIES] = tree, entries
    t_rows[pdb.HISTORY_TABLE] = [HISTORY[:DATE_AT + 1] + today.encode() + HISTORY[DATE_AT + 11:]]
    return t_rows


def ext_tables(crates: list[tuple[str, list[int]]]) -> dict[int, list[bytes]]:
    """exportExt.pdb's rows: rekordbox's default My Tags, with the fourth category holding one tag
    per crate, given to the crate's tracks."""
    tags = [t for t in EXT_TAGS if t[2] != CRATE_CATEGORY and t[0] != CRATE_CATEGORY]
    tags.append((0, CRATE_CATEGORY - 1, CRATE_CATEGORY, True, "Mixxx crates"))
    links = []
    for pos, (name, ids) in enumerate(crates):
        tag_id = zlib.crc32(f"mixxx crate {name}".encode()) | 0x10000000  # stable, clear of the small category ids
        tags.append((CRATE_CATEGORY, pos, tag_id, False, name[:100]))
        links += [pdb.tag_track_row(tid, tag_id) for tid in ids]
    return {pdb.EXT_TAGS: [pdb.tag_row(i, *t) for i, t in enumerate(tags)],
            pdb.EXT_TAG_TRACKS: links, 7: [EXT_TABLE_7]}


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(data)
    tmp.replace(path)


def write(con, stick: str | Path, crates=(), playlists=(), mp3_decoder: str = "MAD", dry_run: bool = False,
          workers: int | None = None, progress=None, key_notation: str = "mixxx",
          exclude_crates=()) -> dict:
    """progress(done, total), if given, is called after each step: copying each track, then analysing it."""
    stick = Path(stick)
    if not stick.is_dir():
        raise FileNotFoundError(f"{stick}: not a folder (is the stick mounted?)")
    tracks, skipped = export.collect(con, crates=crates, playlists=playlists, mp3_decoder=mp3_decoder,
                                     key_notation=key_notation, exclude_crates=exclude_crates)
    missing = [t for t in tracks if not os.path.isfile(t["source"])]
    for t in missing:
        log.warning("skipped, file missing: %s", t["source"])
    tracks = [t for t in tracks if os.path.isfile(t["source"])]
    dest = plan(tracks)
    to_copy = {t["id"] for t in tracks if not _same_size(t["source"], stick / dest[t["id"]][1:])}
    need = sum(os.path.getsize(t["source"]) for t in tracks if t["id"] in to_copy)
    counts = {"tracks": len(tracks), "skipped": skipped + len(missing), "to_copy": len(to_copy), "bytes": need}
    if dry_run:
        return counts
    if need > shutil.disk_usage(stick).free:
        raise ValueError(f"{need / 1e9:.1f} GB to copy, only {shutil.disk_usage(stick).free / 1e9:.1f} GB free on {stick}")
    use_ffmpeg = audio.available()
    if not use_ffmpeg:
        log.warning("ffmpeg not found: no waveforms or cover art")
    today = datetime.date.today().isoformat()
    analyze = analysis_paths(dest)
    step = progress or (lambda done, total: None)
    for n, t in enumerate(tracks, 1):  # audio first, one at a time: the stick is the bottleneck
        _copy(t["source"], stick / dest[t["id"]][1:])
        step(n, 2 * len(tracks))
    with ThreadPoolExecutor(workers or os.cpu_count()) as pool:
        artwork = _artwork(stick, tracks, pool, use_ffmpeg)
        jobs = [pool.submit(_track_files, stick, t, dest[t["id"]], analyze[t["id"]], t["id"] in to_copy, use_ffmpeg)
                for t in tracks]
        waves = 0
        for n, job in enumerate(jobs, 1):
            waves += job.result()
            step(len(tracks) + n, 2 * len(tracks))
            if n % 100 == 0:
                log.info("analysed %d/%d tracks", n, len(tracks))
    folders = export.lists(con, {t["id"] for t in tracks}, crates, playlists, exclude_crates)
    crate_lists = next((lists for title, lists in folders if title == "Mixxx crates"), [])
    # databases last, so a stick is never left pointing at files that aren't there yet
    _write_atomic(stick / "PIONEER/rekordbox/exportExt.pdb", pdb.build(ext_tables(crate_lists), pdb.EXT_N_TABLES))
    _write_atomic(stick / "PIONEER/rekordbox/export.pdb", pdb.build(tables(tracks, dest, analyze, folders, today, artwork)))
    counts.update(playlists=sum(len(lists) for _, lists in folders), artwork=len(artwork), waveforms=waves)
    return counts
