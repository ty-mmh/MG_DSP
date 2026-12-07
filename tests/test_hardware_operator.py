import argparse
import json
import subprocess
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock

from hardware_lab.operator import load_checkpoint, make_plan, preview, record


class OfficialOperationTicketTests(unittest.TestCase):
    def setUp(self):
        band = dict(frequencyHz=1100, q=0.75, typeCode=2, gainDb=-2.125)
        self.checkpoint = ("a" * 64, "2026-12-07T00:00:00Z", dict(slot=0, bands=[band] * 8))
        self.args = argparse.Namespace(slot=None, ui_slot=None, pk=2, ui_pk=list(map(Decimal, ("900", "1", "-2.5"))),
                                       flash="unknown", profile="Test UI")

    def test_ui_and_readback_banks_remain_independent(self):
        plan = make_plan(self.args, self.checkpoint)
        self.assertEqual(plan["intendedChange"]["afterDb"], "-3.5")
        self.assertEqual(plan["intendedChange"]["readbackAtSameIndex"]["gainDb"], -2.125)
        self.assertFalse(plan["intendedChange"]["matchesReadbackAtUiPrecision"])
        with tempfile.TemporaryDirectory() as tmp, self.assertRaisesRegex(ValueError, "画面値"):
            record(plan, Path(tmp), Mock(return_value="ONE"))
        self.assertIn("元へ戻せない", preview(plan))

    def test_slot_choice_must_be_distinct_and_identified(self):
        self.args.pk, self.args.ui_pk, self.args.ui_slot = None, None, 0
        for slot in (0, -1, 8):
            self.args.slot = slot
            with self.assertRaises(ValueError):
                make_plan(self.args, self.checkpoint)
        self.args.slot = 1
        self.assertEqual(make_plan(self.args, self.checkpoint)["intendedChange"]["before"], 0)
        self.args.ui_slot = 2
        with self.assertRaises(ValueError):
            make_plan(self.args, self.checkpoint)

    def test_limits_checked_before_recording(self):
        for value in ("-5.1", "NaN", "Infinity"):
            self.args.ui_pk[2] = Decimal(value)
            with self.assertRaises(ValueError):
                make_plan(self.args, self.checkpoint)

    def test_separate_save_consent_no_overwrite_no_assumed_outcome(self):
        self.args.flash = "inseparable"
        self.args.ui_pk = list(map(Decimal, ("1100", "0.8", "-2.1")))
        plan = make_plan(self.args, self.checkpoint)
        self.assertTrue(plan["intendedChange"]["matchesReadbackAtUiPrecision"])
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            for prompts in (["ONE"], ["SAVE", ""]):
                with self.assertRaises(ValueError):
                    record(plan, folder, Mock(side_effect=prompts))
                self.assertEqual(list(folder.iterdir()), [])
            path = record(plan, folder, Mock(side_effect=["SAVE", "ONE"]))
            original = path.read_bytes()
            with self.assertRaises(FileExistsError):
                record(plan, folder, Mock(side_effect=["SAVE", "ONE"]))
            self.assertEqual(original, path.read_bytes())
            self.assertIsNone(json.loads(original)["observedOutcome"])

    def test_checkpoint_requires_intact_pair_and_prechange_stage(self):
        import hashlib

        with tempfile.TemporaryDirectory() as tmp:
            capture = Path(tmp) / "capture.json"
            capture.write_bytes(b'{"format":"exp-001-hid-readback","status":"complete","stage":"baseline"}')
            sidecar = capture.with_suffix(".sha256")
            sidecar.write_text("0" * 64 + "  capture.json")
            with self.assertRaisesRegex(ValueError, "checksum"):
                load_checkpoint(capture)
            sidecar.write_text(hashlib.sha256(capture.read_bytes()).hexdigest() + "  capture.json")
            with self.assertRaisesRegex(ValueError, "pre-change"):
                load_checkpoint(capture)

    def test_complete_mock_readback_opens_preview_and_rejects_piped_approval(self):
        from hardware_lab import baseline
        from tests.synthetic_diagnostic import write_synthetic_diagnostic
        from tests.test_hardware_lab_baseline import MockHid

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ref = write_synthetic_diagnostic(root / "ref.json")
            source = json.loads(ref.read_bytes())
            device = source["deviceInterfaces"][source["targetInterfaceIndex"]]
            device["productName"] = "MOONDROP Marigold"
            device["collections"][0].update(usagePage=12, usage=1)
            ref.write_bytes(baseline.encode(source))
            run, _ = baseline.acquire(MockHid(source["trace"]), ref, "pre-change", root / "runs")
            cmd = [sys.executable, "-X", "utf8", "-m", "hardware_lab.operator", str(run / "capture.json"),
                   "--profile", "Synthetic", "--slot", "1", "--ui-slot", str(source["eq"]["slot"])]
            for extra, expected in (([], 0), (["--record"], 1)):
                result = subprocess.run(cmd + extra, input="ONE\n", capture_output=True, encoding="utf8")
                self.assertEqual(result.returncode, expected, result.stderr)
                self.assertIn("全8バンド", result.stdout)
                if extra:
                    self.assertIn("対話端末", result.stderr)
