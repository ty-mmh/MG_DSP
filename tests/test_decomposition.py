"""Offline EXP-002 comparisons with fabricated signed eleven-query captures."""

from copy import deepcopy
import hashlib
from pathlib import Path
import struct
import tempfile
import unittest

import numpy as np

from hardware_lab import baseline, checkpoint as cp, decomposition as model
from tests.test_first_band_once import refresh_state, set_band
from tests.test_neutral import make_reference_report, simulated_reference


class DecompositionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.original = make_reference_report()
        set_band(self.original, 7, 9500, 1.25, 1.0)
        refresh_state(self.original)
        self.enterContext(simulated_reference(self.original))
        self.zero = deepcopy(self.original)
        self.zero["stage"] = "d-first-band-after"
        for i, band in enumerate(self.original["state"]["bands"]):
            set_band(self.zero, i, band["frequencyHz"], round(band["q"], 2), 0)
        refresh_state(self.zero)
        self.factory_path = self.save("factory", self.original)
        self.neutral_path = self.save("neutral", self.zero)
        self.factory, self.neutral = model.load_sources(self.factory_path, self.neutral_path)

    def save(self, name, report):
        path = self.root / (name + ".json")
        baseline.save(path, baseline.encode(report))
        return path

    def test_conditions_use_original_measured_bytes_for_only_the_selected_band(self):
        for i in range(1, 9):
            expected = list(self.neutral.replies)
            expected[i] = self.factory.replies[i]
            replies = model.profile_replies(self.factory, self.neutral, f"S{i}")
            self.assertEqual(replies, tuple(expected))
            self.assertEqual(sum(a != b for a, b in zip(replies, self.neutral.replies)), 1)
            self.assertEqual(cp._state(replies)["bands"][i-1], self.factory.state["bands"][i-1])
        self.assertEqual(model.profile_replies(self.factory, self.neutral, "N"), self.neutral.replies)
        self.assertEqual(model.profile_replies(self.factory, self.neutral, "F7"), self.factory.replies)
        for name in ("S0", "S9", "D0", "S01", "S1+S2"):
            with self.assertRaisesRegex(ValueError, "condition"):
                model.profile_replies(self.factory, self.neutral, name)

    def test_initial_and_neutral_evidence_must_match_all_bytes_stages_and_device(self):
        for key in ("stage", "serial", "reserved", "word", "gain", "incomplete"):
            with self.subTest(key=key):
                altered = deepcopy(self.zero)
                if key == "stage":
                    altered["stage"] = "d-first-band-before"
                elif key == "serial":
                    altered["target"]["device"]["serial_number"] += "x"
                elif key == "incomplete":
                    altered["trace"] = altered["trace"][:-1]
                else:
                    offset = {"reserved": 62, "word": 7, "gain": 31}[key]
                    altered["trace"][3]["bytes"][offset] ^= 1
                    refresh_state(altered)
                with self.assertRaises(ValueError):
                    model.load_sources(self.factory_path, self.save(key, altered))
        changed = deepcopy(self.original)
        changed["trace"][3]["bytes"][62] ^= 1
        with self.assertRaisesRegex(ValueError, "fingerprint"):
            model.load_sources(self.save("factory-replaced", changed), self.neutral_path)
        self.factory_path.write_bytes(self.factory_path.read_bytes() + b" ")
        with self.assertRaisesRegex(ValueError, "digest"):
            model.load_sources(self.factory_path, self.neutral_path)

    def test_catalogue_preserves_provenance_transfer_and_common_margin(self):
        result = model.catalogue(self.factory, self.neutral)
        self.assertEqual(tuple(result["profiles"]), model.CONDITIONS)
        self.assertEqual(result["factorySha256"], self.factory.sha256)
        self.assertEqual(result["neutralSha256"], self.neutral.sha256)
        self.assertEqual(result["reportId"], 0x4b)
        self.assertEqual(result["target"], self.factory.target)
        for name, condition in result["profiles"].items():
            replies = model.profile_replies(self.factory, self.neutral, name)
            self.assertEqual(condition["payloadsSha256"], hashlib.sha256(b"".join(replies)).hexdigest())
            self.assertEqual((condition["slot"], condition["gain03Db"], condition["gain23Db"]), (7, 0, 0))
            for i, band in enumerate(condition["bands"], 1):
                self.assertEqual((band["index"], band["bandNumber"], band["replyPosition35"]), (i-1, i, 7))
                self.assertEqual(tuple(band["words"]), struct.unpack_from("<5i", replies[i], 7))
        models = {k: v["model"] for k, v in result["profiles"].items()}
        self.assertAlmostEqual(models["N"]["impulsePeak"], 1, places=12)
        np.testing.assert_allclose(models["N"]["impulseFirst256"], [1] + [0] * 255, atol=1e-12)
        self.assertAlmostEqual(models["S8"]["forwardMaxDb"], 1, places=6)
        self.assertAlmostEqual(models["S2"]["inverseMaxDb"], 2.6, places=6)
        self.assertAlmostEqual(models["S2"]["inverseMaxHz"], 1321, delta=2)
        # In a linear cascade the complex responses multiply on the very same grid.
        for key in ("forwardDb", "forwardPhaseRad"):
            single = [v[key] for k, v in models.items() if k.startswith("S")]
            np.testing.assert_allclose(np.sum(single, axis=0), models["F7"][key], atol=1e-9)
        for m in models.values():
            self.assertEqual(m["designRateHz"], 96000)
            self.assertLess(m["maxPoleRadius"], 1)
            self.assertLessEqual(max(m["forwardMaxDb"], m["inverseMaxDb"]) +
                                 result["modelCommonGainDb"], -3.0 + 1e-10)


if __name__ == "__main__":
    unittest.main()
