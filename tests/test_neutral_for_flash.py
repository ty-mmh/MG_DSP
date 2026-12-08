"""Simulated selection-to-neutral handoff for the neutral Flash experiment."""

from pathlib import Path
import tempfile
import unittest

from hardware_lab import baseline as base, checkpoint as cp, neutral, neutral_once
from hardware_lab import neutral_for_flash as operation, select_for_neutral_flash as select
from tests.test_neutral import make_reference_report, simulated_reference
from tests.test_neutral_once import NeutralDevice
from tests.test_select_once import SelectDevice


class NeutralForFlashTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.selection = self.root / "selection"
        self.ticket = self.root / "neutral"
        template = make_reference_report()
        self.enterContext(simulated_reference(template))
        self.factory = self.root / "C.json"
        base.save(self.factory, base.encode(template))
        factory = cp.load_checkpoint(self.factory)
        self.n_replies = neutral_once._expected_replies(factory, neutral.build_plan(factory))
        self.f7_replies = factory.replies
        read_device = SelectDevice(template)
        for key, payload in zip(read_device.before, self.n_replies, strict=True):
            read_device.before[key] = bytes([base.REPORT_ID]) + payload
        d, _ = cp.capture(read_device, self.factory, "d-first-band-after", root=self.root)
        self.neutral = d / "capture.json"
        device = SelectDevice(template)
        initial = [bytearray(p) for p in self.f7_replies]
        initial[0][3] = 0
        for band in initial[1:9]:
            band[35] = 0
        for key, payload in zip(device.before, initial, strict=True):
            device.before[key] = bytes([base.REPORT_ID]) + payload
        d, _ = cp.capture(device, self.neutral, "exp002-neutral-flash-baseline", root=self.root)
        self.reference = d / "capture.json"
        select.prepare(self.reference, self.factory, self.neutral, ticket=self.selection)
        self.device = NeutralDevice(template)

    def select(self, replies):
        device = SelectDevice(cp.load_checkpoint(self.reference).report)
        for key, payload in zip(device.after, replies, strict=True):
            device.after[key] = bytes([base.REPORT_ID]) + payload
        return select.execute(device, ticket=self.selection, confirm=lambda _: select.CONFIRMATION,
                              sleeper=lambda _: None)

    def prepare(self):
        return operation.prepare(selection=self.selection, reference=self.reference, factory=self.factory,
                                 neutral=self.neutral, ticket=self.ticket)

    def execute(self, answer=operation.CONFIRMATION):
        return operation.execute(self.device, ticket=self.ticket, confirm=lambda _: answer, sleeper=lambda _: None)

    def test_correct_receipt_nine_settings_no_flash_and_no_reuse(self):
        self.select(self.f7_replies)
        self.prepare()
        with self.assertRaisesRegex(ValueError, "Cancelled"):
            self.execute(select.CONFIRMATION)
        self.assertEqual(self.device.writes, [])
        receipt = self.execute()
        self.assertEqual(receipt["status"], "readback-complete")
        self.assertEqual((receipt["attemptedSettingWrites"], receipt["completedSubmissions"]), (9, 9))
        self.assertEqual([packet[2] for packet in self.device.settings], [9] * 8 + [10])
        after = cp.load_checkpoint(self.ticket / "after" / "capture.json")
        self.assertEqual(after.stage, "exp002-neutral-flash-neutral-after")
        self.assertEqual(after.replies, self.n_replies)
        self.assertEqual(receipt["afterSha256"], after.sha256)
        self.assertEqual(receipt["comparisonToNeutral"]["equalPayloadBytes"], 693)
        self.assertEqual(operation._load(self.ticket)[0]["flashWrites"], 0)
        with self.assertRaisesRegex(ValueError, "used"):
            self.execute()
        self.assertEqual(len(self.device.settings), 9)

    def test_selection_must_have_produced_factory_peq(self):
        self.assertEqual(self.select(self.n_replies)["observedCondition"], "N")
        with self.assertRaisesRegex(ValueError, "F7"):
            self.prepare()
        self.assertFalse(self.ticket.exists())

    def test_preflight_drift_submits_zero_settings(self):
        self.select(self.f7_replies)
        self.prepare()
        query = self.device.queries[-1]
        self.device.active[query] = self.device.active[query][:-1] + b"\x02"
        with self.assertRaisesRegex(ValueError, "Current state differs"):
            self.execute()
        self.assertEqual(self.device.settings, [])
        self.assertFalse((self.ticket / "after").exists())

    def test_partial_neutral_is_preserved_as_mismatch(self):
        self.select(self.f7_replies)
        self.prepare()
        self.device.keep_first_band = True
        receipt = self.execute()
        self.assertEqual(receipt["status"], "readback-mismatch")
        self.assertEqual(receipt["comparisonToNeutral"]["equalWords"], 35)
        self.assertEqual(len(self.device.settings), 9)
