"""Single selection change using fabricated checkpoints and a synthetic HID transport."""

from contextlib import redirect_stderr
import io
import json
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from hardware_lab import baseline, checkpoint, select_once
from tests.test_hardware_checkpoint import synthetic_report
from tests.test_hardware_lab_baseline import MockHid


SELECT_SEVEN = bytes([0x4B, 0x01, 0x0F, 0x01, 0x07]) + bytes(59)


def reference_report():
    report = synthetic_report()
    report.update(format=checkpoint.FORMAT, stage="c-preflight", referenceSha256="0" * 64)
    report["trace"][1]["bytes"][3] = 0
    for i in (19, 21):
        report["trace"][i]["bytes"][3:5] = [0, 0]
    report["state"].update(slot=0, gain03Db=0.0, gain23Db=0.0)
    return report


class SelectDevice(MockHid):
    def __init__(self, report):
        super().__init__(report["trace"])
        target = dict(report["target"]["device"])
        target["path"] = target["path"].encode("utf-8")
        self.target = target
        self.targets = [target]
        pairs = zip(report["trace"][::2], report["trace"][1::2], strict=True)
        self.before = {bytes([75] + tx["bytes"]): bytes([75] + rx["bytes"]) for tx, rx in pairs}
        self.after = dict(self.before)
        self.slot_query, *_, self.pre_gain_query = self.before
        self.set_after(self.slot_query, 3, [7])
        self.setting_result = 64
        self.on_setting = None
        self.pending = None
        self.selection_sent = False
        self.open_count = 0

    def set_after(self, query, payload_offset, value):
        packet = bytearray(self.after[query])
        start = 1 + payload_offset
        packet[start:start + len(value)] = bytes(value)
        self.after[query] = bytes(packet)

    def open_path(self, path):
        super().open_path(path)
        self.open_count += 1

    def write(self, packet):
        packet = bytes(packet)
        self.writes.append(packet)
        if packet == SELECT_SEVEN:
            self.selection_sent = True
            if self.on_setting:
                self.on_setting()
            if isinstance(self.setting_result, Exception):
                raise self.setting_result
            return self.setting_result
        replies = self.after if self.selection_sent else self.before
        self.pending = replies[packet]   # An unrecognized write is a test failure.
        return len(packet)

    def read(self, size, timeout):
        packet, self.pending = self.pending, None
        return packet or b""


class SelectOnceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.report = reference_report()
        self.reference = self.root / "capture.json"
        baseline.save(self.reference, baseline.encode(self.report))
        self.ticket = select_once.prepare(self.reference, root=self.root / "tickets")
        self.device = SelectDevice(self.report)

    def execute(self, response="SELECT 7", device=None):
        return select_once.execute(device or self.device, self.ticket,
                                   confirm=lambda _: response, sleeper=lambda _: None)

    def test_only_fixed_request_once_then_eleven_queries_with_independent_readback(self):
        # Inject a gain and opaque band-byte change in the firmware response, without writing either.
        self.device.set_after(self.device.pre_gain_query, 3, struct.pack("<h", -192))
        band_query = list(self.device.before)[1]
        self.device.set_after(band_query, 35, [7])
        result = self.execute()
        queries = list(self.device.before)
        self.assertEqual(result["status"], "readback-complete")
        self.assertEqual(result["attemptedSettingWrites"], 1)
        self.assertEqual(self.device.writes, queries + [SELECT_SEVEN] + queries)
        self.assertEqual(self.device.open_count, 1)
        self.assertTrue(self.device.closed)
        before = checkpoint.load_checkpoint(self.ticket / "before" / "capture.json")
        after = checkpoint.load_checkpoint(self.ticket / "after" / "capture.json")
        self.assertEqual(before.replies, checkpoint.load_checkpoint(self.reference).replies)
        self.assertEqual(after.state["gain23Db"], -0.75)
        diff = result["comparison"]
        self.assertEqual(diff["readableFields"], dict(slot=[0, 7], gain03Db=[0, 0], gain23Db=[0, -0.75]))
        self.assertEqual((diff["equalWords"], diff["equalMetadataBands"]), (40, 8))
        self.assertEqual(diff["raw"][1]["changedPayloadOffsets"], [35])
        self.assertEqual(json.loads((self.ticket / "result.json").read_bytes()), result)
        self.assertTrue((self.ticket / "result.sha256").is_file())

    def test_confirmation_is_explicit(self):
        with self.assertRaises(ValueError):
            self.execute(response="yes")
        self.assertNotIn(SELECT_SEVEN, self.device.writes)
        self.assertEqual(self.device.open_count, 0)
        self.assertFalse((self.ticket / "claimed").exists())

    def test_cli_refuses_piped_confirmation(self):
        # Install only the synthetic backend so a regression cannot open actual hardware.
        with patch.dict(sys.modules, hid=self.device), patch.object(sys, "platform", "win32"), \
                patch.object(sys, "stdin", io.StringIO("SELECT 7\n")), \
                patch.object(select_once, "RUNS", self.ticket.parent), redirect_stderr(io.StringIO()):
            status = select_once.main(["run", "--ticket", str(self.ticket)])
        self.assertEqual(status, 1)
        self.assertEqual(self.device.open_count, 0)
        self.assertFalse((self.ticket / "claimed").exists())

    def test_unchanged_post_slot_is_reported_and_does_not_trigger_resend(self):
        self.device.after = dict(self.device.before)
        result = self.execute()
        self.assertEqual(result["status"], "readback-selection-mismatch")
        self.assertEqual(result["comparison"]["readableFields"]["slot"], [0, 0])
        self.assertEqual(result["comparison"]["equalPayloadBytes"], 693)
        self.assertEqual(self.device.writes.count(SELECT_SEVEN), 1)

    def test_nonzero_reference_cannot_authorize_a_zero_to_seven_operation(self):
        self.report["state"]["slot"] = 7
        self.report["trace"][1]["bytes"][3] = 7
        other = self.root / "different-reference.json"
        baseline.save(other, baseline.encode(self.report))
        with self.assertRaises(ValueError):
            select_once.prepare(other, root=self.root / "other-tickets")

    def test_changed_live_response_stops_before_select_even_if_decoded_values_still_match(self):
        key = list(self.device.before)[2]
        payload = bytearray(self.device.before[key])
        payload[-1] ^= 1
        self.device.before[key] = bytes(payload)
        with self.assertRaises(ValueError):
            self.execute()
        self.assertNotIn(SELECT_SEVEN, self.device.writes)

    def test_different_interface_stops_before_sending(self):
        self.device.target["serial_number"] = "different-synthetic-unit"
        with self.assertRaises(ValueError):
            self.execute()
        self.assertEqual(self.device.writes, [])

    def test_same_ticket_cannot_send_when_in_flight_or_after_completion(self):
        def competing_operator():
            second = SelectDevice(self.report)
            with self.assertRaises((ValueError, OSError)):
                self.execute(device=second)
            self.assertNotIn(SELECT_SEVEN, second.writes)

        self.device.on_setting = competing_operator
        self.execute()
        competing_operator()
        self.assertEqual(self.device.writes.count(SELECT_SEVEN), 1)

    def test_disconnect_during_setting_never_retries_or_assumes_unchanged(self):
        self.device.setting_result = OSError("Synthetic disconnect after submission")
        with self.assertRaises((OSError, ValueError)):
            self.execute()
        self.assertEqual(self.device.writes, list(self.device.before) + [SELECT_SEVEN])
        self.assertTrue((self.ticket / "claimed").exists())
        result = json.loads((self.ticket / "result.json").read_bytes())
        self.assertEqual((result["selectionSubmission"], result["attemptedSettingWrites"]), ("uncertain", 1))
        self.assertFalse((self.ticket / "after" / "capture.json").is_file())
        self.assertTrue(self.device.closed)

    def test_post_read_timeout_preserves_partial_evidence_and_stops(self):
        self.device.after[self.device.pre_gain_query] = b""
        with self.assertRaises((ValueError, OSError)):
            self.execute()
        self.assertEqual(self.device.writes, list(self.device.before) + [SELECT_SEVEN] + list(self.device.before))
        after = self.ticket / "after" / "capture.json"
        self.assertEqual(json.loads(after.read_bytes())["status"], "incomplete")
        with self.assertRaises(ValueError):
            checkpoint.load_checkpoint(after)

    def test_short_setting_submission_is_terminal(self):
        self.device.setting_result = 63
        with self.assertRaises((ValueError, OSError)):
            self.execute()
        self.assertEqual(self.device.writes.count(SELECT_SEVEN), 1)
        self.assertEqual(self.device.writes[-1], SELECT_SEVEN)
        self.assertTrue((self.ticket / "claimed").exists())
