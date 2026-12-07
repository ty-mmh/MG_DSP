import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from lab.session import DEFAULTS, Session


class SessionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "聴感.json"
        self.state = {
            **DEFAULTS, "mode": "Flat", "volume_db": -24,
            "start": 10.5, "end": 14.5, "position": 12.0, "loop": True,
            "track_sha256": "1a" * 32, "profile_sha256": "be" * 32,
        }

    def test_roundtrip_keeps_original_text_conditions_and_comparison_region(self):
        conditions = {"device": "test", "gain_db": {"common": -18.8}, "model": "DSP"}
        session = Session()
        session.note("温かみ\n艶？ ", 12.3, None, conditions)
        session.note("長音の伸び", 10.5, 14.5, conditions, {"fft_size": 4096})
        session.region(10.5, 14.5, conditions)
        session.event("A/B", 12, conditions)
        conditions["gain_db"]["common"] = 0
        session.save(self.path, self.state)
        self.assertIn("長音の伸び", self.path.read_text(encoding="utf-8"))
        loaded, state = Session.load(self.path)
        self.assertEqual(loaded.id, session.id)
        self.assertEqual((loaded.notes, loaded.regions, loaded.events),
                         (session.notes, session.regions, session.events))
        self.assertEqual(loaded.notes[0]["text"], "温かみ\n艶？ ")
        self.assertEqual(loaded.notes[0]["conditions"]["gain_db"]["common"], -18.8)
        self.assertEqual(state, self.state)
        self.assertNotIn("playing", state)

    def test_own_updates_and_concurrent_external_edits(self):
        session = Session()
        session.save(self.path, {})
        other, _ = Session.load(self.path)
        session.event("停止", 1.2, {})
        session.save(self.path, {})
        with self.assertRaises(ValueError):
            other.save(self.path, {})
        self.assertEqual(len(Session.load(self.path)[0].events), 1)
        self.path.write_text("external", encoding="utf-8")
        with self.assertRaises(ValueError):
            session.save(self.path, {})
        self.assertEqual(self.path.read_text(encoding="utf-8"), "external")

    def test_foreign_inputs_and_non_session_destinations_are_preserved(self):
        for name in ("track.flac", "capture.json", "song.wav"):
            with self.subTest(name=name):
                path = self.path.with_name(name)
                path.write_bytes(b"original")
                with self.assertRaises(ValueError):
                    Session().save(path, {})
                self.assertEqual(path.read_bytes(), b"original")
        for key in ("track", "profile"):
            with self.assertRaises(ValueError):
                Session().save(self.path, {key: str(self.path)})
        Session().save(self.path, {})
        with self.assertRaises(ValueError):
            Session().save(self.path, {})

    def test_atomic_failure_and_busy_writer(self):
        session = Session()
        session.save(self.path, self.state)
        old = self.path.read_bytes()
        session.note("次", 0, 1, {})
        with patch("lab.session.os.replace", side_effect=OSError("full")):
            with self.assertRaises(OSError):
                session.save(self.path, self.state)
        self.assertEqual(self.path.read_bytes(), old)
        stage = self.path.with_name(self.path.name + ".saving")
        self.assertFalse(stage.exists())
        stage.write_bytes(b"pending")
        with self.assertRaises(ValueError):
            session.save(self.path, self.state)
        self.assertEqual(stage.read_bytes(), b"pending")
        self.assertEqual(self.path.read_bytes(), old)

    def test_invalid_state_and_record_fail_before_commit(self):
        for state in ({"position": -1}, {"position": float("inf")}, {"position": True},
                      {"mode": "unknown"}, {"volume_db": -81}, {"volume_db": float("nan")},
                      {"profile_sha256": "zz" * 32}, {"loop": 1}, {"device": []},
                      {"start": 5, "end": 3}, {"loop": True, "start": 0, "end": 0},
                      {"analysis_visible": "yes"}, {"analysis_settings": {}}, {"device_id": []}, {"playing": True}):
            with self.subTest(state=state), self.assertRaises(ValueError):
                Session().save(self.path, state)
        s = Session()
        for call in (lambda: s.note(" ", 0, None, {}), lambda: s.region(3, 3, {}),
                     lambda: s.event("play", 0, []), lambda: s.event("play", 0, {"x": float("inf")})):
            with self.assertRaises(ValueError):
                call()
        self.assertFalse(self.path.exists())

    def test_load_rejects_tampered_timestamp_version_and_nonfinite(self):
        s = Session()
        s.note("記録", 0, None, {})
        s.save(self.path, {})
        original = self.path.read_bytes()
        for change in (lambda d: d.update(version=2), lambda d: d.update(version=True),
                       lambda d: d["notes"][0].update(timestamp="2026-12-07"),
                       lambda d: d["notes"][0].update(start=float("nan")),
                       lambda d: d["state"].update(volume_db=3)):
            record = json.loads(original)
            change(record)
            self.path.write_text(json.dumps(record), encoding="utf-8")
            with self.assertRaises(ValueError):
                Session.load(self.path)


if __name__ == "__main__":
    unittest.main()
