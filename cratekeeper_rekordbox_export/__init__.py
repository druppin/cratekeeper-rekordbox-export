"""Export a Mixxx library to rekordbox (rekordbox.xml), through mixxx-harness.

As a harness mod it claims nothing in the Mixxx database and writes nothing there: after Mixxx
closes (`python -m mixxx_harness launch`) it refreshes <state_dir>/rekordbox.xml.
"""
import os

from mixxx_harness.mods import Owns


def dev() -> bool:
    """Dev mode (MIXXX_REKORDBOX_DEV=1): shows the USB stick export, which doesn't work yet."""
    return os.environ.get("MIXXX_REKORDBOX_DEV") == "1"


class RekordboxExport:
    name, version = "rekordbox-export", "0.1.1"
    owns = Owns()  # read-only

    def session(self, ctx):
        if ctx.when != "after" or ctx.dry_run:
            return
        from mixxx_harness import host
        from cratekeeper_rekordbox_export import export
        out = host.load_config().state_dir / "rekordbox.xml"
        counts = export.write(ctx.con, out)
        ctx.done.append(f"wrote {out}: {counts['tracks']} tracks, {counts['playlists']} playlists")

    def page(self):
        from mixxx_harness.host import load_config
        from cratekeeper_rekordbox_export.page import Page  # PySide6 only when the dashboard opens
        return Page(load_config().mixxx_db)


mod = RekordboxExport()
