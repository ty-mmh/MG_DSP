"""Synthetic 60 Hz follow-up; no hardware, private capture, or HID backend."""

from contextlib import redirect_stderr
from copy import deepcopy
import hashlib
import io
import json
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

from hardware_lab import baseline, checkpoint, first_band_once as operator
from tests.test_hardware_candidate import synthetic_words
from tests.test_neutral import make_reference_report, simulated_reference
from tests.test_neutral_once import NeutralDevice


def set_band(report, index, frequency, q, gain):
    row = report["trace"][2 * index + 3]
    reply = bytearray(row["bytes"])
    words = synthetic_words(frequency, q, gain)
    struct.pack_into("<5iHhhB", reply, 7, *words, frequency, round(q * 256), round(gain * 256), 2)
    row["bytes"] = list(reply)


def refresh_state(report):
    report["state"] = checkpoint._state([bytes(row["bytes"]) for row in report["trace"][1::2]])


class FirstBandOnceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        source = make_reference_report()
        set_band(source, 0, 60, 0.1, -5.1)
        refresh_state(source)
        self.enterContext(simulated_reference(source))
        self.source = self.root / "source.json"
        baseline.save(self.source, baseline.encode(source))
        self.partial = deepcopy(source)
        self.partial.update(stage="d-neutral-delayed", referenceSha256="6" * 64)
        for i, band in enumerate(source["state"]["bands"][1:], 1):
            set_band(self.partial, i, band["frequencyHz"], round(band["q"], 2), 0)
        refresh_state(self.partial)
        self.reference = self.root / "reference.json"
        baseline.save(self.reference, baseline.encode(self.partial))
        self.ticket = operator.prepare(self.reference, self.source, root=self.root)
        self.device = NeutralDevice(self.partial)

    def execute(self, device=None, confirm=None):
        return operator.execute(device or self.device, self.ticket,
                                confirm=confirm or (lambda _: operator.CONFIRMATION),
                                sleeper=lambda _: None)

    def summary(self):
        return json.loads((self.ticket / "result.json").read_bytes())

    def test_only_two_exact_settings_between_unchanged_eleven_query_sets(self):
        result = self.execute()
        # Construct the complete expected packets independently of the ticket generator.
        body = struct.pack("<BBBB5iHhhBxB", 0, 0, 0, 0, *synthetic_words(60, 0.1, 0),
                           60, 26, 0, 2, 7)
        band = bytes([75, 1, 9, 33]) + body + bytes(27)
        apply = bytes([75, 1, 10, 4, 0, 0, 255, 255]) + bytes(56)
        self.assertEqual(self.device.writes, self.device.queries + [band, apply] + self.device.queries)
        self.assertEqual(result["status"], "readback-complete")
        self.assertEqual(result["expectedReadbackDifferences"], [])
        ref = checkpoint.load_checkpoint(self.reference)
        after = checkpoint.load_checkpoint(self.ticket / "after" / "capture.json")
        self.assertEqual(after.replies[:1] + after.replies[2:], ref.replies[:1] + ref.replies[2:])
        self.assertEqual(after.state["bands"][0]["gainDb"], 0)
        self.assertEqual(after.state["bands"][0]["words"], list(synthetic_words(60, 0.1, 0)))
        self.assertEqual(result["comparison"]["equalWords"], 35)

    def test_original_first_band_is_a_measured_mismatch(self):
        self.device.keep_first_band = True
        result = self.execute()
        self.assertEqual(result["status"], "readback-mismatch")
        self.assertEqual(result["comparison"]["equalPayloadBytes"], 693)
        self.assertEqual([d["bandIndex"] for d in result["expectedReadbackDifferences"]], [0])
        self.assertEqual(len(self.device.settings), 2)

    def test_collateral_change_outside_decoded_fields_is_a_mismatch(self):
        self.device.opaque_drift = True
        result = self.execute()
        self.assertEqual(result["status"], "readback-mismatch")
        self.assertEqual(result["expectedReadbackDifferences"], [dict(command="band", bandIndex=4, offsets=[62])])
        self.assertEqual(len(self.device.settings), 2)

    def test_reference_must_match_partial_state_and_target(self):
        for field in ("opaque", "device"):
            changed = deepcopy(self.partial)
            if field == "opaque":
                changed["trace"][7]["bytes"][-1] ^= 1
            else:
                changed["target"]["device"]["serial_number"] += "-other"
            alternate = self.root / (field + ".json")
            baseline.save(alternate, baseline.encode(changed))
            with self.subTest(field=field), self.assertRaises(ValueError):
                operator.prepare(alternate, self.source, root=self.root / field)

    def test_live_preflight_discrepancy_blocks_both_settings(self):
        query = self.device.queries[-1]
        self.device.active[query] = self.device.active[query][:-1] + b"\x55"
        with self.assertRaises(ValueError):
            self.execute()
        self.assertEqual(self.device.settings, [])
        self.assertEqual(self.summary()["attemptedSettingWrites"], 0)

    def test_wrong_device_exits_before_any_packet(self):
        self.device.target["serial_number"] += "-other"
        with self.assertRaises(ValueError):
            self.execute()
        self.assertFalse(self.device.writes)

    def test_modified_ticket_cannot_substitute_flash_even_with_matching_checksum(self):
        path = self.ticket / "plan.json"
        plan = json.loads(path.read_bytes())
        plan["reports"][-1]["payloadHex"] = bytes((1, 1)).ljust(63, b"\0").hex(" ")
        raw = baseline.encode(plan)
        path.write_bytes(raw)
        path.with_suffix(".sha256").write_text(f"{hashlib.sha256(raw).hexdigest()}  plan.json\n", encoding="ascii")
        with self.assertRaises(ValueError):
            self.execute()
        self.assertFalse(self.device.writes)

    def test_rejects_implicit_and_piped_confirmation(self):
        with self.assertRaises(ValueError):
            self.execute(confirm=lambda _: "yes")
        with patch.object(operator, "RUNS", self.root), patch.object(sys, "platform", "win32"), \
                patch.object(sys, "stdin", io.StringIO(operator.CONFIRMATION + "\n")), \
                patch.dict(sys.modules, hid=self.device), redirect_stderr(io.StringIO()):
            self.assertEqual(operator.main(["run", "--ticket", str(self.ticket)]), 1)
        self.assertFalse((self.ticket / "claimed").exists())
        self.assertFalse(self.device.writes)

    def test_two_confirmations_share_one_claim(self):
        competing = NeutralDevice(self.partial)

        def simultaneous_confirmation(_):
            self.execute(device=competing)
            return operator.CONFIRMATION

        with self.assertRaises((ValueError, FileExistsError)):
            self.execute(confirm=simultaneous_confirmation)
        self.assertEqual(len(competing.settings), 2)
        self.assertEqual(self.device.writes, [])
        with self.assertRaises((ValueError, FileExistsError)):
            self.execute()
        self.assertEqual(self.device.writes, [])

    def assert_uncertain_stops(self, position):
        self.device.bad_return_at = position
        with self.assertRaises(ValueError):
            self.execute()
        result = self.summary()
        self.assertEqual((result["attemptedSettingWrites"], result["completedSubmissions"],
                          result["uncertainSetting"]), (position, position - 1, position))
        with self.assertRaises((ValueError, FileExistsError)):
            self.execute()
        self.assertEqual(len(self.device.settings), position)
        self.assertFalse((self.ticket / "after").exists())

    def test_uncertain_first_band_never_sends_apply(self):
        self.assert_uncertain_stops(1)

    def test_uncertain_apply_never_replays_first_band(self):
        self.assert_uncertain_stops(2)

    def test_incomplete_post_capture_keeps_result_unknown(self):
        self.device.drop_last_read = True
        with self.assertRaises(ValueError):
            self.execute()
        path = self.ticket / "after" / "capture.json"
        self.assertEqual(json.loads(path.read_bytes())["status"], "incomplete")
        self.assertEqual(len(self.device.settings), 2)
        self.assertNotEqual(self.summary()["status"], "readback-complete")
