"""Exercise one F7-to-N rebuild after a stopped rebuild and a separate manual reselection."""

import hashlib
import json
import unittest
from unittest.mock import patch

from hardware_lab import checkpoint, rebuild_neutral as operation
from tests import test_rebuild_neutral, test_reselect_after_rebuild_stop
from tests.test_first_band_once import refresh_state, set_band
from tests.test_neutral import make_reference_report
from tests.test_neutral_once import NeutralDevice


class RebuildAfterFollowupTests(unittest.TestCase):
    def setUp(self):
        source = make_reference_report()
        set_band(source, 0, 60, 0.1, -5.1)
        refresh_state(source)
        chain = test_reselect_after_rebuild_stop.ReselectAfterRebuildStopTests()
        self.addCleanup(chain.doCleanups)
        with patch.object(test_rebuild_neutral, "make_reference_report", return_value=source):
            chain.setUp()
        self.chain = chain
        self.ticket = chain.ticket.parent / "rebuild-after-followup"
        self.inputs = dict(selection=chain.prior.selection, stopped=chain.stopped,
                           reselection=chain.ticket, ticket=self.ticket)

    def select(self, replies):
        self.chain.setup_selection(replies)
        self.assertEqual(self.chain.execute()["status"], "readback-complete")
        self.latest = checkpoint.load_checkpoint(self.chain.ticket / "after/capture.json")
        self.device = NeutralDevice(self.latest.report)

    def prepare(self):
        self.select(self.chain.prior.factory.replies)
        self.assertEqual(operation.prepare_followup(**self.inputs), self.ticket)

    def execute(self, answer=None):
        if answer is None:
            answer = operation.FOLLOWUP_CONFIRMATION
        return operation.execute_followup(self.device, **self.inputs, confirm=lambda _: answer, sleeper=lambda _: None)

    def test_only_confirmed_followup_rebuild_and_keep_previous_evidence(self):
        self.prepare()
        previous = {p: p.read_bytes() for folder in (self.chain.stopped, self.chain.ticket,
                                                      self.chain.prior.selection)
                    for p in folder.rglob("*") if p.is_file()}
        with self.assertRaises(ValueError):
            self.execute(operation.CONFIRMATION)
        self.assertEqual(self.device.writes, [])
        self.assertFalse((self.ticket / "claimed").exists())
        result = self.execute()
        self.assertEqual(result["status"], "readback-complete")
        self.assertEqual(result["referenceSha256"], self.latest.sha256)
        after = checkpoint.load_checkpoint(self.ticket / "after/capture.json")
        self.assertEqual(after.replies, self.chain.prior.unity)
        self.assertEqual(self.device.writes, self.device.queries + self.device.settings + self.device.queries)
        self.assertEqual([p[2] for p in self.device.settings], [9] * 8 + [10])
        self.assertEqual([p[5] for p in self.device.settings[:8]], list(range(8)))
        old_count = len(self.device.writes)
        with self.assertRaises(ValueError):
            self.execute()
        self.assertEqual(len(self.device.writes), old_count)
        self.assertEqual({p: p.read_bytes() for p in previous}, previous)

    def test_first_60_hz_band_retained_is_not_a_neutral_result(self):
        self.prepare()
        self.device.keep_first_band = True
        result = self.execute()
        self.assertEqual(result["status"], "readback-mismatch")
        after = checkpoint.load_checkpoint(self.ticket / "after/capture.json")
        self.assertEqual(after.state["bands"][0]["frequencyHz"], 60)
        self.assertEqual(after.replies[1], self.latest.replies[1])
        self.assertEqual(after.replies[2:], self.chain.prior.unity[2:])
        self.assertEqual(result["comparisonToNeutral"]["equalWords"], 35)
        self.assertEqual(len(self.device.settings), 9)

    def test_mismatched_live_state_stops_without_settings(self):
        self.prepare()
        key = self.device.queries[0]
        packet = bytearray(self.device.active[key])
        packet[4] = 0
        self.device.active[key] = bytes(packet)
        with self.assertRaises(ValueError):
            self.execute()
        self.assertEqual(self.device.writes, self.device.queries)
        self.assertFalse((self.ticket / "after").exists())
        self.assertEqual(json.loads((self.ticket / "result.json").read_bytes())["attemptedSettingWrites"], 0)

    def test_neutral_readback_after_reselection_blocks_followup(self):
        self.select(self.chain.prior.unity)
        with self.assertRaises(ValueError):
            operation.prepare_followup(**self.inputs)
        path = self.chain.ticket / "result.json"
        mislabeled = json.loads(path.read_bytes())
        mislabeled["observedCondition"] = "F7"
        raw = json.dumps(mislabeled).encode("utf-8")
        path.write_bytes(raw)
        path.with_suffix(".sha256").write_text(f"{hashlib.sha256(raw).hexdigest()}  {path.name}\n", encoding="ascii")
        with self.assertRaises(ValueError):
            operation.prepare_followup(**self.inputs)
        self.assertFalse(self.ticket.exists())

    def test_previous_f7_and_changed_followup_receipt_cannot_authorize_rebuild(self):
        self.select(self.chain.prior.factory.replies)
        replaced = dict(self.inputs, reselection=self.chain.prior.selection)
        with self.assertRaises(ValueError):
            operation.prepare_followup(**replaced)
        path = self.chain.ticket / "result.json"
        path.write_bytes(path.read_bytes() + b" ")
        with self.assertRaises(ValueError):
            operation.prepare_followup(**self.inputs)
        self.assertFalse(self.ticket.exists())
