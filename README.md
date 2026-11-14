# mixxx-rekordbox-export

Export a Mixxx library to rekordbox (and from there to Pioneer DJ USB sticks). It reads through
[mixxx-harness](https://github.com/druppin/mixxx-harness) (read-only, never writes Mixxx's DB).

```
uv sync
uv run python -m mixxx_rekordbox_export xml ~/rekordbox.xml [--map /home/me/Music=D:/Music] [--crate X] [--playlist Y]
```

- **xml**: tracks, BPM, beatgrid, key, hot cues (also as memory cues), loops, main cue, colours,
  ratings, playlists and crates (in "Mixxx playlists" / "Mixxx crates" folders). The MP3/M4A grid
  offsets are mixxx-utils' calibration (`--mp3-decoder`, default MAD). Import the XML in rekordbox,
  then export to USB from there (the proven path).
- **Harness mod** `rekordbox-export`: after Mixxx closes (`python -m mixxx_harness launch`) it
  rewrites `<state_dir>/rekordbox.xml`.

Tests: `uv run python -m unittest discover tests` (throwaway DBs from mixxx-harness, never the real one).

Status (2026-11-14):
- xml run on the real library (1088 tracks, 66 lists, ~1 s).
- MP3 offsets match mixxx-utils' eyed3 version on all 1082 MP3s present, for all three decoders,
  except 2 `.MP3` (uppercase) files that the old code skipped by mistake.
- The mod runs through `mods.run` (dry run writes nothing; "after" writes the XML).
- Not yet: importing the XML in rekordbox, playing on a CDJ.
- Variable-tempo (BeatMap) grids are exported as constant.
