"""One manual selection after a second phone visit, using synthetic checkpoints and HID."""

import hashlib
import json
import unittest

from hardware_lab import baseline, checkpoint as cp, select_after_phone_return as operation
from tests import test_reselect_after_rebuild_stop
from tests.test_select_once import SELECT_SEVEN, SelectDevice


def resign(path, content):
    raw = baseline.encode(content)
    path.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    path.with_suffix(".sha256").write_text(f"{digest}  {path.name}\n", encoding="ascii")
    return digest


class SelectAfterPhoneReturnTests(unittest.TestCase):
    def setUp(self):
        chain = test_reselect_after_rebuild_stop.ReselectAfterRebuildStopTests()
        self.addCleanup(chain.doCleanups)
        chain.setUp()
        chain.setup_selection(chain.prior.factory.replies)
        self.assertEqual(chain.execute()["observedCondition"], "F7")
        root = chain.ticket.parent
        self.factory = chain.ticket / "after/capture.json"
        self.unity = chain.prior.unity
        self.initial = cp.load_checkpoint(self.factory).replies
        earlier_phone = root / "e-after-smartphone.json"
        phone_report = cp.load_checkpoint(earlier_phone).report
        neutral_device = SelectDevice(phone_report)
        for query, payload in zip(neutral_device.before, self.unity, strict=True):
            neutral_device.before[query] = bytes([baseline.REPORT_ID]) + payload
        folder, _ = cp.capture(neutral_device, earlier_phone, "exp002-baseline", root=root)
        self.neutral = folder / "capture.json"
        folder, _ = cp.capture(SelectDevice(phone_report), self.neutral,
                               "exp002-after-phone-comparison", root=root)
        self.returned = folder / "capture.json"
        self.ticket = root / "after-second-phone"
        self.inputs = dict(returned=self.returned, neutral=self.neutral, factory=self.factory, ticket=self.ticket)
        self.device = SelectDevice(phone_report)

    def prepare(self, replies):
        self.assertEqual(operation.prepare(**self.inputs), self.ticket)
        for query, payload in zip(self.device.after, replies, strict=True):
            self.device.after[query] = bytes([baseline.REPORT_ID]) + payload

    def execute(self, answer=None):
        return operation.execute(self.device, ticket=self.ticket,
                                 confirm=lambda _: operation.CONFIRMATION if answer is None else answer,
                                 sleeper=lambda _: None)

    def check_comparisons(self, ticket=None):
        if ticket is None:
            ticket = self.ticket
        after = cp.load_checkpoint(ticket / "after/capture.json")
        comparisons = json.loads((ticket / "reference-comparisons.json").read_bytes())
        self.assertEqual(comparisons["neutral"], cp.compare_checkpoints(cp.load_checkpoint(self.neutral), after))
        self.assertEqual(comparisons["factory"], cp.compare_checkpoints(cp.load_checkpoint(self.factory), after))
        for key, filename in (("planSha256", "plan.sha256"), ("resultSha256", "result.sha256")):
            self.assertEqual(comparisons[key], (ticket / filename).read_text().split()[0])

    def check_submissions(self):
        queries = list(self.device.before)
        self.assertEqual(len(queries), 11)
        self.assertEqual(self.device.writes, queries + [SELECT_SEVEN] + queries)

    def test_factory_return_and_one_selection_only(self):
        self.prepare(self.initial)
        with self.assertRaises(ValueError):
            self.execute("SELECT 7 AFTER STOP")
        self.assertEqual(self.device.open_count, 0)
        result = self.execute()
        self.assertEqual((result["status"], result["observedCondition"]), ("readback-complete", "F7"))
        self.assertEqual(cp.load_checkpoint(self.ticket / "after/capture.json").replies, self.initial)
        self.check_comparisons()
        self.check_submissions()
        with self.assertRaises(ValueError):
            operation.prepare(**self.inputs)
        with self.assertRaises(ValueError):
            self.execute()
        self.check_submissions()

    def test_neutral_return_compared_with_both_measured_checkpoints(self):
        self.prepare(self.unity)
        result = self.execute()
        self.assertEqual((result["status"], result["observedCondition"]), ("readback-complete", "N"))
        self.assertEqual(cp.load_checkpoint(self.ticket / "after/capture.json").replies, self.unity)
        self.check_submissions()
        self.check_comparisons()

    def test_opaque_post_selection_change_has_no_fallback(self):
        self.prepare(self.unity)
        self.device.set_after(list(self.device.after)[6], 62, [0x72])
        result = self.execute()
        self.assertEqual((result["status"], result["observedCondition"]), ("readback-unclassified", None))
        self.check_comparisons()
        self.check_submissions()

    def test_opaque_preflight_drift_blocks_all_settings(self):
        self.prepare(self.initial)
        key = list(self.device.before)[1]
        self.device.before[key] = self.device.before[key][:-1] + b"\x6e"
        with self.assertRaises(ValueError):
            self.execute()
        self.assertEqual(self.device.writes, list(self.device.before))
        self.assertFalse((self.ticket / "attempt.json").exists())

    def test_partial_post_read_does_not_retry_or_classify(self):
        self.prepare(self.initial)
        q = list(self.device.after)[4]
        self.device.after[q] = b""
        with self.assertRaises(ValueError):
            self.execute()
        self.assertEqual(self.device.writes, [*self.device.before, SELECT_SEVEN, *list(self.device.before)[:5]])
        self.assertFalse((self.ticket / "reference-comparisons.json").exists())
        with self.assertRaises(ValueError):
            self.execute()
        self.assertEqual(self.device.writes.count(SELECT_SEVEN), 1)

    def test_prior_ticket_and_checkpoints_cannot_be_reused(self):
        for substitutions in ({"ticket": self.factory.parents[1]}, {"neutral": self.factory},
                              {"returned": self.factory}):
            with self.subTest(substitutions=substitutions), self.assertRaises(ValueError):
                operation.prepare(**(self.inputs | substitutions))
        self.assertFalse(self.ticket.exists())

    def test_tampered_factory_result_blocks_operator_access(self):
        self.prepare(self.initial)
        result_path = self.factory.parents[1] / "result.json"
        result_path.write_bytes(result_path.read_bytes() + b" ")
        with self.assertRaises(ValueError):
            self.execute()
        self.assertEqual(self.device.open_count, 0)

    def test_validly_signed_but_unlinked_phone_report_is_rejected(self):
        report = cp.load_checkpoint(self.returned).report
        report["referenceSha256"] = cp.load_checkpoint(self.factory).sha256
        resign(self.returned, report)
        with self.assertRaises(ValueError):
            operation.prepare(**self.inputs)
        self.assertFalse(self.ticket.exists())

    def test_altered_opaque_neutral_reference_even_with_updated_link_is_rejected(self):
        neutral = cp.load_checkpoint(self.neutral).report
        returned = cp.load_checkpoint(self.returned).report
        neutral["trace"][3]["bytes"][62] ^= 1
        returned["referenceSha256"] = resign(self.neutral, neutral)
        resign(self.returned, returned)
        with self.assertRaises(ValueError):
            operation.prepare(**self.inputs)
        self.assertFalse(self.ticket.exists())

    def test_factory_result_must_actually_be_bound_to_the_measured_checkpoint(self):
        result_path = self.factory.parents[1] / "result.json"
        result = json.loads(result_path.read_bytes())
        result["afterSha256"] = cp.load_checkpoint(self.neutral).sha256
        resign(result_path, result)
        with self.assertRaises(ValueError):
            operation.prepare(**self.inputs)
        self.assertFalse(self.ticket.exists())

    def stop_and_capture_communication(self, *, drift=False):
        self.prepare(self.initial)
        queries = list(self.device.before)
        self.device.before[queries[7]] = b""  # slot, followed by bands 1 to 7
        with self.assertRaisesRegex(ValueError, "Missing or unexpected HID response"):
            self.execute()
        self.assertEqual(self.device.writes, queries[:8])
        self.assertFalse((self.ticket / "attempt.json").exists())
        self.followup = self.ticket.parent / "after-communication"
        sample = cp.load_checkpoint(self.returned)
        check_device = SelectDevice(sample.report)
        if drift:
            check_device.before[queries[7]] = check_device.before[queries[7]][:-1] + b"\x72"
        folder, _ = cp.capture(check_device, self.returned, "exp002-phone-selection-communication",
                               root=self.ticket.parent)
        self.assertEqual(check_device.writes, queries)
        self.communication = folder / "capture.json"
        self.device = SelectDevice(sample.report)

    def prepare_followup(self):
        return operation.prepare_followup(self.communication, stopped=self.ticket, ticket=self.followup)

    def execute_followup(self, answer):
        return operation.execute_followup(self.device, ticket=self.followup, confirm=lambda _: answer,
                                          sleeper=lambda _: None)

    def test_followup_requires_new_confirmation_and_compares_both_originals(self):
        self.stop_and_capture_communication()
        original = {p: p.read_bytes() for p in self.ticket.rglob("*") if p.is_file()}
        self.assertEqual(self.prepare_followup(), self.followup)
        for query, payload in zip(self.device.after, self.initial, strict=True):
            self.device.after[query] = bytes([baseline.REPORT_ID]) + payload
        with self.assertRaises(ValueError):
            self.execute_followup(operation.CONFIRMATION)
        self.assertEqual(self.device.open_count, 0)
        result = self.execute_followup(operation.FOLLOWUP_CONFIRMATION)
        self.assertEqual((result["status"], result["observedCondition"]), ("readback-complete", "F7"))
        self.assertEqual(result["referenceSha256"], cp.load_checkpoint(self.communication).sha256)
        self.check_submissions()
        self.check_comparisons(self.followup)
        with self.assertRaises(ValueError):
            self.execute_followup(operation.FOLLOWUP_CONFIRMATION)
        with self.assertRaises(ValueError):
            self.prepare_followup()
        self.check_submissions()
        self.assertEqual({p: p.read_bytes() for p in original}, original)

    def test_followup_rejects_opaque_drift_in_independent_communication_read(self):
        self.stop_and_capture_communication(drift=True)
        with self.assertRaises(ValueError):
            self.prepare_followup()
        self.assertFalse(self.followup.exists())

    def test_followup_rejects_prior_setting_attempt(self):
        self.stop_and_capture_communication()
        baseline.save(self.ticket / "attempt.json", baseline.encode({"selection": 7}))
        with self.assertRaises(ValueError):
            self.prepare_followup()
        self.assertFalse(self.followup.exists())
