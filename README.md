# mixxx-rekordbox-export

Export a Mixxx library to rekordbox and straight to Pioneer DJ USB sticks. It reads through
[mixxx-harness](https://github.com/druppin/mixxx-harness) (read-only, never writes Mixxx's DB).
Pure Python, no dependencies beyond the harness.

```
uv sync
uv run python -m mixxx_rekordbox_export usb /run/media/me/STICK [--dry-run] [--crate X] [--playlist Y]
uv run python -m mixxx_rekordbox_export xml ~/rekordbox.xml [--map /home/me/Music=D:/Music] [--crate X] [--playlist Y]
```

- **usb**: writes a stick a CDJ/XDJ reads, with no rekordbox involved: audio copied to
  `/Contents/<artist>/<album>/`, `PIONEER/rekordbox/export.pdb` (tracks, artists, albums, genres, keys,
  colours, ratings, your playlists and crates in "Mixxx playlists" / "Mixxx crates" folders), and per
  track `PIONEER/USBANLZ/.../ANLZ0000.DAT` + `.EXT` (beatgrid, hot cues A-H with names and colours,
  memory cues, loops). Re-running only copies new audio. Checks free space first; writes `export.pdb`
  last. Use a FAT32 or exFAT stick.
- **xml**: a `rekordbox.xml` for rekordbox to import, with the same data.
- **Harness mod** `rekordbox-export`: after Mixxx closes (`python -m mixxx_harness launch`) it
  rewrites `<state_dir>/rekordbox.xml`.

Both outputs share one mapping (`export.collect`): Mixxx's cue positions and beatgrid, shifted by the
MP3/M4A decoder offsets from mixxx-utils' calibration (`--mp3-decoder`, default MAD).

## How the stick format was built

`pdb.py` and `anlz.py` follow Deep Symmetry's reverse-engineering (crate-digger's Kaitai specs and
analysis docs) and pyrekordbox's structs. Every constant those leave unexplained is copied from what
rekordbox itself writes, taken from real exports (fragmede/rekordbox-pdb test data, pyrekordbox test
data), and the page layout mimics rekordbox's. `standard_rows.py` holds the rows rekordbox puts in
every export (colours, columns, two unknown tables), byte for byte.

**Not in the stick yet:** waveforms (players show none; the music plays), the VBR seek index (seeking in
VBR MP3s may be off), artwork, `exportExt.pdb` (My Tags). Variable-tempo grids are exported as constant.

Tests: `uv run python -m unittest discover tests` (throwaway DBs from mixxx-harness, never the real one).

## Status (2026-11-14)

- xml: run on the real library (1088 tracks, 66 lists, ~1 s).
- usb: full library builds an export.pdb in 1.6 s (1088 tracks, 167 pages); it and a 14-track stick
  read back with crate-digger's Kaitai parser with every reference resolving. ANLZ cue and grid times
  match Mixxx's to the millisecond; the ANLZ file header is byte-identical to rekordbox's.
- MP3 offsets match mixxx-utils' eyed3 version on all 1082 MP3s present.
- **Not yet tried on a CDJ or in rekordbox.** Try a spare stick and a few tracks first
  (`--playlist`), and check grid and cues against Mixxx before a gig.
