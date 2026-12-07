"""Single-section trials on an in-memory device, including opaque reply bytes."""

from copy import deepcopy
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from hardware_lab import baseline, checkpoint as cp, decomposition_once as op, neutral, neutral_once
from tests.test_neutral import make_reference_report, simulated_reference
from tests.test_neutral_once import NeutralDevice


class DecompositionOnceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        factory = make_reference_report()
        self.enterContext(simulated_reference(factory))
        self.factory = self.save("factory", factory)
        f = cp.load_checkpoint(self.factory)
        self.neutral_report = self.capture(factory, "d-first-band-after", f.sha256,
                                           neutral_once._expected_replies(f, neutral.build_plan(f)))
        self.neutral = self.save("neutral", self.neutral_report)
        e = deepcopy(self.neutral_report)
        e.update(stage="e-after-smartphone", referenceSha256=cp.load_checkpoint(self.neutral).sha256)
        self.e = self.save("e", e)
        self.device = NeutralDevice(e)
        self.root = self.root / "tickets"

    def save(self, name, report):
        path = self.root / (name + ".json")
        path.parent.mkdir(exist_ok=True)
        baseline.save(path, baseline.encode(report))
        return path

    @staticmethod
    def capture(template, stage, reference_digest, replies):
        report = deepcopy(template)
        report.update(stage=stage, referenceSha256=reference_digest)
        for row, received in zip(report["trace"][1::2], replies, strict=True):
            row["bytes"] = list(received)
        report["state"] = cp._state(replies)
        return report

    def prepare(self, start="N", end="S1", reference=None):
        return op.prepare(self.factory, self.neutral, self.e, start, end, reference or self.e, root=self.root)

    def execute(self, ticket, start="N", end="S1", device=None):
        return op.execute(device or self.device, ticket, confirm=lambda _: f"APPLY {start} TO {end}",
                          sleeper=lambda _: None)

    def test_all_eight_independent_round_trips_preserve_every_other_reply(self):
        current_n = self.e
        for band in range(1, 9):
            with self.subTest(band=band):
                condition = f"S{band}"
                ticket = self.prepare(end=condition, reference=current_n)
                result = self.execute(ticket, end=condition)
                self.assertEqual((result["status"], result["expectedEqualPayloadBytes"]), ("readback-complete", 693))
                actual = cp.load_checkpoint(ticket / "after/capture.json")
                expected = list(cp.load_checkpoint(self.neutral).replies)
                expected[band] = cp.load_checkpoint(self.factory).replies[band]
                self.assertEqual(actual.replies, tuple(expected))
                band_payload = (bytes((75, 1, 9, 33, 0, band-1, 0, 0)) + expected[band][7:34] +
                                bytes((0, 7)) + bytes(27))
                apply = bytes((75, 1, 10, 4, 0, 0, 255, 255)) + bytes(56)
                self.assertEqual(self.device.writes, self.device.queries + [band_payload, apply] + self.device.queries)
                reverse = self.prepare(condition, "N", ticket / "after/capture.json")
                simulated = NeutralDevice(actual.report)
                self.execute(reverse, condition, "N", simulated)
                self.assertEqual(len(simulated.settings), 2)
                self.assertEqual(simulated.settings[0][5], band-1)
                self.assertEqual(cp.load_checkpoint(reverse / "after/capture.json").replies,
                                 cp.load_checkpoint(self.neutral).replies)
                current_n = reverse / "after/capture.json"
                self.device = NeutralDevice(self.neutral_report)

    def test_post_phone_slot_zero_cannot_issue_ticket_or_use_old_neutral(self):
        f = cp.load_checkpoint(self.factory)
        obs = cp.load_checkpoint(self.e)
        replies = list(f.replies)
        replies[0] = replies[0][:3] + bytes([0]) + replies[0][4:]
        for i in range(1, 9):
            replies[i] = replies[i][:35] + bytes([0]) + replies[i][36:]
        observed = self.capture(obs.report, obs.stage, obs.report["referenceSha256"], replies)
        self.e = self.save("actual-e", observed)
        for ref in (self.e, self.neutral):
            with self.assertRaises(ValueError):
                self.prepare(reference=ref)
        e_sha = cp.load_checkpoint(self.e).sha256
        fresh = self.capture(self.neutral_report, "exp002-baseline", e_sha,
                             cp.load_checkpoint(self.neutral).replies)
        self.assertTrue(self.prepare(reference=self.save("fresh", fresh)).is_dir())
        fresh["referenceSha256"] = "0"*64
        with self.assertRaises(ValueError):
            self.prepare(reference=self.save("unrelated", fresh))

    def test_refuses_transition_and_other_bindings(self):
        for start, end in (("N", "N"), ("S1", "S2"), ("N", "F7"), ("F7", "N")):
            with self.subTest(start=start, end=end), self.assertRaises(ValueError):
                self.prepare(start, end)
        e = cp.load_checkpoint(self.e)
        report = deepcopy(e.report)
        report["target"]["device"]["path"] += "-other"
        self.e = self.save("other", report)
        with self.assertRaises(ValueError):
            self.prepare()

    def test_rejects_edited_ticket_with_valid_sidecar(self):
        ticket = self.prepare()
        plan = json.loads((ticket / "plan.json").read_bytes())
        plan["reports"][0]["payloadHex"] = plan["reports"][1]["payloadHex"]
        (ticket / "plan.json").unlink()
        baseline.save(ticket / "plan.json", baseline.encode(plan))
        with self.assertRaises(ValueError):
            self.execute(ticket)
        self.assertFalse(self.device.writes)

    def test_transport_rechecks_only_named_band_and_apply(self):
        ticket = self.prepare()
        plan = json.loads((ticket / "plan.json").read_bytes())
        pos = 4
        first = bytearray.fromhex(plan["reports"][0]["payloadHex"])
        first[pos] = 5
        plan["reports"][0]["payloadHex"] = first.hex(" ")
        with self.assertRaises(ValueError):
            op._submit(self.device, ticket, plan, {}, lambda _: None)
        self.assertFalse(self.device.writes)

    def reselection(self, condition):
        initial = cp.load_checkpoint(self.e)
        e_report = deepcopy(initial.report)
        e_report["trace"][1]["bytes"][3] = 0
        e_report["state"] = cp._state([bytes(row["bytes"]) for row in e_report["trace"][1::2]])
        self.e = self.save("alternate-e", e_report)
        e_sha = cp.load_checkpoint(self.e).sha256
        trial = self.root / "reselect"
        after = trial / "after/capture.json"
        after.parent.mkdir(parents=True)
        goal = initial.replies if condition == "N" else cp.load_checkpoint(self.factory).replies
        after_report = self.capture(initial.report, "exp002-select-after", e_sha, goal)
        baseline.save(after, baseline.encode(after_report))
        baseline.save(trial / "plan.json", baseline.encode(dict(format="mg-dsp.exp002.reselect-after-e.v1",
                      factorySha256=cp.load_checkpoint(self.factory).sha256,
                      neutralSha256=cp.load_checkpoint(self.neutral).sha256, observationSha256=e_sha)))
        baseline.save(trial / "result.json", baseline.encode(dict(status="readback-complete",
                      afterSha256=cp.load_checkpoint(after).sha256, referenceSha256=e_sha,
                      observedCondition=condition, attemptedSettingWrites=1, selectionSubmission="submitted")))
        return after

    def test_reselection_can_establish_a_new_measured_neutral_control(self):
        self.assertTrue(self.prepare(reference=self.reselection("N")).is_dir())

    def test_reselected_f7_is_analysis_evidence_and_cannot_start_a_neutral_trial(self):
        after = self.reselection("F7")
        sample, observation, factory, unity = map(cp.load_checkpoint, (after, self.e, self.factory, self.neutral))
        args = (after, sample, observation, factory, unity)
        op.validate_measured_condition(*args, "F7", factory.replies)
        with self.assertRaises(ValueError):
            self.prepare(reference=after)
        with self.assertRaises(ValueError):
            self.prepare("F7", "N", after)
        with self.assertRaises(ValueError):
            op.validate_measured_condition(*args, "N", factory.replies)
        result_path = after.parent.parent / "result.json"
        result = json.loads(result_path.read_bytes())
        result["observedCondition"] = "N"
        result_path.unlink()
        baseline.save(result_path, baseline.encode(result))
        for wrong_label in ("N", "F7"):
            with self.subTest(label=wrong_label), self.assertRaises(ValueError):
                op.validate_measured_condition(*args, wrong_label, factory.replies)

    def test_decline_or_piped_stdin_does_not_claim(self):
        ticket = self.prepare()
        with self.assertRaises(ValueError):
            op.execute(self.device, ticket, confirm=lambda _: "")
        with patch.object(op.sys, "stdin", io.StringIO("APPLY N TO S1\n")):
            self.assertEqual(op.main(["run", "--ticket", str(ticket)]), 1)
        self.assertFalse((ticket / "claimed").exists())
        self.assertFalse(self.device.writes)

    def test_busy_device_does_not_consume_confirmation_or_send(self):
        ticket = self.prepare()
        with op._device_lock(self.root), self.assertRaises(OSError):
            self.execute(ticket)
        self.assertFalse((ticket / "claimed").exists())
        self.assertFalse(self.device.writes)

    def test_preflight_unknown_byte_stops_before_settings(self):
        ticket = self.prepare()
        key = self.device.queries[8]
        self.device.active[key] = self.device.active[key][:-1] + bytes([8])
        with self.assertRaises(ValueError):
            self.execute(ticket)
        self.assertFalse(self.device.settings)
        self.assertEqual(json.loads((ticket / "result.json").read_bytes())["preflightComparison"]["equalPayloadBytes"], 692)
        with self.assertRaises(ValueError):
            self.execute(ticket)

    def test_opaque_collateral_change_blocks_listening_and_reverse(self):
        ticket = self.prepare()
        self.device.opaque_drift = True
        result = self.execute(ticket)
        self.assertEqual((result["status"], result["expectedEqualPayloadBytes"]), ("readback-mismatch", 692))
        self.assertEqual(result["expectedReadbackDifferences"], [dict(command="band", bandIndex=4, offsets=[62])])
        with self.assertRaises(ValueError):
            self.prepare("S1", "N", ticket / "after/capture.json")
        self.assertEqual(len(self.device.settings), 2)

    def test_missing_after_read_preserves_incomplete_attempt_and_used_ticket(self):
        ticket = self.prepare()
        self.device.drop_last_read = True
        with self.assertRaises(ValueError):
            self.execute(ticket)
        self.assertEqual(json.loads((ticket / "after/capture.json").read_bytes())["status"], "incomplete")
        self.assertEqual(json.loads((ticket / "result.json").read_bytes())["completedSubmissions"], 2)
        with self.assertRaises(ValueError):
            self.prepare()
        self.assertEqual(len(self.device.settings), 2)

    def test_short_write_to_band_is_not_retried_or_applied(self):
        ticket = self.prepare()
        other_band = self.prepare(end="S2")
        self.device.bad_return_at = 1
        with self.assertRaises(ValueError):
            self.execute(ticket)
        result = json.loads((ticket / "result.json").read_bytes())
        self.assertEqual((result["attemptedSettingWrites"], result["uncertainSetting"], result["completedSubmissions"]),
                         (1, 1, 0))
        self.assertEqual(len(self.device.settings), 1)
        self.assertFalse(self.device.applied)
        self.assertFalse((ticket / "after").exists())
        second = NeutralDevice(self.neutral_report)
        with self.assertRaises(FileExistsError):
            self.execute(other_band, "N", "S2", second)
        self.assertFalse(second.writes)

    def test_new_manual_return_after_zero_write_preflight_timeout(self):
        outbound = self.prepare()
        self.execute(outbound)
        start = outbound / "after/capture.json"
        si = cp.load_checkpoint(start)
        failed = self.prepare("S1", "N", start)

        def recheck():
            device = NeutralDevice(si.report)
            run, _ = cp.capture(device, start, "exp002-recheck", root=self.root / "reads")
            self.assertEqual(device.settings, [])
            return run / "capture.json"

        too_early = recheck()
        with self.assertRaises(FileNotFoundError):
            self.prepare("S1", "N", too_early)
        broken = NeutralDevice(si.report)
        broken.active[broken.queries[6]] = b""
        with self.assertRaises(ValueError):
            self.execute(failed, "S1", "N", broken)
        self.assertEqual(broken.settings, [])
        with self.assertRaisesRegex(ValueError, "follow"):
            self.prepare("S1", "N", too_early)
        new_read, another_read = recheck(), recheck()
        retry = self.prepare("S1", "N", new_read)
        other = self.prepare("S1", "N", another_read)
        self.assertFalse((retry / "claimed").exists())
        current = NeutralDevice(si.report)
        outcome = self.execute(retry, "S1", "N", current)
        self.assertEqual((outcome["status"], len(current.settings)), ("readback-complete", 2))
        self.assertEqual(cp.load_checkpoint(retry / "after/capture.json").replies, cp.load_checkpoint(self.neutral).replies)
        with self.assertRaises(FileExistsError):
            self.execute(other, "S1", "N", NeutralDevice(si.report))

    def test_recheck_cannot_follow_uncertain_setting(self):
        outbound = self.prepare()
        self.execute(outbound)
        start = outbound / "after/capture.json"
        si = cp.load_checkpoint(start)
        returning = self.prepare("S1", "N", start)
        device = NeutralDevice(si.report)
        device.bad_return_at = 1
        with self.assertRaises(ValueError):
            self.execute(returning, "S1", "N", device)
        run, _ = cp.capture(NeutralDevice(si.report), start, "exp002-recheck", root=self.root / "reads")
        with self.assertRaises((FileNotFoundError, ValueError)):
            self.prepare("S1", "N", run / "capture.json")
