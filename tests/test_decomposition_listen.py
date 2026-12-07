"""Player and analysis acceptance with a synthetic readback and no audio output."""

import hashlib
import time
import tkinter as tk
import unittest
from unittest.mock import patch
import wave

import numpy as np

from hardware_lab import decomposition_listen as listen
from lab import analyzer, app
from lab.session import Session
from tests import test_decomposition_once as fixtures


class ListeningTests(unittest.TestCase):
    def setUp(self):
        f = fixtures.DecompositionOnceTests()
        self.addCleanup(f.doCleanups)
        f.setUp()
        self.files = f
        self.folder = f.factory.parent
        track = self.folder / "tones.wav"
        t = np.arange(48000) / 48000
        y = (.22 * np.sin(2*np.pi*60*t) + .15 * np.sin(2*np.pi*1321*t)) * np.exp(-t)
        with wave.open(str(track), "wb") as wav:
            wav.setparams((1, 2, 48000, 0, "NONE", ""))
            wav.writeframes((y * 32767).astype("<i2").tobytes())
        self.template = self.folder / "template.json"
        Session().save(self.template, dict(track=str(track), track_sha256=hashlib.sha256(track.read_bytes()).hexdigest(),
                                           device_id="synthetic-endpoint", start=.25, end=.75))

    def create(self, condition, readback, name):
        path = self.folder / name
        f = self.files
        listen.create_session(f.factory, f.neutral, f.e, readback, condition, self.template, path)
        return path

    def test_fixed_host_and_measured_comparison(self):
        f = self.files
        control = self.create("N", f.e, "control.json")
        ticket = f.prepare()
        self.assertEqual(f.execute(ticket)["status"], "readback-complete")
        candidate = self.create("S1", ticket / "after/capture.json", "s1.json")
        journal, state = Session.load(candidate)
        journal.note("synthetic observation", .25, .75, dict(exp002=state["exp002"]))
        journal.save(candidate, state)
        result = listen.compare_sessions(control, candidate, self.folder / "comparison",
                                         settings=analyzer.Settings(2048, 512, 20, 200))
        self.assertEqual(result["sessions"][1]["noteCount"], 1)
        self.assertEqual((result["hostMode"], result["volumeDb"]), ("Original", -36))
        self.assertEqual(result["interval"], [.25, .75])
        self.assertEqual(result["metrics"]["source"]["rate"], 48000)
        self.assertEqual(result["metrics"]["host"]["rate"], 96000)
        self.assertAlmostEqual(result["metrics"]["host"]["rms_dbfs"], result["metrics"]["N"]["rms_dbfs"], places=6)
        with np.load(self.folder / "comparison/measurements.npz") as data:
            np.testing.assert_equal(data["N_freq"], data["S1_freq"])
            np.testing.assert_equal(data["host_time_edges"], data["S1_time_edges"])
            np.testing.assert_allclose(data["difference_db"], data["S1_heat"] - data["N_heat"])
            self.assertGreater(np.max(abs(data["N_band_db"] - data["S1_band_db"])), .01)
        self.assertTrue((self.folder / "comparison/comparison.png").read_bytes().startswith(b"\x89PNG"))
        state["end"] = .6
        journal.save(candidate, state)
        with self.assertRaisesRegex(ValueError, "end"):
            listen.compare_sessions(control, candidate, self.folder / "mismatched-windows")

    def test_old_reference_and_unconfirmed_target_refused(self):
        f = self.files
        for condition, sample in (("N", f.neutral), ("S1", f.e), ("F7", f.factory)):
            with self.subTest(condition=condition), self.assertRaises(ValueError):
                self.create(condition, sample, "bad.json")
        self.assertFalse((self.folder / "bad.json").exists())

    def test_gui_opens_stopped_with_current_model_and_persists_notes(self):
        path = self.create("N", self.files.e, "listening.json")
        self.enterContext(patch.object(app, "DATA", self.folder))
        self.enterContext(patch.object(app, "BASELINE", self.folder / "absent"))
        self.enterContext(patch.object(app, "devices", return_value=[]))
        root = tk.Tk()
        root.withdraw()
        ui = app.Player(root)
        try:
            with patch.object(app.filedialog, "askopenfilename", return_value=str(path)):
                ui.open_session()
            limit = time.monotonic() + 10
            while ui.pending and time.monotonic() < limit:
                root.update()
                time.sleep(.01)
            self.assertIsNotNone(ui.track, ui.status.get())
            self.assertIsNone(ui.output)
            self.assertEqual(ui.book.index("current"), 0)
            self.assertTrue(ui.volume_slider.instate(["disabled"]))
            self.assertTrue(all(button.instate(["disabled"]) for button in ui.mode_buttons))
            req = ui.analysis._request(ui.track, .5)
            self.assertNotIn("Flat", [label for label, _ in req.signals])
            ui.note_text.insert("1.0", "test note")
            ui.add_note()
            self.assertEqual(ui.session.notes[0]["conditions"]["exp002"]["condition"], "N")
            self.assertEqual(ui.session.notes[0]["conditions"]["host_original_sha256"],
                             ui.session.events[0]["conditions"]["host_original_sha256"])
            self.assertFalse((self.folder / "active-profile.sha256").exists())
            ui.play()
            self.assertIsNone(ui.output)
        finally:
            ui.dirty = False
            ui.close()


if __name__ == "__main__":
    unittest.main()
