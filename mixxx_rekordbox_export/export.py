"""Mixxx library -> rekordbox.xml (rekordbox's documented import format:
https://cdn.rekordbox.com/files/20200410160904/xml_format_list.pdf).

Reads through a mixxx-harness connection only; never writes the Mixxx database.
Mapping knowledge (cue units, MP3 grid offsets, colours, ratings) is ported from
mixxx-utils' mixxx_to_rekordbox.py, which was checked against rekordbox and CDJs.
"""
import datetime
import logging
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import quote

from mixxx_rekordbox_export import mp3

log = logging.getLogger("mixxx_rekordbox_export")

# Mixxx cue types (mixxx::CueType). Seen in a real 2.5.6 library: 1, 2, 4, 6, 7, 8.
HOT_CUE, MAIN_CUE, LOOP = 1, 2, 4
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


def first_beat_frame(beats: bytes, version: str) -> int | None:
    """Frame of the first beat. BeatGrid-2.0: field 2 (Beat) field 1; BeatMap-1.0: first field 1."""
    beat_field = {"BeatGrid-2.0": 2, "BeatMap-1.0": 1}.get(version)
    for num, val in _fields(beats or b""):
        if num == beat_field:
            return dict(_fields(val)).get(1, 0)
    return None


# --- the export ------------------------------------------------------------------------------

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


def _marks(cues, samplerate: int, offset_s: float) -> list[ET.Element]:
    """Hot cues become a hot cue and a memory cue (CDJs without pads still see them, as mixxx-utils
    did); loops keep their pad if they have one; the main cue becomes a memory cue."""
    out = []
    for c in cues:
        start = c["position"] / (ENGINE_CHANNELS * samplerate) + offset_s
        if start < 0:  # rekordbox rejects negative positions (mixxx-utils)
            continue
        loop = c["type"] == LOOP and c["length"] > 0
        end = start + c["length"] / (ENGINE_CHANNELS * samplerate) if loop else None
        common = dict(Name=c["label"], Type=4 if loop else 0, Start=f"{start:.3f}",
                      End=f"{end:.3f}" if loop else None)
        if c["type"] in (HOT_CUE, LOOP) and 0 <= c["hotcue"] <= 7:  # rekordbox has pads A-H
            col = c["color"] & 0xFFFFFF
            out.append(_el("POSITION_MARK", **common, Num=c["hotcue"],
                           Red=col >> 16, Green=col >> 8 & 255, Blue=col & 255))
        if c["type"] in (HOT_CUE, MAIN_CUE, LOOP) and (c["type"] != LOOP or loop):
            out.append(_el("POSITION_MARK", **common, Num=-1))
    return out


def build(con, maps=(), crates=(), playlists=(), mp3_decoder: str = "MAD") -> tuple[ET.ElementTree, dict]:
    """The rekordbox.xml tree and counts {'tracks', 'skipped', 'playlists'}."""
    wanted = selected_tracks(con, crates, playlists)
    rows = con.execute("""SELECT l.*, t.location AS path, t.filesize FROM library l
                          JOIN track_locations t ON t.id = l.location
                          WHERE l.mixxx_deleted = 0 AND t.fs_deleted = 0 ORDER BY l.id""").fetchall()
    cues: dict[int, list] = {}
    for c in con.execute("SELECT track_id, type, position, length, hotcue, label, color FROM cues "
                         "WHERE position >= 0 ORDER BY track_id, hotcue, position"):
        cues.setdefault(c["track_id"], []).append(c)

    collection, exported, skipped = _el("COLLECTION"), set(), 0
    for r in rows:
        if wanted is not None and r["id"] not in wanted:
            continue
        path = map_path(r["path"], list(maps))
        if (r["filetype"] or "").lower() not in PLAYABLE or path is None or not r["samplerate"]:
            log.warning("skipped %s: %s", r["path"], "outside every --map" if path is None else
                        "no sample rate (not analysed)" if not r["samplerate"] else f"{r['filetype']} won't play on CDJs")
            skipped += 1
            continue
        offset_s = mp3.offset_ms(r["path"], mp3_decoder) / 1000
        added = (r["datetime_added"] or "")[:10]
        track = _el("TRACK", TrackID=r["id"], Name=r["title"], Artist=r["artist"], Composer=r["composer"],
                    Album=r["album"], Grouping=r["grouping"], Genre=r["genre"], Size=r["filesize"],
                    TotalTime=round(r["duration"] or 0),  # needed for cues to work (mixxx-utils)
                    TrackNumber=r["tracknumber"], Year=r["year"], AverageBpm=f"{r['bpm']:.2f}" if r["bpm"] else None,
                    DateAdded=added, BitRate=r["bitrate"], SampleRate=r["samplerate"], Comment=r["comment"],
                    PlayCount=r["timesplayed"], Rating=RATING.get(r["rating"] or 0, 0),
                    Location=location_url(path), Tonality=r["key"], Colour=nearest_colour(r["color"]))
        frame = first_beat_frame(r["beats"], r["beats_version"]) if r["bpm"] else None
        if frame is not None:
            if r["beats_version"] != "BeatGrid-2.0":
                # shortcut: a BeatMap (variable tempo) is exported as a constant grid at its average BPM;
                # emit one TEMPO per tempo change if those tracks drift on the CDJ.
                log.warning("variable-tempo grid exported as constant: %s", r["path"])
            beat, inizio, battito = 60 / r["bpm"], frame / r["samplerate"] + offset_s, 1
            while inizio < 0:  # a grid that starts before 0 s: begin at the first beat inside the track
                inizio, battito = inizio + beat, battito % 4 + 1
            track.append(_el("TEMPO", Inizio=f"{inizio:.3f}", Bpm=f"{r['bpm']:.2f}", Metro="4/4", Battito=battito))
        track.extend(_marks(cues.get(r["id"], []), r["samplerate"], offset_s))
        collection.append(track)
        exported.add(r["id"])
    collection.set("Entries", str(len(exported)))

    folders = []
    for title, lists in (("Mixxx playlists", _playlists(con)), ("Mixxx crates", _crates(con))):
        if wanted is not None:  # with a selection, only the named lists
            lists = [(n, ids) for n, ids in lists if n in (playlists if title == "Mixxx playlists" else crates)]
        folder = _el("NODE", Type=0, Name=title, Count=len(lists))
        for name, ids in lists:
            ids = [i for i in ids if i in exported]
            node = _el("NODE", Type=1, Name=name, KeyType=0, Entries=len(ids))
            node.extend(_el("TRACK", Key=i) for i in ids)
            folder.append(node)
        folders.append(folder)
    root = _el("DJ_PLAYLISTS", Version="1.0.0")
    root.append(_el("PRODUCT", Name="mixxx-rekordbox-export", Version="0.1.0", Company="mixxx-harness"))
    root.append(collection)
    playlists_el = _el("PLAYLISTS")
    top = _el("NODE", Type=0, Name="ROOT", Count=len(folders))
    top.extend(folders)
    playlists_el.append(top)
    root.append(playlists_el)
    tree = ET.ElementTree(root)
    ET.indent(tree)
    return tree, {"tracks": len(exported), "skipped": skipped,
                  "playlists": sum(len(f) for f in folders)}


def _playlists(con) -> list[tuple[str, list[int]]]:
    """Visible playlists in Mixxx's order (hidden 1 = Auto DJ, 2 = history: left out)."""
    pls = con.execute("SELECT id, name FROM Playlists WHERE hidden = 0 ORDER BY position, name").fetchall()
    return [(p["name"], [r[0] for r in con.execute(
        "SELECT track_id FROM PlaylistTracks WHERE playlist_id = ? ORDER BY position", (p["id"],))]) for p in pls]


def _crates(con) -> list[tuple[str, list[int]]]:
    crates = con.execute("SELECT id, name FROM crates WHERE show = 1 ORDER BY name COLLATE NOCASE").fetchall()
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
