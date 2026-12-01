"""python -m cratekeeper_rekordbox_export xml OUT ...  (see README; usb STICK in dev mode)"""
import argparse
import logging
import sys
from contextlib import closing

from mixxx_harness import db, host

from cratekeeper_rekordbox_export import dev, export, mp3, usb


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="cratekeeper-rekordbox-export", description=__doc__)
    p.add_argument("--db", help="mixxxdb.sqlite (default: the harness config's mixxx_db)")
    p.add_argument("--crate", action="append", default=[], help="only this crate (repeatable)")
    p.add_argument("--playlist", action="append", default=[], help="only this playlist (repeatable)")
    p.add_argument("--exclude-crate", action="append", default=[],
                   help="leave out every track in this crate, wherever it appears (repeatable)")
    p.add_argument("--key-notation", choices=export.KEY_NOTATIONS, default="mixxx",
                   help="how keys are written: as Mixxx stored them (default), camelot (8A), openkey (1m), "
                        "classic (Am)")
    sub = p.add_subparsers(dest="cmd", required=True)
    x = sub.add_parser("xml", help="write a rekordbox.xml for rekordbox to import")
    x.add_argument("out", help="where to write rekordbox.xml")
    x.add_argument("--map", action="append", default=[], metavar="FROM=TO",
                   help="rewrite a path prefix for rekordbox, e.g. /home/me/Music=D:/Music; "
                        "tracks under no --map are skipped")
    x.add_argument("--mp3-decoder", choices=mp3.DECODERS, default="MAD",
                   help="the decoder Mixxx analysed with, for the grid offset (default MAD)")
    if dev():  # the stick doesn't work yet: only with MIXXX_REKORDBOX_DEV=1
        u = sub.add_parser("usb", help="write a Pioneer DJ USB stick (no rekordbox needed; dev mode, broken)")
        u.add_argument("stick", help="the stick's mount point")
        u.add_argument("--dry-run", action="store_true", help="count what would be copied; write nothing")
        u.add_argument("--mp3-decoder", choices=mp3.DECODERS, default="MAD", help="as for xml")
        u.add_argument("--progress", action="store_true", help="print 'progress DONE/TOTAL' lines (for the dashboard)")
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    db_path = a.db or host.load_config().mixxx_db
    try:
        if a.cmd == "usb":
            with closing(db.connect(db_path)) as con:
                c = usb.write(con, a.stick, a.crate, a.playlist, a.mp3_decoder, a.dry_run,
                              progress=(lambda n, t: print(f"progress {n}/{t}", flush=True)) if a.progress else None,
                              key_notation=a.key_notation, exclude_crates=a.exclude_crate)
            print(f"{a.stick}: {c['tracks']} tracks ({c['to_copy']} to copy, {c['bytes'] / 1e9:.2f} GB), "
                  f"{c['skipped']} skipped" + ("" if a.dry_run else f", {c['playlists']} playlists, "
                  f"{c['waveforms']} waveforms, {c['artwork']} covers"))
            return 0
        maps = [tuple(m.split("=", 1)) for m in a.map]
        if any(len(m) != 2 for m in maps):
            p.error("--map takes FROM=TO")
        with closing(db.connect(db_path)) as con:
            counts = export.write(con, a.out, maps=maps, crates=a.crate, playlists=a.playlist,
                                  mp3_decoder=a.mp3_decoder, key_notation=a.key_notation,
                                  exclude_crates=a.exclude_crate)
        print(f"{a.out}: {counts['tracks']} tracks, {counts['playlists']} playlists, {counts['skipped']} skipped")
        return 0
    except (ValueError, FileNotFoundError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
