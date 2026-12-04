import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from cratekeeper.testing import make_db

from cratekeeper_rekordbox_export.__main__ import main


class PageTest(unittest.TestCase):
    def test_ticks_become_a_command_the_cli_runs(self):
        try:
            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
            from PySide6.QtCore import Qt
            from PySide6.QtWidgets import QApplication
            from cratekeeper_rekordbox_export.page import Page
        except ImportError:
            self.skipTest("needs PySide6 (run from cratesync: uv run --group gui)")
        app = QApplication.instance() or QApplication([])
        from PySide6.QtCore import QSettings
        settings_dir = tempfile.TemporaryDirectory()
        self.addCleanup(settings_dir.cleanup)
        for fmt in (QSettings.Format.NativeFormat, QSettings.Format.IniFormat):  # not the real one
            QSettings.setPath(fmt, QSettings.Scope.UserScope, settings_dir.name)
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            make_db(d / "m.sqlite", [(str(d / "a.mp3"), 0)], str(d))
            con = sqlite3.connect(d / "m.sqlite")
            con.execute("INSERT INTO Playlists (id, name, position, hidden) VALUES (1, 'Set', 1, 0)")
            con.execute("INSERT INTO PlaylistTracks (playlist_id, track_id, position) VALUES (1, 1, 1)")
            con.execute("INSERT INTO crates (id, name) VALUES (1, '_bad rips')")
            con.execute("INSERT INTO crate_tracks VALUES (1, 1)")
            con.commit()
            con.close()
            stick = d / "stick"
            stick.mkdir()
            plain = Page(d / "m.sqlite")
            self.assertEqual(plain.where.count(), 1)  # no USB tab outside dev mode
            plain.xml_out.setText(str(d / "plain.xml"))
            plain.xml_button.click()  # once crashed here: the unused usb tab's buttons were already deleted
            self.assertTrue(plain._proc.waitForFinished(60000))
            self.assertIn("Done.", plain.output.toPlainText())
            self.assertTrue((d / "plain.xml").is_file())
            self.assertTrue(plain.xml_button.isEnabled())
            plain.deleteLater()
            with self.assertRaises(SystemExit):  # nor a usb command
                main(["--db", str(d / "m.sqlite"), "usb", str(d)])
            os.environ["MIXXX_REKORDBOX_DEV"] = "1"
            self.addCleanup(os.environ.pop, "MIXXX_REKORDBOX_DEV", None)
            page = Page(d / "m.sqlite")
            self.assertEqual(page.where.count(), 2)
            self.assertEqual(page.playlists.item(0).text(), "Set (1)")
            page.playlists.item(0).setCheckState(Qt.CheckState.Checked)
            page.stick.setText(str(stick))
            args = page.args(dry_run=True)
            self.assertEqual(args[:2], ["-m", "cratekeeper_rekordbox_export"])
            self.assertEqual(main(args[2:]), 0)  # the CLI accepts it
            self.assertEqual(list(stick.iterdir()), [])  # dry run wrote nothing
            page.show_output("INFO reading\nprogress 3/1")  # chunks can split a line
            page.show_output("0\n")
            self.assertEqual((page.progress.value(), page.progress.maximum()), (3, 10))
            self.assertEqual(page.output.toPlainText(), "INFO reading")
            page.key_notation.setCurrentIndex(page.key_notation.findData("camelot"))
            again = Page(d / "m.sqlite")  # a new dashboard remembers it
            self.assertEqual(again.key_notation.currentData(), "camelot")
            self.assertEqual(again.playlists.item(0).checkState(), Qt.CheckState.Checked)  # and the ticks
            self.assertEqual(again.selection.text(), "Exporting only: 1 playlist, 0 crates")
            self.assertEqual(again.exclude.item(0).text(), "_bad rips (1)")
            again.exclude.item(0).setCheckState(Qt.CheckState.Checked)
            self.assertIn("leaving out the tracks in 1 crate", again.selection.text())
            self.assertEqual(again.args(dry_run=True)[-6:-4], ["--exclude-crate", "_bad rips"])
            again.exclude.item(0).setCheckState(Qt.CheckState.Unchecked)
            again.untick_all()
            self.assertEqual(again.selection.text(), "Exporting: the whole library")
            self.assertNotIn("--playlist", again.args(dry_run=True))
            page.playlists.item(0).setCheckState(Qt.CheckState.Checked)  # the rest of the test expects it
            self.assertIn("camelot", again.args(dry_run=True))
            again.deleteLater()
            page.music_there.setText("D:\\Music\\")  # Windows style, as typed
            self.assertEqual(page.maps(), [f"{d}=D:/Music"])  # make_db's one music folder: it is D:/Music
            page._music_dirs = ["/a/Music", "/b/Extra"]
            self.assertEqual(page.maps(), ["/a/Music=D:/Music/Music", "/b/Extra=D:/Music/Extra"])
            page._music_dirs = [str(d)]
            self.assertIn("→ D:/Music", page.map_hint.text())
            page.xml_out.setText("home/x/rekordbox.xml")  # no leading /: refused, nothing run
            page.run_xml()
            self.assertIn("full path", page.output.toPlainText())
            self.assertIsNone(page._proc)
            page.xml_out.setText(str(d / "rekordbox.xml"))
            self.assertEqual(main(page.xml_args()[2:]), 0)
            self.assertTrue((d / "rekordbox.xml").is_file())
            page.deleteLater()


if __name__ == "__main__":
    unittest.main()
