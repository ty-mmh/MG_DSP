"""Synthetic 60 Hz follow-up; no hardware, private capture, or HID backend."""

from contextlib import redirect_stderr
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import io
from itertools import count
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


class FirstBandFixture(unittest.TestCase):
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


class FirstBandOnceTests(FirstBandFixture):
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


class FirstBandFollowupTests(FirstBandFixture):
    def clock(self, minute):
        start = datetime(2026, 1, 1, 12, minute, tzinfo=timezone.utc)
        ticks = count()
        return patch.object(baseline, "now", side_effect=lambda: (
            start + timedelta(milliseconds=next(ticks))
        ).isoformat(timespec="milliseconds"))

    def stop_before_settings(self, query=6):
        # Query 0 is selection, 1..8 are bands 1..8.
        self.device.active[self.device.queries[query]] = b""
        with self.clock(1), self.assertRaises(ValueError):
            self.execute()
        self.assertEqual(self.device.settings, [])

    def communication(self, minute=2, device=None):
        with self.clock(minute):
            run, _ = checkpoint.capture(device or NeutralDevice(self.partial), self.reference,
                                        "d-first-band-communication", root=self.root / "communication")
        return run / "capture.json"

    def prepare_followup(self, communication):
        return operator.prepare_followup(communication, root=self.root)

    def execute_followup(self, followup, device, confirm=None):
        return operator.execute(device, followup, confirm=confirm or (lambda _: operator.CONFIRMATION),
                                sleeper=lambda _: None)

    def test_new_ticket_freshly_confirmed_after_zero_settings_and_matching_reads(self):
        self.stop_before_settings()
        initial_files = {p: p.read_bytes() for p in self.ticket.rglob("*") if p.is_file()}
        communication = self.communication()
        followup = self.prepare_followup(communication)
        device = NeutralDevice(self.partial)
        self.assertNotEqual(self.ticket, followup)
        self.assertEqual(self.ticket.parent, followup.parent)
        with self.assertRaises(ValueError):
            self.execute_followup(followup, device, lambda _: "")
        self.assertFalse(device.writes)
        self.assertFalse((followup / "claimed").exists())
        result = self.execute_followup(followup, device)
        self.assertEqual(result["status"], "readback-complete")
        band, apply = device.settings
        self.assertEqual(band[0:6], bytes([75, 1, 9, 33, 0, 0]))
        self.assertEqual(apply, bytes([75, 1, 10, 4, 0, 0, 255, 255]) + bytes(56))
        self.assertEqual(device.writes, device.queries + [band, apply] + device.queries)
        self.assertEqual(initial_files, {p: p.read_bytes() for p in self.ticket.rglob("*") if p.is_file()})
        self.assertFalse((self.ticket / "after").exists())

    def test_communication_before_failure_does_not_authorize_another_attempt(self):
        too_early = self.communication(minute=0)
        self.stop_before_settings()
        with self.assertRaises(ValueError):
            self.prepare_followup(too_early)

    def test_changed_communication_reply_disallows_new_ticket(self):
        self.stop_before_settings()
        device = NeutralDevice(self.partial)
        key = device.queries[1]
        device.active[key] = device.active[key][:-1] + b"\x55"
        diff = self.communication(device=device)
        with self.assertRaises(ValueError):
            self.prepare_followup(diff)

    def test_partial_communication_journal_cannot_be_used_as_a_success(self):
        self.stop_before_settings()
        device = NeutralDevice(self.partial)
        device.active[device.queries[6]] = b""
        with self.assertRaises(ValueError):
            self.communication(device=device)
        partial, = (self.root / "communication").glob("*/capture.json")
        self.assertEqual(json.loads(partial.read_bytes())["status"], "incomplete")
        with self.assertRaises(ValueError):
            self.prepare_followup(partial)

    def test_communication_must_reference_original_delayed_capture(self):
        self.stop_before_settings()
        original = self.communication()
        other = self.root / "unrelated.json"
        report = json.loads(original.read_bytes())
        report["referenceSha256"] = "0" * 64
        baseline.save(other, baseline.encode(report))
        with self.assertRaises(ValueError):
            self.prepare_followup(other)

    def test_different_failure_location_is_outside_this_followup(self):
        self.stop_before_settings(query=3)
        with self.assertRaises(ValueError):
            self.prepare_followup(self.communication())

    def test_unknown_initial_band_outcome_is_not_a_zero_write_failure(self):
        self.device.bad_return_at = 1
        with self.clock(1), self.assertRaises(ValueError):
            self.execute()
        self.assertEqual(self.summary()["uncertainSetting"], 1)
        with self.assertRaises(ValueError):
            self.prepare_followup(self.communication())

    def test_completed_initial_settings_cannot_authorize_a_second_ticket(self):
        with self.clock(1):
            self.execute()
        self.assertEqual(len(self.device.settings), 2)
        with self.assertRaises(ValueError):
            self.prepare_followup(self.communication())

    def test_prepared_ticket_revalidates_initial_zero_writes_before_confirming(self):
        self.stop_before_settings()
        followup = self.prepare_followup(self.communication())
        (self.ticket / "settings.jsonl").write_text('{"phase":"attempt","order":1}\n', encoding="utf-8")
        device = NeutralDevice(self.partial)
        with self.assertRaises(ValueError):
            self.execute_followup(followup, device)
        self.assertFalse(device.writes)

    def test_fresh_live_preflight_must_match_even_after_successful_communication(self):
        self.stop_before_settings()
        followup = self.prepare_followup(self.communication())
        device = NeutralDevice(self.partial)
        query = device.queries[-1]
        device.active[query] = device.active[query][:-1] + b"\x77"
        with self.assertRaises(ValueError):
            self.execute_followup(followup, device)
        self.assertEqual(device.settings, [])
        self.assertEqual(json.loads((followup / "result.json").read_bytes())["attemptedSettingWrites"], 0)

    def test_competing_confirmations_share_one_separate_claim(self):
        self.stop_before_settings()
        successful_reads = self.communication()
        followup = self.prepare_followup(successful_reads)
        outer, inner = NeutralDevice(self.partial), NeutralDevice(self.partial)

        def second_confirmation(_):
            self.execute_followup(followup, inner)
            return operator.CONFIRMATION

        with self.assertRaises((FileExistsError, ValueError)):
            self.execute_followup(followup, outer, second_confirmation)
        self.assertEqual(outer.writes, [])
        self.assertEqual(len(inner.settings), 2)
        with self.assertRaises((FileExistsError, ValueError)):
            self.prepare_followup(successful_reads)
