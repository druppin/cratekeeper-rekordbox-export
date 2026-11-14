"""Write a Pioneer DJ USB stick straight from Mixxx: audio under /Contents, one ANLZ pair per track
under /PIONEER/USBANLZ, and /PIONEER/rekordbox/export.pdb. No rekordbox needed.

Re-running updates the stick: audio already there (same size) isn't copied again; export.pdb is
rewritten whole. Files from tracks no longer exported are left in place.
shortcut: no exportExt.pdb (My Tags) and no artwork; add them if a player asks for them.
"""
import datetime
import logging
import os
import re
import shutil
from pathlib import Path

from mixxx_rekordbox_export import anlz, export, pdb
from mixxx_rekordbox_export.standard_rows import DATE_AT, HISTORY

log = logging.getLogger("mixxx_rekordbox_export")
# rekordbox's colour ids: 1 pink, 2 red, 3 orange, 4 yellow, 5 green, 6 aqua, 7 blue, 8 purple
COLOUR_IDS = dict(zip(export.TRACK_COLOURS, [2, 3, 4, 5, 6, 7, 8, 1]))
_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f]')  # not allowed in FAT32/exFAT names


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


def _copy(src: str, dest: Path) -> bool:
    """Copy unless an identical-size file is there. True if copied."""
    if dest.is_file() and dest.stat().st_size == os.path.getsize(src):
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    shutil.copyfile(src, tmp)
    tmp.replace(dest)
    return True


def tables(tracks: list[dict], dest: dict[int, str], analyze: dict[int, str],
           folders: list[tuple[str, list[tuple[str, list[int]]]]], today: str) -> dict[int, list[bytes]]:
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
        rows.append(pdb.track_row({
            "id": t["id"], "sample_rate": t["samplerate"] or 0, "file_size": t["filesize"] or 0,
            "bitrate": t["bitrate"] or 0, "track_number": _int(t["tracknumber"]),
            "tempo": round((t["bpm"] or 0) * 100), "duration": round(t["duration"] or 0), "year": _int(t["year"]),
            "rating": t["rating"] or 0, "color_id": COLOUR_IDS[int(colour, 16)] if colour else 0,
            "file_type": pdb.FILE_TYPES[t["filetype"].lower()], "artist_id": artist,
            "album_id": ref("album", t["album"], album_artist), "genre_id": ref("genre", t["genre"]),
            "key_id": ref("key", t["key"]), "composer_id": ref("artist", t["composer"]),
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


def write(con, stick: str | Path, crates=(), playlists=(), mp3_decoder: str = "MAD", dry_run: bool = False) -> dict:
    stick = Path(stick)
    if not stick.is_dir():
        raise FileNotFoundError(f"{stick}: not a folder (is the stick mounted?)")
    tracks, skipped = export.collect(con, crates=crates, playlists=playlists, mp3_decoder=mp3_decoder)
    missing = [t for t in tracks if not os.path.isfile(t["source"])]
    for t in missing:
        log.warning("skipped, file missing: %s", t["source"])
    tracks = [t for t in tracks if os.path.isfile(t["source"])]
    dest = plan(tracks)
    to_copy = [t for t in tracks if not ((stick / dest[t["id"]][1:]).is_file()
                                         and (stick / dest[t["id"]][1:]).stat().st_size == os.path.getsize(t["source"]))]
    need = sum(os.path.getsize(t["source"]) for t in to_copy)
    counts = {"tracks": len(tracks), "skipped": skipped + len(missing), "to_copy": len(to_copy), "bytes": need}
    if dry_run:
        return counts
    if need > shutil.disk_usage(stick).free:
        raise ValueError(f"{need / 1e9:.1f} GB to copy, only {shutil.disk_usage(stick).free / 1e9:.1f} GB free on {stick}")
    today = datetime.date.today().isoformat()
    analyze = {}
    for n, t in enumerate(tracks, 1):
        _copy(t["source"], stick / dest[t["id"]][1:])
        grid = anlz.beats(t["grid"][0], t["grid"][1], t["bpm"], t["duration"] or 0) if t["grid"] else []
        dat, ext = anlz.files(dest[t["id"]], grid, t["marks"])
        analyze[t["id"]] = f"/PIONEER/USBANLZ/P{t['id'] >> 8 & 0xFFF:03X}/{t['id']:08X}/ANLZ0000.DAT"
        folder = stick / analyze[t["id"]][1:].rsplit("/", 1)[0]
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "ANLZ0000.DAT").write_bytes(dat)
        (folder / "ANLZ0000.EXT").write_bytes(ext)
        if n % 100 == 0:
            log.info("%d/%d tracks", n, len(tracks))
    folders = export.lists(con, {t["id"] for t in tracks}, crates, playlists)
    db = pdb.build(tables(tracks, dest, analyze, folders, today))
    out = stick / "PIONEER" / "rekordbox" / "export.pdb"
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name("export.pdb.part")
    tmp.write_bytes(db)
    tmp.replace(out)  # last, so a stick is never left pointing at files that aren't there yet
    counts["playlists"] = sum(len(lists) for _, lists in folders)
    return counts
