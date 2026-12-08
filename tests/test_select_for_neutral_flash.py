import unittest

from hardware_lab import baseline, select_for_neutral_flash as op
from tests import test_reselect_after_e as fixtures
from tests.test_select_once import SELECT_SEVEN


class SelectForNeutralFlashTests(unittest.TestCase):
    def setUp(self):
        self.case = fixtures.ReselectAfterETests()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.case.report["stage"] = "exp002-neutral-flash-baseline"
        self.source = self.case.ticket.parent / "current.json"
        baseline.save(self.source, baseline.encode(self.case.report))
        op.prepare(self.source, self.case.factory, self.case.neutral, ticket=self.case.ticket)

    def run_ticket(self, confirmation):
        return op.execute(self.case.device, ticket=self.case.ticket, confirm=lambda _: confirmation, sleeper=lambda _: None)

    def test_manual_one_selection_then_readback(self):
        from hardware_lab import checkpoint
        f7 = checkpoint.load_checkpoint(self.case.factory)
        device = self.case.device
        for key, reply in zip(device.after, f7.replies, strict=True):
            device.after[key] = bytes([baseline.REPORT_ID]) + reply
        result = self.run_ticket(op.CONFIRMATION)
        self.assertEqual(result["observedCondition"], "F7")
        self.assertEqual(device.writes, [*device.before, SELECT_SEVEN, *device.before])
        with self.assertRaises(ValueError):
            self.run_ticket(op.CONFIRMATION)

    def test_cancel_and_changed_preflight(self):
        with self.assertRaises(ValueError):
            self.run_ticket("")
        self.assertEqual(self.case.device.open_count, 0)
        device = self.case.device
        key = list(device.before)[1]
        device.before[key] = device.before[key][:-1] + b"\x42"
        with self.assertRaises(ValueError):
            self.run_ticket(op.CONFIRMATION)
        self.assertEqual(device.writes, list(device.before))
