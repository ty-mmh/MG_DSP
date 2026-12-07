from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from hardware_lab import baseline, checkpoint as cp, neutral, neutral_once, reselect_after_e as resume
from tests.test_neutral import make_reference_report, simulated_reference
from tests.test_select_once import SelectDevice


class ReselectAfterETests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.ticket = root / "ticket"
        template = make_reference_report()
        self.enterContext(simulated_reference(template))

        def save(name, report):
            path = root / (name + ".json")
            baseline.save(path, baseline.encode(report))
            return path

        self.factory = save("factory", template)
        factory = cp.load_checkpoint(self.factory)
        self.neutral_replies = neutral_once._expected_replies(factory, neutral.build_plan(factory))

        def capture(stage, replies, ref):
            result = deepcopy(template)
            result.update(stage=stage, referenceSha256=ref, startedAt="2026-12-08T02:00:00+09:00",
                          endedAt="2026-12-08T02:00:00+09:00")
            for row, payload in zip(result["trace"][1::2], replies, strict=True):
                row["bytes"] = list(payload)
            result["state"] = cp._state(replies)
            return result

        self.neutral = save("neutral", capture("d-first-band-after", self.neutral_replies, factory.sha256))
        initial = [bytearray(r) for r in factory.replies]
        initial[0][3] = 0
        for band in initial[1:9]:
            band[35] = 0
        self.report = capture("e-after-smartphone", initial, cp.load_checkpoint(self.neutral).sha256)
        self.observation = save("observation", self.report)
        self.device = SelectDevice(self.report)

    def prepare(self):
        return resume.prepare(self.observation, self.factory, self.neutral, ticket=self.ticket)

    def execute(self, confirmation=resume.CONFIRMATION):
        return resume.execute(self.device, ticket=self.ticket, confirm=lambda _: confirmation, sleeper=lambda _: None)

    def test_full_neutral_readback_and_one_selection(self):
        self.prepare()
        for key, rep in zip(self.device.after, self.neutral_replies, strict=True):
            self.device.after[key] = bytes([baseline.REPORT_ID]) + rep
        result = self.execute()
        self.assertEqual((result["observedCondition"], result["attemptedSettingWrites"]), ("N", 1))
        self.assertEqual(len(self.device.writes), 23)
        with self.assertRaisesRegex(ValueError, "used"):
            self.execute()

    def test_unknown_bytes_after_selection_stop_without_restore(self):
        self.prepare()
        result = self.execute()
        self.assertIsNone(result["observedCondition"])
        self.assertEqual((result["status"], len(self.device.writes)), ("readback-unclassified", 23))

    def test_cancellation_does_not_touch_device(self):
        self.prepare()
        with self.assertRaisesRegex(ValueError, "Cancelled"):
            self.execute("")
        self.assertEqual(self.device.open_count, 0)
        self.assertFalse((self.ticket / "claimed").exists())

    def test_refuse_unknown_e_byte(self):
        self.report["trace"][3]["bytes"][55] ^= 1
        self.observation = self.observation.with_name("changed.json")
        baseline.save(self.observation, baseline.encode(self.report))
        with self.assertRaisesRegex(ValueError, "693 bytes"):
            self.prepare()
