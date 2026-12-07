"""One manual slot selection after a zero-write reconstruction stop, using synthetic HID only."""

import unittest

from hardware_lab import checkpoint, reselect_after_rebuild_stop as operation
from tests import test_rebuild_neutral as fixtures
from tests.test_select_once import SELECT_SEVEN, SelectDevice


class ReselectAfterRebuildStopTests(unittest.TestCase):
    def setUp(self):
        prior = fixtures.RebuildNeutralTests()
        self.addCleanup(prior.doCleanups)
        prior.setUp()
        self.prior = prior
        self.assertEqual(prior.select(prior.factory.replies)["observedCondition"], "F7")
        prior.prepare()
        self.stopped = prior.ticket
        self.ticket = self.stopped.parent / "reselect-after-rebuild-stop"
        self.inputs = dict(selection=prior.selection, stopped=self.stopped, ticket=self.ticket)

    def stop_at_preflight(self, *, drift=False):
        device = self.prior.rebuild_device
        device.active = dict(self.prior.selection_device.before)
        if drift:
            key = device.queries[1]
            device.active[key] = device.active[key][:-1] + b"\x71"
        with self.assertRaisesRegex(ValueError, "differs"):
            self.prior.run_rebuild()
        self.assertEqual(device.settings, [])
        self.before = checkpoint.load_checkpoint(self.stopped / "before/capture.json")
        self.device = SelectDevice(self.before.report)

    def setup_selection(self, outcome):
        self.stop_at_preflight()
        self.assertEqual(operation.prepare(**self.inputs), self.ticket)
        for query, payload in zip(self.device.after, outcome, strict=True):
            self.device.after[query] = bytes([0x4b]) + payload

    def execute(self, answer=operation.CONFIRMATION):
        return operation.execute(self.device, **self.inputs, confirm=lambda _: answer, sleeper=lambda _: None)

    def test_selection_only_and_original_tickets_preserved(self):
        self.setup_selection(self.prior.factory.replies)
        records = [path for directory in (self.prior.selection, self.stopped)
                   for path in directory.rglob("*") if path.is_file()]
        old = {path: path.read_bytes() for path in records}
        with self.assertRaises(ValueError):
            self.execute("REBUILD N FROM F7")
        self.assertEqual(self.device.writes, [])
        self.assertFalse((self.ticket / "claimed").exists())
        result = self.execute()
        queries = list(self.device.before)
        self.assertEqual(self.device.writes, [*queries, SELECT_SEVEN, *queries])
        self.assertEqual((result["status"], result["observedCondition"]), ("readback-complete", "F7"))
        self.assertEqual(result["referenceSha256"], self.before.sha256)
        with self.assertRaises(ValueError):
            self.execute()
        self.assertEqual(self.device.writes.count(SELECT_SEVEN), 1)
        self.assertEqual({p: p.read_bytes() for p in old}, old)

    def test_classifies_all_neutral_bytes(self):
        self.setup_selection(self.prior.unity)
        result = self.execute()
        self.assertEqual((result["status"], result["observedCondition"]), ("readback-complete", "N"))
        after = checkpoint.load_checkpoint(self.ticket / "after/capture.json")
        self.assertEqual(after.replies, self.prior.unity)

    def test_opaque_live_preflight_change_stops_before_selection(self):
        self.setup_selection(self.prior.factory.replies)
        key = list(self.device.before)[4]
        self.device.before[key] = self.device.before[key][:-1] + b"\x72"
        with self.assertRaises(ValueError):
            self.execute()
        self.assertEqual(self.device.writes, list(self.device.before))
        self.assertFalse((self.ticket / "attempt.json").exists())

    def test_opaque_post_selection_change_stops_without_further_writes(self):
        self.setup_selection(self.prior.factory.replies)
        key = list(self.device.after)[2]
        self.device.set_after(key, 62, [0x73])
        result = self.execute()
        self.assertEqual((result["status"], result["observedCondition"]), ("readback-unclassified", None))
        self.assertEqual(self.device.writes, [*self.device.before, SELECT_SEVEN, *self.device.before])

    def test_unknown_zero_slot_bytes_in_prior_failed_preflight_rejected(self):
        self.stop_at_preflight(drift=True)
        with self.assertRaises(ValueError):
            operation.prepare(**self.inputs)
        self.assertFalse(self.ticket.exists())

    def test_prior_uncertain_write_blocks_reselection(self):
        self.prior.rebuild_device.bad_return_at = 1
        with self.assertRaisesRegex(ValueError, "Short submission"):
            self.prior.run_rebuild()
        self.assertEqual(len(self.prior.rebuild_device.settings), 1)
        with self.assertRaises(ValueError):
            operation.prepare(**self.inputs)
        self.assertFalse(self.ticket.exists())
