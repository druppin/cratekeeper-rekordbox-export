"""Export a Mixxx library to rekordbox (rekordbox.xml) and Pioneer DJ USB sticks, through mixxx-harness.

As a harness mod it claims nothing in the Mixxx database and writes nothing there: after Mixxx
closes (`python -m mixxx_harness launch`) it refreshes <state_dir>/rekordbox.xml.
"""
from mixxx_harness.mods import Owns


class RekordboxExport:
    name, version = "rekordbox-export", "0.1.0"
    owns = Owns()  # read-only

    def session(self, ctx):
        if ctx.when != "after" or ctx.dry_run:
            return
        from mixxx_harness import host
        from mixxx_rekordbox_export import export
        out = host.load_config().state_dir / "rekordbox.xml"
        counts = export.write(ctx.con, out)
        ctx.done.append(f"wrote {out}: {counts['tracks']} tracks, {counts['playlists']} playlists")


mod = RekordboxExport()
