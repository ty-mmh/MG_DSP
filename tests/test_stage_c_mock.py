from copy import deepcopy
from dataclasses import replace
import json
import unittest

from hardware_lab import candidate
from hardware_lab.stage_c_mock import run_mock
from tests import test_hardware_candidate as fixtures


class StageCMockTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.checkpoint = fixtures.synthetic_checkpoint()
        with fixtures.CandidateTests.simulated_trial(cls.checkpoint):
            cls.reports = candidate.build_candidate(cls.checkpoint)

    def run_trial(self, **options):
        return run_mock(self.checkpoint, self.reports, **options)

    def test_complete_model_matches_independent_target(self):
        before = deepcopy(self.checkpoint.state)
        result = self.run_trial()
        self.assertEqual(result["status"], "completed")
        self.assertEqual((result["attemptedReports"], result["completedReports"]), (13, 13))
        self.assertIsNone(result["failedAt"])
        comparison = result["comparison"]
        self.assertTrue(comparison["matchesExpected"])
        self.assertEqual((comparison["matchedExpectedWords"], comparison["matchedExpectedPeqFields"]), (40, 32))
        self.assertEqual((comparison["changedWords"], comparison["changedBandNumbers"]), (5, [2]))
        self.assertEqual(comparison["changedPeqFields"], [{"bandNumber": 2, "field": "gainDb"}])
        applied = result["appliedState"]
        self.assertEqual(set(applied), set(before))
        self.assertEqual((applied["slot"], applied["gain23Db"], applied["gain03Db"]), (7, -0.5, 0))
        self.assertEqual(applied["bands"][1]["words"], list(fixtures.synthetic_words(1321, 1.8, -3.6)))
        self.assertEqual(applied["bands"][1]["gainDb"], -922 / 256)
        self.assertEqual(applied["bands"], result["stagedBands"])
        self.assertEqual(result["flashState"], applied)
        json.dumps(result, allow_nan=False)
        applied["bands"][1]["words"][0] = 0
        self.assertNotEqual(result["flashState"], applied)
        self.assertNotEqual(result["stagedBands"], applied["bands"])
        self.assertEqual(before, self.checkpoint.state)

    def test_stop_before_apply_and_flash(self):
        for i in range(1, 14):
            with self.subTest(i=i):
                r = self.run_trial(fail_before=i)
                self.assertEqual(r["status"], "stopped-before")
                self.assertEqual((r["attemptedReports"], r["completedReports"], r["failedAt"]), (i - 1, i - 1, i))
                self.assertIsNone(r["flashState"])
                self.assertIsNone(r["possibleStates"])
        before_apply = self.run_trial(fail_before=10)
        self.assertEqual(before_apply["appliedState"]["bands"], self.checkpoint.state["bands"])
        self.assertEqual(before_apply["stagedBands"][1]["gainDb"], -922 / 256)
        after_apply = self.run_trial(fail_before=11)
        self.assertEqual(after_apply["appliedState"]["bands"], after_apply["stagedBands"])
        self.assertEqual(after_apply["appliedState"]["gain23Db"], 0)
        self.assertEqual(self.run_trial(fail_before=12)["appliedState"]["gain23Db"], -0.5)

    def test_uncertain_send_keeps_both_outcomes_without_resend(self):
        for i in range(1, 14):
            with self.subTest(i=i):
                r = self.run_trial(uncertain_after=i)
                self.assertEqual(r["status"], "uncertain-after")
                self.assertEqual((r["attemptedReports"], r["completedReports"], r["failedAt"]), (i, i - 1, i))
                before = self.run_trial(fail_before=i)
                after = self.run_trial(fail_before=i + 1) if i < 13 else self.run_trial()
                for name, expected in (("notAccepted", before), ("accepted", after)):
                    self.assertEqual(r["possibleStates"][name],
                                     {k: expected[k] for k in ("stagedBands", "appliedState", "flashState")})
        flash = self.run_trial(uncertain_after=13)["possibleStates"]
        self.assertIsNone(flash["notAccepted"]["flashState"])
        self.assertEqual(flash["accepted"]["flashState"], flash["accepted"]["appliedState"])

    def test_refuses_malformed_or_out_of_order_reports_before_first_attempt(self):
        for pos, offset in ((0, 3), (1, 4), (1, 5), (1, 7), (2, 28), (3, 33),
                            (1, 34), (1, 35), (9, 6), (10, 4), (11, 3), (12, 0), (12, 1), (12, 2), (12, 62)):
            with self.subTest(report=pos, offset=offset):
                reports = list(self.reports)
                damaged = bytearray(reports[pos].payload)
                damaged[offset] ^= 1
                reports[pos] = replace(reports[pos], payload=bytes(damaged))
                with self.assertRaises(ValueError):
                    run_mock(self.checkpoint, reports, fail_before=1)
        a = self.reports
        swapped = (a[0], a[2], a[1], *a[3:])
        for reports in (a[:-1], (*a, a[-1]), swapped, (replace(a[0], report_id=0), *a[1:]),
                        (replace(a[0], name="write-band"), *a[1:]),
                        (*a[:1], replace(a[1], band=False), *a[2:]),
                        (*a[:-1], replace(a[-1], payload=a[-1].payload[:-1]))):
            with self.assertRaises(ValueError):
                run_mock(self.checkpoint, reports)

    def test_fault_contract(self):
        for opts in ({"fail_before": 0}, {"fail_before": 14}, {"uncertain_after": True},
                     {"uncertain_after": 1.2}, {"fail_before": 3, "uncertain_after": 2}):
            with self.subTest(opts=opts), self.assertRaises(ValueError):
                self.run_trial(**opts)
