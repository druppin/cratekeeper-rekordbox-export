# cratekeeper-rekordbox-export

Export a Mixxx library to rekordbox (rekordbox.xml). It reads through
[mixxx-harness](https://github.com/druppin/mixxx-harness) (read-only, never writes Mixxx's DB).
Pure Python, no dependencies beyond the harness.

> **Known issue: the direct-to-USB stick export doesn't work** ([#2](https://github.com/druppin/cratekeeper-rekordbox-export/issues/2)). It is left out of
> releases and only shows in dev mode: set `MIXXX_REKORDBOX_DEV=1` to get the `usb` command and the
> dashboard's "USB stick (dev)" tab. Use the rekordbox.xml export.

```
uv sync
uv run python -m cratekeeper_rekordbox_export xml ~/rekordbox.xml [--map /home/me/Music=D:/Music] [--crate X] [--playlist Y]
MIXXX_REKORDBOX_DEV=1 uv run python -m cratekeeper_rekordbox_export usb /run/media/me/STICK [--dry-run] [--crate X] [--playlist Y]
```

- **usb** (dev mode only, broken): writes a stick a CDJ/XDJ reads, with no rekordbox involved: audio copied to
  `/Contents/<artist>/<album>/`; `PIONEER/rekordbox/export.pdb` (tracks, artists, albums, genres, keys,
  colours, ratings, cover art, your playlists and crates in "Mixxx playlists" / "Mixxx crates" folders);
  `exportExt.pdb` with each crate as a My Tag (category "Mixxx crates"); per track an ANLZ `.DAT` +
  `.EXT` (beatgrid, including Mixxx's variable-tempo beat maps; hot cues A-H with names and colours;
  memory cues; loops; the VBR seek index; blue and colour waveforms, preview and detail; phrases); and cover art
  at 80x80 and 240x240. Re-running only copies new audio and reuses waveforms already on the stick.
  Checks free space first; writes the databases last. Use a FAT32 or exFAT stick. Waveforms and art need
  the `ffmpeg` command (Mixxx depends on it); about 0.7 s a track the first time.
- **xml**: a `rekordbox.xml` for rekordbox to import, with the same data.
- **Harness mod** `rekordbox-export`: after Mixxx closes (`python -m mixxx_harness launch`) it
  rewrites `<state_dir>/rekordbox.xml`. Its dashboard tab (`python -m mixxx_harness dashboard`): tick
  playlists/crates (none = everything), then write the rekordbox.xml (in dev mode, or a stick).

![The dashboard tab: playlists, crates and crates to leave out, then where to write rekordbox.xml](docs/dashboard.png)

Keys: `--key-notation camelot|openkey|classic` rewrites them from Mixxx's key number (default `mixxx`: the
text as Mixxx stored it). Both outputs share one mapping (`export.collect`): Mixxx's cue positions and beatgrid, shifted by the
MP3/M4A decoder offsets from mixxx-utils' calibration (`--mp3-decoder`, default MAD).

## How the stick format was built (dev mode)

`pdb.py` and `anlz.py` follow Deep Symmetry's reverse-engineering (crate-digger's Kaitai specs and
analysis docs) and pyrekordbox's structs. Every constant those leave unexplained is copied from what
rekordbox itself writes, taken from real exports (fragmede/rekordbox-pdb test data, pyrekordbox test
data), and the page layout mimics rekordbox's. `standard_rows.py` holds the rows rekordbox puts in
every export (colours, columns, two unknown tables), byte for byte.

Where the format details come from, beyond those docs:
- ANLZ folders: players compute them from the audio path and ignore the one in export.pdb
  (cdj2000-emulator#53); the hash matches all 13 tracks of two real rekordbox exports.
- VBR seek index (PVBR): open-sustain/sustain#290's decoding of rekordbox's exports.
- Waveforms: bit layouts per Deep Symmetry; the levels are ours (ffmpeg band filters), scaled so the
  averages match a real rekordbox file. They look right, not identical to rekordbox's.
- My Tags: rekordbox's default categories and tags, copied from a real exportExt.pdb.
- Phrases (PSSI, what CDJ-3000s show and use for lighting): Mixxx has no phrase analysis, so
  `phrases.py` makes one: 16-beat blocks from the grid's first beat, labelled Intro / Up / Down / Chorus /
  Outro (rekordbox's "high" mood) by energy and bass from the colour waveform, with a rising block into a
  drop as Up, and your Mixxx intro/outro markers deciding Intro and Outro when set. It finds drops,
  builds and breakdowns; it doesn't do rekordbox's verse labels or fill-ins. Masked as rekordbox 6+
  writes it (mask checked against a real file).

**Not in the stick:** the CDJ-3000's 3-band waveforms (.2EX; it shows the colour waveform instead)
and FLAC seek indexes (PVB2; FLAC seeking worked without them on an XDJ-XZ,
per sustain#290). Mixxx stores no downbeat, so bar 1 is taken from your cues: the beat in the bar most of them sit on (cue A breaks a tie); tracks without cues on the grid start the bar on the grid's first beat.

Tests: `uv run python -m unittest discover tests` (throwaway DBs from mixxx-harness, never the real one).

## Status (2026-11-14)

- xml: run on the real library (1088 tracks, 66 lists, ~1 s); variable-tempo tracks get a TEMPO at each
  tempo change.
- usb: export.pdb (1088 tracks) and exportExt.pdb (46 crate tags, 1541 links) read back with
  crate-digger's Kaitai parser, every reference resolving. A real 14-track stick: covers linked, ANLZ
  cue and grid times match Mixxx's to the millisecond, waveform averages match rekordbox's, re-run
  leaves the ANLZ files byte-identical. Phrases drawn under a track's waveform line up with its drops
  and breakdowns.
- MP3 offsets match mixxx-utils' eyed3 version on all 1082 MP3s present.
- **usb doesn't work on real hardware yet**, so it is dev mode only (see the known issue above).

## License

Copyright (C) 2026 druppin. Free software under the GNU General Public License as published
by the Free Software Foundation, either version 2 of the License or (at your option) any
later version, like mixxx-harness and Mixxx. It comes with no warranty. The full text is in
`LICENSE`.
