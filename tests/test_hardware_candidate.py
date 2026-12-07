"""Synthetic B2 checkpoints. Production profile identity is never relaxed by the API."""

import hashlib
import math
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from hardware_lab import baseline, candidate
from tests.test_hardware_lab_baseline import DESCRIPTOR


def synthetic_words(frequency, q, gain_db):
    # Independent RBJ polynomial over a0. Quantize each signed feedback term last.
    amplitude = 10 ** (gain_db / 40)
    omega = 2 * math.pi * frequency / 96000
    alpha = math.sin(omega) / (2 * q)
    middle = -2 * math.cos(omega)
    a0 = 1 + alpha / amplitude
    terms = (
        1 + alpha * amplitude, middle, 1 - alpha * amplitude,
        middle, 1 - alpha / amplitude,
    )
    words = [math.floor(term / a0 * (1 << 30) + 0.5) for term in terms]
    return (*words[:3], -words[3], -words[4])


def synthetic_checkpoint():
    replies = [bytes((128, 15, 0)).ljust(63, b"\0")]
    for index, frequency in enumerate((210, 1321, 685, 1510, 2430, 4111, 6320, 9605)):
        q, gain = (1.8, -2.6) if index == 1 else (1.25, -1.5)
        reply = bytearray(63)
        reply[:5] = bytes((128, 9, 24, 0, index))
        struct.pack_into(
            "<5iHhhB", reply, 7,
            *synthetic_words(frequency, q, gain), frequency, round(q * 256), round(gain * 256), 2,
        )
        replies.append(bytes(reply))
    replies.extend(bytes((128, command, 2)).ljust(63, b"\0") for command in (3, 35))
    target = {
        "format": baseline.FORMAT,
        "descriptor": list(DESCRIPTOR),
        "device": {
            "vendor_id": baseline.VID,
            "product_id": baseline.PID,
            "usage_page": 12,
            "usage": 1,
            "bus_type": 1,
            "interface_number": 3,
            "product_string": "MOONDROP Marigold",
        },
    }
    state = baseline.unpack_state(replies[:10]) | {"gain23Db": 0.0}
    return SimpleNamespace(replies=tuple(replies), state=state, target=target)


class CandidateTests(unittest.TestCase):
    @staticmethod
    def simulated_trial(checkpoint):
        fingerprint = hashlib.sha256(b"".join(r[7:34] for r in checkpoint.replies[1:9])).hexdigest()
        return patch.object(candidate, "_SOURCE_PROFILE_SHA256", fingerprint)

    def test_whole_transaction_decoded_without_hardware(self):
        checkpoint = synthetic_checkpoint()
        with self.simulated_trial(checkpoint):
            reports = candidate.build_candidate(checkpoint)
        self.assertEqual(len(reports), 13)
        expected_names = (
            ["write-selection"] + ["write-band"] * 8
            + ["write-enable-bands", "write-pre-gain", "write-global-gain", "write-eq-flash"]
        )
        self.assertEqual([report.name for report in reports], expected_names)
        expected_headers = (
            [(1, 15, 1)] + [(1, 9, 33)] * 8
            + [(1, 10, 4), (1, 35, 2), (1, 3, 2), (1, 1, 0)]
        )
        for report, header in zip(reports, expected_headers, strict=True):
            with self.subTest(operation=report.name, band=report.band):
                self.assertEqual(report.report_id, 0x4B)
                self.assertEqual(len(report.payload), 63)
                self.assertTrue(report.meaning)
                self.assertEqual(report.payload[:3], bytes(header))
                body_end = 3 + report.payload[2]
                self.assertEqual(report.payload[body_end:], bytes(63 - body_end))

        self.assertEqual(reports[0].payload[3:4], b"\x07")
        self.assertEqual(reports[9].payload[3:7], b"\0\0\xff\xff")
        self.assertEqual(reports[10].payload[3:5], b"\x80\xff")
        self.assertEqual(reports[11].payload[3:5], b"\0\0")
        for index, report in enumerate(reports[1:9]):
            payload = report.payload
            self.assertEqual(report.band, index)
            self.assertEqual(payload[3:7], bytes((0, index, 0, 0)))
            self.assertEqual(payload[33:36], bytes((2, 0, 7)))
            if index == 1:
                self.assertEqual(
                    struct.unpack_from("<5iHhh", payload, 7),
                    (*synthetic_words(1321, 1.8, -3.6), 1321, 461, -922),
                )
            else:
                self.assertEqual(payload[7:34], checkpoint.replies[index + 1][7:34])

    def test_production_fingerprint_rejects_unobserved_profile(self):
        with self.assertRaisesRegex(ValueError, "outside the observed"):
            candidate.build_candidate(synthetic_checkpoint())

    def test_detects_mismatched_descriptor_state_and_measured_words(self):
        checkpoint = synthetic_checkpoint()
        checkpoint.state["gain23Db"] = -0.5
        with self.assertRaisesRegex(ValueError, "disagrees"):
            candidate.build_candidate(checkpoint)

        checkpoint = synthetic_checkpoint()
        checkpoint.target["device"]["product_id"] = 1
        with self.assertRaisesRegex(ValueError, "interface"):
            candidate.build_candidate(checkpoint)

        checkpoint = synthetic_checkpoint()
        replies = list(checkpoint.replies)
        altered = bytearray(replies[1])
        altered[7] ^= 1
        replies[1] = bytes(altered)
        checkpoint.replies = tuple(replies)
        checkpoint.state = baseline.unpack_state(replies[:10]) | {"gain23Db": 0.0}
        with self.simulated_trial(checkpoint), self.assertRaisesRegex(ValueError, "round-trip"):
            candidate.build_candidate(checkpoint)

    def test_valid_source_requires_selection_zero_and_zero_for_both_gains(self):
        for index, offset in ((0, 3), (9, 3), (10, 3), (3, 35)):
            with self.subTest(reply=index, offset=offset):
                checkpoint = synthetic_checkpoint()
                replies = list(checkpoint.replies)
                changed = bytearray(replies[index])
                changed[offset] = 1
                replies[index] = bytes(changed)
                checkpoint.replies = tuple(replies)
                gain23 = struct.unpack_from("<h", replies[10], 3)[0] / 256
                checkpoint.state = baseline.unpack_state(replies[:10]) | {"gain23Db": gain23}
                with self.simulated_trial(checkpoint), self.assertRaisesRegex(ValueError, "zero"):
                    candidate.build_candidate(checkpoint)

    def test_quantization_and_quantized_stability(self):
        self.assertEqual([candidate._round_js(x) for x in (-1.5, -0.5, 0.5, 1.5)], [-1, 0, 1, 2])
        with self.assertRaisesRegex(ValueError, "Unstable"):
            candidate._check_stability((1, 0, 0, 1 << 30, 0))
