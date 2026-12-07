from pathlib import Path
from tempfile import TemporaryDirectory
import time
import tkinter as tk
import unittest
from unittest.mock import patch
import wave

import numpy as np

from lab import app
from lab.session import Session
from tests.synthetic_diagnostic import write_synthetic_diagnostic


class PlayerFlowTests(unittest.TestCase):
    def test_active_profile_pointer_accepts_only_an_archive_digest(self):
        with TemporaryDirectory() as temp, patch.object(app, "DATA", Path(temp)):
            pointer = Path(temp) / "active-profile.sha256"
            for value in ("../outside.json", r"C:\outside.json", "a" * 63, "g" * 64):
                with self.subTest(value=value), self.assertRaises(ValueError):
                    pointer.write_text(value, encoding="ascii")
                    app.startup_profile_path()
            digest = "ab" * 32
            pointer.write_text(digest + "\n", encoding="ascii")
            self.assertEqual(app.startup_profile_path(), Path(temp) / "profiles" / (digest + ".json"))

    def test_normal_load_loop_memo_plot_restore_and_reject_changed_track(self):
        with TemporaryDirectory() as temp, patch.object(app, "DATA", Path(temp)), patch.object(app, "devices", return_value=[]):
            self.enterContext(patch.object(app, "BASELINE", Path(temp) / "absent-hardware.json"))
            capture_path = write_synthetic_diagnostic(Path(temp) / "unit-test.json")
            path = Path(temp) / "stereo.wav"
            session_path = Path(temp) / "session.json"
            with wave.open(str(path), "wb") as wav:
                wav.setparams((2, 2, 48000, 0, "NONE", ""))
                tone = (2000 * np.sin(2*np.pi*600*np.arange(48000)/48000)).astype("<i2")
                wav.writeframes(np.repeat(tone[:, None], 2, axis=1).tobytes())
            root = tk.Tk()
            root.withdraw()
            ui = app.Player(root)
            try:
                errors = []
                root.report_callback_exception = lambda typ, val, tb: errors.append(val)
                def ready():
                    deadline = time.monotonic() + 15
                    while ui.pending and time.monotonic() < deadline:
                        root.update()
                        time.sleep(.005)
                    self.assertIsNone(ui.pending)
                    self.assertFalse(errors, errors)
                self.assertIsNone(ui.profile)
                self.assertEqual(ui.book.index("current"), 2)
                with patch.object(app.filedialog, "askopenfilename", return_value=str(capture_path)):
                    ui.open_profile()
                self.assertIsNotNone(ui.profile, ui.status.get())
                self.assertEqual(ui.profile_path.read_bytes(), capture_path.read_bytes())
                capture_path.unlink()
                with patch.object(app.filedialog, "askopenfilename", return_value=str(path)):
                    ui.open_audio()
                ready()
                self.assertIsNotNone(ui.track, ui.status.get())
                self.assertIn("48,000", ui.format_label.get())
                self.assertIsNone(ui.output)
                ui.set_region(.2, .65)
                ui.loop.set(True)
                ui.update_loop()
                ui.seek(.3)
                ui.mode.set("flat")
                ui.set_mode()
                ui.add_region()
                ui.note_text.insert("1.0", "余韻の聞こえ方")
                ui.add_note()
                ui.show_response()
                root.update()
                ui.analysis.view.set("Band decay")
                with patch.object(app.filedialog, "asksaveasfilename", return_value=str(session_path)):
                    self.assertTrue(ui.save_session(), ui.status.get())
                journal, state = Session.load(session_path)
                self.assertEqual(journal.notes[0]["conditions"]["mode"], "Flat")
                self.assertEqual(journal.notes[0]["text"], "余韻の聞こえ方")
                self.assertEqual(state["analysis_settings"]["view"], "Band decay")
                ui.close()
                root = tk.Tk()
                root.withdraw()
                ui = app.Player(root)
                root.report_callback_exception = lambda typ, val, tb: errors.append(val)
                self.assertEqual(ui.profile.sha256, state["profile_sha256"])
                self.assertIsNone(ui.track)
                with patch.object(app.filedialog, "askopenfilename", return_value=str(session_path)):
                    ui.open_session()
                ready()
                self.assertEqual(ui.analysis.view.get(), "Band decay")
                self.assertEqual(ui.region(), (.2, .65))
                self.assertAlmostEqual(ui.position(), .3, places=5)
                self.assertIsNone(ui.output)
                self.assertEqual(ui.transport.loop, (19200, 62400))
                self.assertEqual(ui.transport.mode, "flat")
                old_track = ui.track
                path.write_bytes(b"changed")
                with patch.object(app.filedialog, "askopenfilename", return_value=str(session_path)):
                    ui.open_session()
                ready()
                self.assertIs(old_track, ui.track)
                self.assertIn("SHA-256", ui.status.get())
            finally:
                ui.dirty = False
                ui.close()
