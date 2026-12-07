"""Exercise post-E selection and F7-to-N reconstruction on simulated Marigold interfaces."""

from copy import deepcopy
from pathlib import Path
import tempfile
import unittest

from hardware_lab import baseline, checkpoint as cp, neutral, neutral_once, rebuild_neutral as rebuild, reselect_after_e
from tests.test_neutral import make_reference_report, simulated_reference
from tests.test_neutral_once import NeutralDevice
from tests.test_select_once import SelectDevice


class RebuildNeutralTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.selection, self.ticket = root / "select", root / "rebuild"
        factory = make_reference_report()
        self.enterContext(simulated_reference(factory))
        factory_path = root / "C.json"
        baseline.save(factory_path, baseline.encode(factory))
        self.factory = cp.load_checkpoint(factory_path)
        self.unity = neutral_once._expected_replies(self.factory, neutral.build_plan(self.factory))

        def save(stage, replies, digest):
            report = deepcopy(factory)
            report.update(stage=stage, referenceSha256=digest)
            for row, payload in zip(report["trace"][1::2], replies, strict=True):
                row["bytes"] = list(payload)
            report["state"] = cp._state(replies)
            path = root / (stage + ".json")
            baseline.save(path, baseline.encode(report))
            return path, report

        neutral_path, _ = save("d-first-band-after", self.unity, self.factory.sha256)
        initial = [bytearray(r) for r in self.factory.replies]
        initial[0][3] = 0
        for band in initial[1:9]:
            band[35] = 0
        observation, report = save("e-after-smartphone", initial, cp.load_checkpoint(neutral_path).sha256)
        reselect_after_e.prepare(observation, factory_path, neutral_path, ticket=self.selection)
        self.selection_device = SelectDevice(report)
        self.rebuild_device = NeutralDevice(factory)

    def select(self, replies):
        for key, rep in zip(self.selection_device.after, replies, strict=True):
            self.selection_device.after[key] = bytes([baseline.REPORT_ID]) + rep
        return reselect_after_e.execute(self.selection_device, ticket=self.selection,
                                       confirm=lambda _: reselect_after_e.CONFIRMATION, sleeper=lambda _: None)

    def prepare(self):
        return rebuild.prepare(selection=self.selection, ticket=self.ticket)

    def run_rebuild(self, answer=rebuild.CONFIRMATION):
        return rebuild.execute(self.rebuild_device, ticket=self.ticket, selection=self.selection,
                               confirm=lambda _: answer, sleeper=lambda _: None)

    def test_requires_verified_f7_and_separate_confirmation(self):
        with self.assertRaises(FileNotFoundError):
            self.prepare()
        self.assertEqual(self.select(self.factory.replies)["observedCondition"], "F7")
        self.prepare()
        with self.assertRaisesRegex(ValueError, "Cancelled"):
            self.run_rebuild("INSPECT CUSTOM 7")
        self.assertFalse((self.ticket / "claimed").exists())
        self.assertEqual(self.rebuild_device.settings, [])
        result = self.run_rebuild()
        self.assertEqual(result["status"], "readback-complete")
        self.assertEqual(result["comparisonToNeutral"]["equalPayloadBytes"], 693)
        self.assertEqual([frame[2] for frame in self.rebuild_device.settings], [9] * 8 + [10])
        self.assertEqual([frame[5] for frame in self.rebuild_device.settings[:8]], list(range(8)))
        self.assertEqual(result["completedSubmissions"], 9)
        with self.assertRaisesRegex(ValueError, "used"):
            self.run_rebuild()

    def test_already_neutral_after_selection_blocks_rebuild(self):
        self.assertEqual(self.select(self.unity)["observedCondition"], "N")
        with self.assertRaisesRegex(ValueError, "F7"):
            self.prepare()
        self.assertFalse(self.ticket.exists())

    def test_mismatched_device_preflight_stops_without_settings(self):
        self.select(self.factory.replies)
        self.prepare()
        key = self.rebuild_device.queries[4]
        self.rebuild_device.active[key] = self.rebuild_device.active[key][:-1] + b"\x07"
        with self.assertRaisesRegex(ValueError, "differs"):
            self.run_rebuild()
        self.assertEqual(self.rebuild_device.settings, [])

    def test_first_band_remaining_stops_without_automatic_followup(self):
        self.select(self.factory.replies)
        self.prepare()
        self.rebuild_device.keep_first_band = True
        result = self.run_rebuild()
        self.assertEqual(result["status"], "readback-mismatch")
        self.assertEqual(result["comparisonToNeutral"]["equalWords"], 35)
        self.assertEqual(result["completedSubmissions"], 9)
        self.assertEqual(len(self.rebuild_device.settings), 9)

    def test_short_submission_and_tampered_selection_result_stop(self):
        self.select(self.factory.replies)
        self.prepare()
        self.rebuild_device.bad_return_at = 2
        with self.assertRaisesRegex(ValueError, "Short submission"):
            self.run_rebuild()
        self.assertEqual(len(self.rebuild_device.settings), 2)
        self.assertFalse(self.rebuild_device.applied)
        result_path = self.selection / "result.json"
        result_path.write_bytes(result_path.read_bytes() + b" ")
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.prepare()
