"""python -m mixxx_rekordbox_export xml OUT ...  (see README)"""
import argparse
import logging
import sys
from contextlib import closing

from mixxx_harness import db, host

from mixxx_rekordbox_export import export, mp3


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="mixxx-rekordbox-export", description=__doc__)
    p.add_argument("--db", help="mixxxdb.sqlite (default: the harness config's mixxx_db)")
    p.add_argument("--crate", action="append", default=[], help="only this crate (repeatable)")
    p.add_argument("--playlist", action="append", default=[], help="only this playlist (repeatable)")
    sub = p.add_subparsers(dest="cmd", required=True)
    x = sub.add_parser("xml", help="write a rekordbox.xml for rekordbox to import")
    x.add_argument("out", help="where to write rekordbox.xml")
    x.add_argument("--map", action="append", default=[], metavar="FROM=TO",
                   help="rewrite a path prefix for rekordbox, e.g. /home/me/Music=D:/Music; "
                        "tracks under no --map are skipped")
    x.add_argument("--mp3-decoder", choices=mp3.DECODERS, default="MAD",
                   help="the decoder Mixxx analysed with, for the grid offset (default MAD)")
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    db_path = a.db or host.load_config().mixxx_db
    try:
        maps = [tuple(m.split("=", 1)) for m in a.map]
        if any(len(m) != 2 for m in maps):
            p.error("--map takes FROM=TO")
        with closing(db.connect(db_path)) as con:
            counts = export.write(con, a.out, maps=maps, crates=a.crate, playlists=a.playlist,
                                  mp3_decoder=a.mp3_decoder)
        print(f"{a.out}: {counts['tracks']} tracks, {counts['playlists']} playlists, {counts['skipped']} skipped")
        return 0
    except (ValueError, FileNotFoundError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
