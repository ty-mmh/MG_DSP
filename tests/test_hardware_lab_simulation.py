from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
import cmath
import math
from pathlib import Path
from unittest import TestCase, mock

from hardware_lab import simulation as sim


class SimulationTests(TestCase):
    def test_default_preview_and_explicit_confirmation(self):
        for args, phrase, code in (([], None, 0), (["--simulate", "normal"], "yes", 1),
                                   (["--simulate", "normal"], EOFError(), 1)):
            output = StringIO()
            with self.subTest(args=args, answer=phrase), redirect_stdout(output):
                with mock.patch("builtins.input", return_value=phrase,
                                side_effect=phrase if isinstance(phrase, Exception) else None) as prompt:
                    self.assertEqual(sim.main(args), code)
                    self.assertEqual(prompt.call_count, int(bool(args)))
                self.assertIn("模擬変更は0回", output.getvalue())
                self.assertIn("暗黙のFlash保存は未観測", output.getvalue())

    def test_cli_prints_risk_and_change_before_confirmation(self):
        output = StringIO()

        def confirm(_):
            self.assertIn("band[3] PK 4000 Hz", output.getvalue())
            self.assertIn("Custom旧値の喪失", output.getvalue())
            return sim.CONFIRMATION

        with redirect_stdout(output), mock.patch("builtins.input", side_effect=confirm):
            self.assertEqual(sim.main(["--simulate", "disconnect", "--band", "3",
                                       "--reconnect", "retained"]), 0)
        self.assertIn("直後の再読 判別不能", output.getvalue())
        self.assertIn("模擬再接続後の再読 目的値と一致", output.getvalue())

    def test_allowlist_and_uniqueness(self):
        t = sim.TARGET
        for candidates in [(), (t, t), (replace(t, vid=t.vid+1),),
                           (replace(t, pid=t.pid+1),), (replace(t, report_id=0),),
                           (replace(t, unit="other"),), (replace(t, interface="other"),)]:
            trial = sim.MockTrial(candidates)
            with self.subTest(candidates=candidates), self.assertRaises(ValueError):
                trial.preview()
            self.assertEqual(trial.attempts, 0)
        for index in (-1, 8, True):
            with self.subTest(band=index), self.assertRaises(ValueError):
                sim.MockTrial().preview(index)

    def test_stale_target_state_plan_or_confirmation_rejected(self):
        for case in ("reconnect", "different target", "ambiguous", "drift",
                     "superseded preview", "other instance", "decline"):
            trial = sim.MockTrial()
            preview = trial.preview()
            phrase = sim.CONFIRMATION
            if case == "reconnect":
                trial.reconnect(sim.TARGET, trial.state)
            if case == "different target":
                trial.targets = (replace(sim.TARGET, unit="other"),)
            if case == "ambiguous":
                trial.targets = (sim.TARGET, sim.TARGET)
            if case == "drift":
                trial.state = replace(trial.state, selection=7)
            if case == "superseded preview":
                trial.preview(3)
            if case == "other instance":
                preview = sim.MockTrial().preview()
            if case == "decline":
                phrase = ""
            with self.subTest(case=case), self.assertRaises(ValueError):
                trial.simulate_once(preview, phrase, sim.Scenario.NORMAL)
            self.assertEqual(trial.attempts, 0)
            self.assertIsNone(trial.pending)

    def test_readback_independent_of_receipt_and_no_repeat(self):
        for case, reply, result in (
            ("normal", "応答あり", sim.Match.INTENDED),
            ("rejected", "変更拒否", sim.Match.BASELINE),
            ("partial", "応答あり", sim.Match.PARTIAL),
            ("timeout-before", "応答なし", sim.Match.BASELINE),
            ("timeout-after", "応答なし", sim.Match.INTENDED),
            ("disconnect", "通信中に切断", sim.Match.UNKNOWN),
            ("unexpected", "応答あり", sim.Match.UNEXPECTED),
        ):
            with self.subTest(case=case):
                trial = sim.MockTrial()
                preview = trial.preview()
                self.assertEqual(trial.simulate_once(preview, sim.CONFIRMATION, case), reply)
                self.assertEqual(trial.readback(preview), result)
                with self.assertRaises(ValueError):
                    trial.simulate_once(preview, sim.CONFIRMATION, case)
                with self.assertRaises(ValueError):
                    trial.preview()
                self.assertEqual(trial.attempts, 1)

    def test_reconnect_compares_state_and_unit_independently(self):
        trial = sim.MockTrial()
        preview = trial.preview()
        trial.simulate_once(preview, sim.CONFIRMATION, "disconnect")
        for target, state, expected in (
            (sim.TARGET, preview.before, sim.Match.BASELINE),
            (sim.TARGET, preview.intended, sim.Match.INTENDED),
            (sim.TARGET, None, sim.Match.UNKNOWN),
            (sim.TARGET, replace(preview.intended, bands=preview.intended.bands[:-1]), sim.Match.UNKNOWN),
            (replace(sim.TARGET, unit="other"), preview.intended, sim.Match.UNKNOWN),
        ):
            with self.subTest(target=target, expected=expected):
                trial.reconnect(target, state)
                self.assertEqual(trial.readback(preview), expected)
                self.assertEqual(trial.attempts, 1)

    def test_compares_every_word_and_metadata(self):
        preview = sim.MockTrial().preview(4)
        intended = preview.intended
        for band_index, band in enumerate(intended.bands):
            for word_index, word in enumerate(band.words):
                words = list(band.words)
                words[word_index] = word + 123
                other = sim.with_band(intended, band_index, replace(band, words=tuple(words)))
                with self.subTest(band=band_index, word=word_index):
                    self.assertEqual(sim.classify(preview, sim.TARGET, other), sim.Match.UNEXPECTED)
            for name, val in (("hz", band.hz+1), ("q256", band.q256+1),
                              ("gain256", band.gain256+1), ("kind", "LS")):
                other = sim.with_band(intended, band_index, replace(band, **{name: val}))
                with self.subTest(band=band_index, field=name):
                    self.assertEqual(sim.classify(preview, sim.TARGET, other), sim.Match.UNEXPECTED)
        self.assertEqual(sim.classify(preview, sim.TARGET, replace(intended, selection=7)),
                         sim.Match.UNEXPECTED)

    def test_quantized_synthetic_candidates_at_their_design_rate(self):
        # Check all eight selectable synthetic PKs after integer quantization.
        for i in range(8):
            band = sim.MockTrial().preview(i).intended.bands[i]
            self.assertTrue(all(type(w) is int and -(1 << 31) <= w < 1 << 31 for w in band.words))
            b0, b1, b2, f1, f2 = (w / (1 << 30) for w in band.words)
            root = cmath.sqrt(f1*f1 + 4*f2)
            self.assertLess(max(abs((f1 + root)/2), abs((f1 - root)/2)), 1)

            def gain_db(hz):
                z = cmath.exp(-2j * math.pi * hz / 96000)
                h = (b0 + b1*z + b2*z*z) / (1 - f1*z - f2*z*z)
                return 20 * math.log10(abs(h))

            self.assertAlmostEqual(gain_db(band.hz), -1, places=5)
            self.assertLess(max(gain_db(hz) for hz in range(0, 48001, 10)), 1e-4)

    def test_player_and_work_have_no_direct_hardware_lab_entry(self):
        root = Path(__file__).resolve().parents[1]
        work = root / "Marigold-DSP-Experiment-Windows-v1.1.0"
        runtime = [root / "start.cmd", *(root / "lab").glob("*.py")]
        for pattern in ("*.mjs", "*.cmd", "*.py", "*.html"):
            runtime.extend(work.glob(pattern))
        for path in runtime:
            with self.subTest(entry=path.name):
                self.assertNotIn("hardware_lab", path.read_text(encoding="utf-8").lower())
