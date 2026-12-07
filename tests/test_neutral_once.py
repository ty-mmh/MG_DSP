"""Hardware-free tests for one manually triggered Device Neutral PEQ application."""

from contextlib import redirect_stderr
from dataclasses import replace
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from hardware_lab import baseline, checkpoint, neutral, neutral_once as operator
from tests.test_hardware_lab_baseline import MockHid
from tests.test_neutral import make_reference_report, simulated_reference


class NeutralDevice(MockHid):
    def __init__(self, report):
        super().__init__(report["trace"])
        self.target = dict(report["target"]["device"])
        self.target["path"] = self.target["path"].encode()
        self.targets = [self.target]
        self.descriptor = bytes(report["target"]["descriptor"])
        self.queries = [bytes([75, *row["bytes"]]) for row in report["trace"][::2]]
        self.before = dict(zip(self.queries, self.replies, strict=True))
        self.active = dict(self.before)
        self.staged = {}
        self.pending = b""
        self.settings = []
        self.bad_return_at = None
        self.applied = False
        self.keep_first_band = False
        self.opaque_drift = False
        self.drop_last_read = False
        self.unsolicited_after = None

    def write(self, packet):
        self.writes.append(packet)
        data = packet[1:]
        if data[0] == 128:
            self.pending = self.active[packet]
            if self.applied and packet == self.queries[-1] and self.drop_last_read:
                self.pending = b""
            return len(packet)
        if packet[0] != 75 or len(packet) != 64:
            raise AssertionError("Unexpected report or width")
        self.settings.append(packet)
        if len(self.settings) == self.bad_return_at:
            return 10
        if data[:3] == bytes((1, 9, 33)):
            band = data[4]
            key = self.queries[band + 1]
            reply = bytearray(self.before[key])
            reply[8:35] = data[7:34]
            self.staged[key] = bytes(reply)
        elif data == bytes((1, 10, 4, 0, 0, 255, 255)).ljust(63, b"\0"):
            self.active.update(self.staged)
            self.applied = True
            if self.keep_first_band:
                first = self.queries[1]
                self.active[first] = self.before[first]
            if self.opaque_drift:
                key = self.queries[5]
                self.active[key] = self.active[key][:-1] + b"\x77"
        else:
            raise AssertionError("Unexpected setting")
        if len(self.settings) == self.unsolicited_after:
            self.pending = b"unexpected"
        return len(packet)

    def read(self, size, timeout):
        pending, self.pending = self.pending, b""
        return pending


class NeutralOperatorTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.reference = self.root / "capture.json"
        self.report = make_reference_report()
        self.enterContext(simulated_reference(self.report))
        baseline.save(self.reference, baseline.encode(self.report))
        self.ticket = operator.prepare(self.reference, root=self.root)
        self.device = NeutralDevice(self.report)
        self.waits = []

    def run_once(self, answer=operator.CONFIRMATION):
        return operator.execute(self.device, self.ticket, confirm=lambda prompt: answer, sleeper=self.waits.append)

    def read_summary(self):
        return json.loads((self.ticket / "result.json").read_bytes())

    def test_fixed_nine_settings_and_eleven_reads_on_either_side(self):
        result = self.run_once()
        settings = self.device.settings
        self.assertEqual([p[2] for p in settings], [9] * 8 + [10])
        self.assertEqual([p[5] for p in settings[:8]], list(range(8)))
        self.assertEqual(self.device.writes, self.device.queries + settings + self.device.queries)
        self.assertEqual(self.waits, [0.030] * 8 + [0.060])
        self.assertEqual(result["status"], "readback-complete")
        self.assertEqual(result["completedSubmissions"], 9)
        self.assertEqual(result["expectedReadbackDifferences"], [])
        after = checkpoint.load_checkpoint(self.ticket / "after" / "capture.json")
        self.assertTrue(all(b["gainDb"] == 0 for b in after.state["bands"]))
        self.assertEqual((after.state["slot"], after.state["gain03Db"], after.state["gain23Db"]), (7, 0, 0))
        with self.assertRaises(ValueError):
            self.run_once()
        self.assertEqual(len(settings), 9)

    def test_refuses_wrong_confirmation_and_piped_input(self):
        with self.assertRaises(ValueError):
            self.run_once(answer="yes")
        with patch.object(sys, "platform", "win32"), patch.object(sys, "stdin", io.StringIO("NEUTRAL 8\n")), \
                patch.dict(sys.modules, hid=self.device), redirect_stderr(io.StringIO()):
            self.assertEqual(operator.main(["run", "--ticket", str(self.ticket)]), 1)
        self.assertFalse((self.ticket / "claimed").exists())
        self.assertEqual(self.device.writes, [])

    def test_current_preflight_drift_blocks_all_settings(self):
        q = self.device.queries[0]
        self.device.active[q] = self.device.before[q][:-1] + b"\x03"
        with self.assertRaises(ValueError):
            self.run_once()
        self.assertEqual(self.device.settings, [])
        self.assertEqual(self.read_summary()["attemptedSettingWrites"], 0)

    def test_uncertain_band_stops_before_apply_without_retry(self):
        self.device.bad_return_at = 5
        with self.assertRaises(ValueError):
            self.run_once()
        result = self.read_summary()
        self.assertEqual((result["attemptedSettingWrites"], result["uncertainSetting"],
                          result["completedSubmissions"]), (5, 5, 4))
        self.assertEqual(len(self.device.settings), 5)
        self.assertFalse(self.device.applied)
        self.assertTrue((self.ticket / "settings.jsonl").is_file())
        self.assertFalse((self.ticket / "after").exists())
        with self.assertRaises(ValueError):
            self.run_once()
        self.assertEqual(len(self.device.settings), 5)

    def test_unexpected_input_stops_remaining_submissions(self):
        self.device.unsolicited_after = 8
        with self.assertRaises(ValueError):
            self.run_once()
        self.assertFalse(self.device.applied)
        self.assertEqual(self.read_summary()["completedSubmissions"], 8)

    def test_uncertain_apply_records_ninth_attempt_without_replay(self):
        self.device.bad_return_at = 9
        with self.assertRaises(ValueError):
            self.run_once()
        result = self.read_summary()
        self.assertEqual((result["uncertainSetting"], result["completedSubmissions"]), (9, 8))
        entries = [json.loads(line) for line in (self.ticket / "settings.jsonl").read_bytes().splitlines()]
        self.assertEqual([e["order"] for e in entries if e["phase"] == "attempt"], list(range(1, 10)))
        self.assertEqual(len(self.device.settings), 9)

    def test_incomplete_readback_preserves_evidence_without_another_write(self):
        self.device.drop_last_read = True
        with self.assertRaises(ValueError):
            self.run_once()
        self.assertEqual(self.read_summary()["completedSubmissions"], 9)
        partial = json.loads((self.ticket / "after" / "capture.json").read_bytes())
        self.assertEqual(partial["status"], "incomplete")
        self.assertEqual(len(self.device.settings), 9)

    def test_opaque_readback_difference_even_when_all_decoded_values_match(self):
        self.device.opaque_drift = True
        result = self.run_once()
        self.assertTrue(result["matchesExpectedState"])
        self.assertEqual(result["status"], "readback-mismatch")
        self.assertEqual(result["expectedReadbackDifferences"],
                         [dict(command="band", bandIndex=4, offsets=[62])])
        self.assertEqual(list(operator.describe_readback_differences(result["expectedReadbackDifferences"])),
                         ["期待値との差　第5段　その他の応答バイト（位置62）"])

    def test_original_first_band_among_seven_neutral_bands_is_named_in_summary(self):
        self.device.keep_first_band = True
        self.run_once()
        saved = self.read_summary()
        self.assertEqual(saved["status"], "readback-mismatch")
        self.assertEqual(list(operator.describe_readback_differences(saved["expectedReadbackDifferences"])),
                         ["期待値との差　第1段　係数5語、バンドゲイン"])
        self.assertEqual(saved["completedSubmissions"], 9)
        self.assertEqual(len(self.device.settings), 9)

    def test_transport_rejects_injected_setting(self):
        ref = checkpoint.load_checkpoint(self.reference)
        reports = neutral.build_plan(ref)
        for replacement in [bytes((1, 1)), bytes((1, 3, 2)), bytes((1, 15, 1, 7))]:
            corrupted = (*reports[:-1], replace(reports[-1], payload=replacement.ljust(63, b"\0")))
            with self.subTest(opcode=replacement[1]), self.assertRaises(ValueError):
                operator._apply(self.device, self.ticket, ref, corrupted, {}, self.waits.append)
        self.assertEqual(self.device.writes, [])

    def test_tampering_with_stored_bytes_cannot_reprogram_the_ticket(self):
        path = self.ticket / "plan.json"
        plan = json.loads(path.read_bytes())
        plan["reports"][-1]["payloadHex"] = bytes((1, 1)).ljust(63, b"\0").hex()
        path.unlink()
        baseline.save(path, baseline.encode(plan))
        with self.assertRaises(ValueError):
            self.run_once()
        self.assertEqual(self.device.writes, [])
