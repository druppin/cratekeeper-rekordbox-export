"""Mixxx library -> rekordbox.xml (rekordbox's documented import format:
https://cdn.rekordbox.com/files/20200410160904/xml_format_list.pdf).

Reads through a mixxx-harness connection only; never writes the Mixxx database.
Mapping knowledge (cue units, MP3 grid offsets, colours, ratings) is ported from
mixxx-utils' mixxx_to_rekordbox.py, which was checked against rekordbox and CDJs.
"""
import bisect
import collections
import datetime
import logging
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import NamedTuple
from urllib.parse import quote

from cratekeeper_rekordbox_export import mp3

log = logging.getLogger("cratekeeper_rekordbox_export")

# Mixxx cue types (mixxx::CueType). Seen in a real 2.5.6 library: 1, 2, 4, 6, 7, 8.
HOT_CUE, MAIN_CUE, LOOP, INTRO, OUTRO = 1, 2, 4, 6, 7
# Cue positions are samples of Mixxx's stereo engine, whatever the file's channel count.
ENGINE_CHANNELS = 2
# Formats rekordbox and CDJs play (mixxx-utils dropped ogg and opus).
PLAYABLE = {"mp3", "m4a", "mp4", "aac", "wav", "aif", "aiff", "flac"}
RATING = {0: 0, 1: 51, 2: 102, 3: 153, 4: 204, 5: 255}
TRACK_COLOURS = [0xFF0000, 0xFFA500, 0xFFFF00, 0x00FF00, 0x25FDE9, 0x0000FF, 0x660099, 0xFF007F]


# --- Mixxx beats blob (protobuf, mixxx-utils' beats.proto) ---------------------------------

def _fields(buf: bytes):
    """(field number, value) pairs of a protobuf message; enough of the format for beats.proto."""
    i = 0
    while i < len(buf):
        key, i = _varint(buf, i)
        num, wire = key >> 3, key & 7
        if wire == 0:
            val, i = _varint(buf, i)
        elif wire == 1:
            val, i = buf[i:i + 8], i + 8
        elif wire == 2:
            n, i = _varint(buf, i)
            val, i = buf[i:i + n], i + n
        elif wire == 5:
            val, i = buf[i:i + 4], i + 4
        else:
            raise ValueError(f"protobuf wire type {wire}")
        yield num, val


def _varint(buf: bytes, i: int) -> tuple[int, int]:
    val = shift = 0
    while True:
        b = buf[i]
        i += 1
        val |= (b & 0x7F) << shift
        shift += 7
        if not b & 0x80:
            return (val - (1 << 64) if val >= 1 << 63 else val), i  # negative int32s are 10-byte varints


def beat_frames(beats: bytes, version: str) -> list[int]:
    """Frames of the grid's beats. BeatGrid-2.0 (constant tempo): only the first, field 2 (Beat) field 1.
    BeatMap-1.0 (variable tempo): every enabled beat, repeated field 1 (Beat: 1 frame, 2 enabled)."""
    beat_field = {"BeatGrid-2.0": 2, "BeatMap-1.0": 1}.get(version)
    out = []
    for num, val in _fields(beats or b""):
        if num == beat_field:
            beat = dict(_fields(val))
            if beat.get(2, 1):
                out.append(beat.get(1, 0))
            if version == "BeatGrid-2.0":
                break
    return out


def grid(frames: list[int], bpm: float, samplerate: int, offset_s: float, duration: float) -> list[tuple[float, int, float]]:
    """Every beat inside the track as (seconds, beat in the bar 1-4, local BPM); at least the first one.
    One frame: a constant grid at `bpm`. Several (a BeatMap): Mixxx's own beats, each with the tempo to
    the next. The first beat is taken as the downbeat (Mixxx stores none); align_bars() moves it."""
    if len(frames) == 1:
        step, first = 60 / bpm, frames[0] / samplerate + offset_s
        count = max(1, int((duration - first) / step) + 2)
        beats = [(first + k * step, bpm) for k in range(count)]
    else:
        secs = [f / samplerate + offset_s for f in frames]
        tempos = [60 / (b - a) if b > a else bpm for a, b in zip(secs, secs[1:])]
        beats = list(zip(secs, tempos + tempos[-1:]))
    out = [(sec, i % 4 + 1, t) for i, (sec, t) in enumerate(beats) if sec >= 0]
    return [b for b in out if b[0] < duration] or out[:1]


def align_bars(beats: list[tuple[float, int, float]], marks) -> list[tuple[float, int, float]]:
    """Renumber the bar so your cues fall on beat 1: Mixxx stores no downbeat, and cues almost always sit
    on one. Hot cues vote (cue A breaks a tie); with none on the grid, memory cues. Only cues within a
    quarter beat of a grid line count; with none, the grid is left as it is."""
    secs = [b[0] for b in beats]
    for group in ([m for m in sorted(marks, key=lambda m: m.num) if m.num >= 0], [m for m in marks if m.num < 0]):
        votes = collections.Counter()
        for m in group:
            i = bisect.bisect_left(secs, m.start)
            i = min((k for k in (i - 1, i) if 0 <= k < len(secs)), key=lambda k: abs(secs[k] - m.start), default=None)
            if i is not None and abs(secs[i] - m.start) <= 15 / beats[i][2]:  # a quarter beat
                votes[beats[i][1]] += 1
        if votes:
            shift = votes.most_common(1)[0][0] - 1  # ties: the first cue counted, i.e. the lowest hot cue
            return [(s, (n - 1 - shift) % 4 + 1, bpm) for s, n, bpm in beats]
    return beats


# --- the export ------------------------------------------------------------------------------

def crate_tracks(con, names) -> set[int]:
    """Library ids in any of these crates; names that no longer exist are ignored."""
    names = list(names)
    return {r[0] for r in con.execute(
        f"SELECT ct.track_id FROM crate_tracks ct JOIN crates c ON c.id = ct.crate_id "
        f"WHERE c.name IN ({','.join('?' * len(names))})", names)} if names else set()


def selected_tracks(con, crates=(), playlists=()) -> set[int] | None:
    """Library ids in the named crates/playlists, or None for 'everything'."""
    if not crates and not playlists:
        return None
    ids = set()
    for name in crates:
        rows = con.execute("SELECT ct.track_id FROM crate_tracks ct JOIN crates c ON c.id = ct.crate_id "
                           "WHERE c.name = ?", (name,)).fetchall()
        if not rows and not con.execute("SELECT 1 FROM crates WHERE name = ?", (name,)).fetchone():
            raise ValueError(f"no crate named {name!r}")
        ids |= {r[0] for r in rows}
    for name in playlists:
        rows = con.execute("SELECT pt.track_id FROM PlaylistTracks pt JOIN Playlists p ON p.id = pt.playlist_id "
                           "WHERE p.name = ? AND p.hidden = 0", (name,)).fetchall()
        if not rows and not con.execute("SELECT 1 FROM Playlists WHERE name = ? AND hidden = 0", (name,)).fetchone():
            raise ValueError(f"no playlist named {name!r}")
        ids |= {r[0] for r in rows}
    return ids


def map_path(path: str, maps: list[tuple[str, str]]) -> str | None:
    """The path rekordbox should see. With maps, a path under none of them is None (skipped)."""
    if not maps:
        return path
    for src, dst in maps:
        src = src.rstrip("/") + "/"
        if path.startswith(src):
            return dst.replace("\\", "/").rstrip("/") + "/" + path[len(src):]
    return None


def location_url(path: str) -> str:
    """rekordbox's form: file://localhost/home/x.mp3 or file://localhost/D:/Music/x.mp3"""
    return "file://localhost" + quote(path if path.startswith("/") else "/" + path, safe="/:")


def nearest_colour(rgb: int | None) -> str | None:
    if rgb is None:
        return None
    r, g, b = rgb >> 16 & 255, rgb >> 8 & 255, rgb & 255
    best = min(TRACK_COLOURS, key=lambda c: ((c >> 16) - r) ** 2 + ((c >> 8 & 255) - g) ** 2 + ((c & 255) - b) ** 2)
    return f"0x{best:06X}"


def _el(tag: str, **attrs) -> ET.Element:
    return ET.Element(tag, {k: str(v) for k, v in attrs.items() if v not in (None, "")})


class Mark(NamedTuple):
    num: int  # -1 memory cue, 0-7 hot cue A-H
    loop: bool
    start: float  # seconds, rekordbox's timeline
    end: float | None
    label: str
    rgb: int  # 0xRRGGBB


def _marks(cues, samplerate: int, offset_s: float) -> list[Mark]:
    """Hot cues become a hot cue and a memory cue (CDJs without pads still see them, as mixxx-utils
    did); loops keep their pad if they have one; the main cue becomes a memory cue."""
    out = []
    for c in cues:
        start = c["position"] / (ENGINE_CHANNELS * samplerate) + offset_s
        if start < 0:  # rekordbox rejects negative positions (mixxx-utils)
            continue
        loop = c["type"] == LOOP and c["length"] > 0
        end = start + c["length"] / (ENGINE_CHANNELS * samplerate) if loop else None
        if c["type"] in (HOT_CUE, LOOP) and 0 <= c["hotcue"] <= 7:  # rekordbox has pads A-H
            out.append(Mark(c["hotcue"], loop, start, end, c["label"], c["color"] & 0xFFFFFF))
        if c["type"] in (HOT_CUE, MAIN_CUE, LOOP) and (c["type"] != LOOP or loop):
            out.append(Mark(-1, loop, start, end, c["label"], 0))
    return out


KEY_NOTATIONS = ("mixxx", "camelot", "openkey", "classic")
_CLASSIC = "C Db D Eb E F F# G Ab A Bb B Cm C#m Dm Ebm Em Fm F#m Gm G#m Am Bbm Bm".split()


def key_name(key_id, stored: str | None, notation: str = "mixxx") -> str | None:
    """A track's key in the chosen notation, from Mixxx's key_id (1-12 C..B major, 13-24 C..B minor);
    "mixxx" (or no key_id) keeps the text Mixxx stored, in whatever notation it was set to then."""
    if notation == "mixxx" or not key_id or not 1 <= key_id <= 24:
        return stored
    minor, pitch = divmod(key_id - 1, 12)
    camelot = (7 * (pitch + 3 * minor) + 7) % 12 + 1  # circle of fifths; a minor key sits on its relative major
    letter = "AB"[not minor]
    return {"camelot": f"{camelot}{letter}", "openkey": f"{(camelot + 4) % 12 + 1}{'md'[not minor]}",
            "classic": _CLASSIC[key_id - 1]}[notation]


def collect(con, maps=(), crates=(), playlists=(), mp3_decoder: str = "MAD",
            key_notation: str = "mixxx", exclude_crates=()) -> tuple[list[dict], int]:
    """The tracks to export as dicts: the library row's columns, plus `path` (as rekordbox should see
    it), `source` (the file here), `offset_s` (Mixxx's timeline -> rekordbox's), `beats` (grid()) and
    `marks`, `intro_end` and `outro_start` (s or None). Also how many were skipped."""
    wanted = selected_tracks(con, crates, playlists)
    unwanted = crate_tracks(con, exclude_crates)
    if unwanted:
        log.info("leaving out %d tracks in %s", len(unwanted), ", ".join(exclude_crates))
    rows = con.execute("""SELECT l.*, t.location AS source, t.filesize FROM library l
                          JOIN track_locations t ON t.id = l.location
                          WHERE l.mixxx_deleted = 0 AND t.fs_deleted = 0 ORDER BY l.id""").fetchall()
    cues: dict[int, list] = {}
    for c in con.execute("SELECT track_id, type, position, length, hotcue, label, color FROM cues "
                         "WHERE position >= 0 ORDER BY track_id, hotcue, position"):
        cues.setdefault(c["track_id"], []).append(c)
    out, skipped = [], 0
    for r in rows:
        if (wanted is not None and r["id"] not in wanted) or r["id"] in unwanted:
            continue
        path = map_path(r["source"], list(maps))
        if (r["filetype"] or "").lower() not in PLAYABLE or path is None or not r["samplerate"]:
            log.warning("skipped %s: %s", r["source"], "outside every --map" if path is None else
                        "no sample rate (not analysed)" if not r["samplerate"] else f"{r['filetype']} won't play on CDJs")
            skipped += 1
            continue
        t = dict(r)
        t["key"] = key_name(r["key_id"], r["key"], key_notation)
        offset_s = t["offset_s"] = mp3.offset_ms(r["source"], mp3_decoder) / 1000
        t["path"] = path
        frames = beat_frames(r["beats"], r["beats_version"]) if r["bpm"] else []
        t["beats"] = grid(frames, r["bpm"], r["samplerate"], offset_s, r["duration"] or 0) if frames else []
        t["marks"] = _marks(cues.get(r["id"], []), r["samplerate"], offset_s)
        t["beats"] = align_bars(t["beats"], t["marks"])
        # Mixxx's intro (start + length) and outro markers, in seconds, for phrase analysis
        sec = lambda pos: pos / (ENGINE_CHANNELS * r["samplerate"]) + offset_s
        t["intro_end"] = next((sec(c["position"] + c["length"]) for c in cues.get(r["id"], [])
                               if c["type"] == INTRO and c["length"] > 0), None)
        t["outro_start"] = next((sec(c["position"]) for c in cues.get(r["id"], []) if c["type"] == OUTRO), None)
        out.append(t)
    return out, skipped


def lists(con, exported: set[int], crates=(), playlists=(),
          exclude_crates=()) -> list[tuple[str, list[tuple[str, list[int]]]]]:
    """[(folder, [(list name, track ids in order)])]: Mixxx playlists and crates, only exported tracks.
    With a selection, only the named lists; never the excluded crates."""
    out = []
    for title, found, names in (("Mixxx playlists", _playlists(con), playlists), ("Mixxx crates", _crates(con), crates)):
        if crates or playlists:
            found = [(n, ids) for n, ids in found if n in names]
        found = [(n, ids) for n, ids in found if n not in exclude_crates]
        out.append((title, [(n, [i for i in ids if i in exported]) for n, ids in found]))
    return out


def build(con, maps=(), crates=(), playlists=(), mp3_decoder: str = "MAD",
          key_notation: str = "mixxx", exclude_crates=()) -> tuple[ET.ElementTree, dict]:
    """The rekordbox.xml tree and counts {'tracks', 'skipped', 'playlists'}."""
    tracks, skipped = collect(con, maps, crates, playlists, mp3_decoder, key_notation, exclude_crates)
    collection = _el("COLLECTION", Entries=len(tracks))
    for r in tracks:
        track = _el("TRACK", TrackID=r["id"], Name=r["title"], Artist=r["artist"], Composer=r["composer"],
                    Album=r["album"], Grouping=r["grouping"], Genre=r["genre"], Size=r["filesize"],
                    TotalTime=round(r["duration"] or 0),  # needed for cues to work (mixxx-utils)
                    TrackNumber=r["tracknumber"], Year=r["year"], AverageBpm=f"{r['bpm']:.2f}" if r["bpm"] else None,
                    DateAdded=(r["datetime_added"] or "")[:10], BitRate=r["bitrate"], SampleRate=r["samplerate"],
                    Comment=r["comment"], PlayCount=r["timesplayed"], Rating=RATING.get(r["rating"] or 0, 0),
                    Location=location_url(r["path"]), Tonality=r["key"], Colour=nearest_colour(r["color"]))
        last = None
        for sec, n, bpm in r["beats"]:  # a TEMPO where the tempo changes; constant grids get one
            if last is None or round(bpm, 2) != last:
                track.append(_el("TEMPO", Inizio=f"{sec:.3f}", Bpm=f"{bpm:.2f}", Metro="4/4", Battito=n))
                last = round(bpm, 2)
        for m in r["marks"]:
            hot = m.num >= 0
            track.append(_el("POSITION_MARK", Name=m.label, Type=4 if m.loop else 0, Start=f"{m.start:.3f}",
                             End=f"{m.end:.3f}" if m.loop else None, Num=m.num,
                             Red=m.rgb >> 16 if hot else None, Green=m.rgb >> 8 & 255 if hot else None,
                             Blue=m.rgb & 255 if hot else None))
        collection.append(track)

    folders = []
    for title, found in lists(con, {t["id"] for t in tracks}, crates, playlists, exclude_crates):
        folder = _el("NODE", Type=0, Name=title, Count=len(found))
        for name, ids in found:
            node = _el("NODE", Type=1, Name=name, KeyType=0, Entries=len(ids))
            node.extend(_el("TRACK", Key=i) for i in ids)
            folder.append(node)
        folders.append(folder)
    root = _el("DJ_PLAYLISTS", Version="1.0.0")
    root.append(_el("PRODUCT", Name="cratekeeper-rekordbox-export", Version="0.1.0", Company="cratekeeper"))
    root.append(collection)
    playlists_el = _el("PLAYLISTS")
    top = _el("NODE", Type=0, Name="ROOT", Count=len(folders))
    top.extend(folders)
    playlists_el.append(top)
    root.append(playlists_el)
    tree = ET.ElementTree(root)
    ET.indent(tree)
    return tree, {"tracks": len(tracks), "skipped": skipped, "playlists": sum(len(f) for f in folders)}


def _playlists(con) -> list[tuple[str, list[int]]]:
    """Visible playlists in Mixxx's order (hidden 1 = Auto DJ, 2 = history: left out)."""
    pls = con.execute("SELECT id, name FROM Playlists WHERE hidden = 0 ORDER BY position, name").fetchall()
    return [(p["name"], [r[0] for r in con.execute(
        "SELECT track_id FROM PlaylistTracks WHERE playlist_id = ? ORDER BY position", (p["id"],))]) for p in pls]


def mod_crates() -> set[str]:
    """Crates installed harness mods write themselves (suggest-next's suggestions, cue-guess's review
    crate): working lists that change as you play, left out of exports."""
    try:
        from mixxx_harness import mods
        return set().union(*(m.owns.crates for m in mods.load()[0]))
    except Exception as e:  # a broken mod mustn't stop the export
        log.warning("couldn't list the mods' crates (%s); exporting them all", e)
        return set()


def _crates(con) -> list[tuple[str, list[int]]]:
    skip = mod_crates()
    crates = [c for c in con.execute("SELECT id, name FROM crates WHERE show = 1 ORDER BY name COLLATE NOCASE")
              if c["name"] not in skip]
    return [(c["name"], [r[0] for r in con.execute(
        "SELECT track_id FROM crate_tracks WHERE crate_id = ? ORDER BY track_id", (c["id"],))]) for c in crates]


def write(con, out: str | Path, **kw) -> dict:
    tree, counts = build(con, **kw)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    tree.write(tmp, encoding="utf-8", xml_declaration=True)
    tmp.replace(out)  # rekordbox never sees a half-written file
    log.info("%s: %s at %s", out, counts, datetime.datetime.now().isoformat(timespec="seconds"))
    return counts
