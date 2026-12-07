"""Fabricated stage-C source for the stage-D neutral PEQ experiment."""

from copy import deepcopy
from dataclasses import replace
import hashlib
import math
import struct
import unittest
from unittest.mock import patch

from hardware_lab import checkpoint as cp, neutral
from tests.test_hardware_candidate import synthetic_checkpoint, synthetic_words
from tests.test_hardware_checkpoint import synthetic_report


def make_reference_report():
    report = synthetic_report()
    source = synthetic_checkpoint()
    report.update(format=cp.FORMAT, stage="c-select-after", referenceSha256="1" * 64)
    replies = []
    for index, (row, original) in enumerate(zip(report["trace"][1::2], source.replies, strict=True)):
        rx = bytearray(original)
        if index == 0:
            rx[3] = 7
        if 1 <= index <= 8:
            rx[35] = 7
        replies.append(bytes(rx))
        row["bytes"] = list(rx)
    report["state"] = cp._state(replies)
    return report


def simulated_reference(report):
    replies = [bytes(row["bytes"]) for row in report["trace"][1::2]]
    digest = hashlib.sha256(b"".join(replies)).hexdigest()
    return patch.object(neutral, "_REFERENCE_PAYLOAD_SHA256", digest)


class NeutralTests(unittest.TestCase):
    def setUp(self):
        self.report = make_reference_report()
        self.source = cp._parse(self.report, "2" * 64)

    def test_measurements_preserved_and_expected_state_is_independent(self):
        original = deepcopy(self.source.state)
        with simulated_reference(self.report):
            expected = neutral.expected_state(self.source)
            plan = neutral.build_plan(self.source)
        self.assertEqual(self.source.state, original)
        self.assertEqual([r.name for r in plan], ["write-band"] * 8 + ["write-enable-bands"])
        self.assertTrue(all(r.report_id == 75 and len(r.payload) == 63 for r in plan))
        for index, (new, old, frame) in enumerate(zip(expected["bands"], original["bands"], plan[:8], strict=True)):
            with self.subTest(band=index):
                self.assertEqual((new["frequencyHz"], new["typeCode"], new["q"]),
                                 (old["frequencyHz"], old["typeCode"], old["q"]))
                self.assertEqual(new["gainDb"], 0)
                hz, q = new["frequencyHz"], (1.8 if index == 1 else 1.25)
                words = synthetic_words(hz, q, 0)
                self.assertEqual(tuple(new["words"]), words)
                self.assertEqual(words[:3], (1 << 30, -words[3], -words[4]))
                self.assertEqual(struct.unpack_from("<5iHhhB", frame.payload, 7),
                                 (*words, hz, int(new["q"] * 256), 0, 2))
                self.assertEqual(frame.payload[:7], bytes((1, 9, 33, 0, index, 0, 0)))
                self.assertEqual(frame.payload[34:], bytes((0, 7)) + bytes(27))
        self.assertEqual(plan[8].payload, bytes((1, 10, 4, 0, 0, 255, 255)) + bytes(56))

    def test_analysis_measures_change_from_original_integers(self):
        with simulated_reference(self.report):
            summary = neutral.analyze(self.source, neutral.build_plan(self.source))
        self.assertEqual((summary["exactIdentityBands"], summary["stableBands"]), (8, 8))
        self.assertEqual(summary["changedCoefficientWords"], 40)
        self.assertGreater(summary["peakIncreaseDb"], 2.6)
        self.assertAlmostEqual(summary["sourceMinDb"], -summary["peakIncreaseDb"])
        self.assertGreater(summary["peakFrequencyHz"], 0)
        self.assertLess(summary["peakFrequencyHz"], 48000)
        angle = -2 * math.pi * summary["peakFrequencyHz"] / 96000
        z = complex(math.cos(angle), math.sin(angle))
        amplitude = 1
        for band in self.source.state["bands"]:
            b0, b1, b2, f1, f2 = band["words"]
            amplitude *= abs((b0 + b1 * z + b2 * z**2) / (2**30 - f1 * z - f2 * z**2))
        self.assertAlmostEqual(summary["peakIncreaseDb"], -20 * math.log10(amplitude), places=8)

    def test_other_capture_or_reference_byte_drift_rejected(self):
        with self.assertRaisesRegex(ValueError, "fingerprint"):
            neutral.build_plan(self.source)
        with simulated_reference(self.report):
            with self.assertRaisesRegex(ValueError, "stage C"):
                neutral.build_plan(replace(self.source, stage="other"))
            changed = deepcopy(self.report)
            changed["trace"][3]["bytes"][-1] ^= 1
            with self.assertRaisesRegex(ValueError, "fingerprint"):
                neutral.build_plan(cp._parse(changed, "3" * 64))

    def test_invalid_unity_word_and_unstable_identity_rejected(self):
        with self.assertRaisesRegex(ValueError, "numerator"):
            neutral._unity((1 << 30, 0, 1, 0, 0))
        with self.assertRaisesRegex(ValueError, "Unstable"):
            neutral._unity((1 << 30, -1 << 30, 0, 1 << 30, 0))

    def test_analyzer_rejects_wrong_order_padding_metadata_or_command(self):
        with simulated_reference(self.report):
            plan = neutral.build_plan(self.source)
            for pos, offset in ((0, 4), (0, 7), (0, 31), (0, 35), (0, 62), (8, 1), (8, 6)):
                with self.subTest(position=pos, offset=offset):
                    modified = list(plan)
                    data = bytearray(modified[pos].payload)
                    data[offset] ^= 1
                    modified[pos] = replace(modified[pos], payload=bytes(data))
                    with self.assertRaises(ValueError):
                        neutral.analyze(self.source, modified)
            with self.assertRaises(ValueError):
                neutral.analyze(self.source, tuple(reversed(plan)))
            with self.assertRaises(ValueError):
                neutral.analyze(self.source, plan + (plan[0],))
