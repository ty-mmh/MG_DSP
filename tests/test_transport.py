from types import SimpleNamespace
import unittest

import numpy as np

from lab.transport import Transport


class TransportTests(unittest.TestCase):
    def setUp(self):
        a = np.full((96000, 2), 0.2, dtype=np.float32)
        self.t = Transport(SimpleNamespace(rate=96000, frames=len(a), audio={"original": a, "flat": -a}))
        self.buffer = np.zeros((960, 2), dtype=np.float32)
        self.gain = 10 ** (-24 / 20)

    def test_midstream_switch_stays_aligned_and_complementary(self):
        self.t.render(self.buffer)
        self.assertEqual(self.buffer[0, 0], 0)
        np.testing.assert_allclose(self.buffer[-1], .2 * self.gain)
        self.t.set_mode("flat")
        self.assertEqual(self.t.render(self.buffer), [(0, 960, 960)])
        self.assertLess(np.abs(np.diff(self.buffer[:, 0])).max(), 0.00002)
        self.assertGreater(self.buffer[-1, 0], 0)
        self.t.set_mode("original")
        first = self.buffer[-1, 0]
        self.t.render(self.buffer)
        self.assertLess(abs(first - self.buffer[0, 0]), 0.00002)
        self.t.set_mode("flat")
        for _ in range(3):
            self.t.render(self.buffer)
        np.testing.assert_allclose(self.buffer[-1], -.2 * self.gain)
        self.assertEqual(self.t.frame, 5760)

    def test_loop_boundary_tapers_and_position_wrap(self):
        self.t.set_loop((.02, .04))
        self.t.seek(.035)
        spans = self.t.render(self.buffer)
        self.assertEqual(spans, [(0, 3360, 480), (480, 1920, 480)])
        np.testing.assert_array_equal(self.buffer[[479, 480]], 0)
        self.assertEqual(self.t.frame, 2400)
        self.t.set_loop(None)
        self.t.seek(1)
        self.assertEqual(self.t.render(self.buffer), [])
        np.testing.assert_array_equal(self.buffer, 0)

    def test_enabling_loop_elsewhere_crossfades_from_old_position(self):
        self.t.render(self.buffer)
        previous = self.buffer[-1].copy()
        self.t.track.audio["original"][19200:] *= -1
        self.t.set_loop((.2, .25), playing=True)
        self.t.render(self.buffer)
        np.testing.assert_allclose(self.buffer[0], previous)
        np.testing.assert_allclose(self.buffer[-1], -previous)
        self.assertLess(np.max(np.abs(np.diff(self.buffer[:, 0]))), .0001)

    def test_volume_rejects_boost_and_nan_and_audio_is_fail_silent(self):
        for db in [float("nan"), 0.01, -81]:
            with self.assertRaises(ValueError):
                self.t.set_volume(db)
        for value in (np.inf, np.nan, 50):
            self.t.seek(0)
            self.t.track.audio["original"][800] = value
            with self.assertRaises(ValueError), np.errstate(invalid="ignore"):
                self.t.render(self.buffer)
            np.testing.assert_array_equal(self.buffer, 0)

    def test_steady_blocks_match_selected_pcm_through_loop_and_edges(self):
        rng = np.random.default_rng(12)
        for mode in ("original", "flat"):
            for tap in self.t.track.audio.values():
                tap[:] = rng.uniform(-0.3, 0.3, tap.shape).astype("float32")
            self.t.set_mode(mode)
            self.t.mix = float(mode == "flat")
            first, length = 9600, 8141
            self.t.set_loop((first/96000, (first+length)/96000))
            self.t.seek(first/96000)
            pos = 0
            for n in (960, 557, 1920, 19, 960, 4096, 191):
                block = np.empty((n, 2), dtype="float32")
                spans = self.t.render(block)
                indexes = np.arange(pos, pos+n) % length
                observed = np.concatenate([np.arange(start, start+count) for _, start, count in spans])
                np.testing.assert_array_equal(observed, first + indexes)
                expected = self.t.track.audio[mode][first + indexes] * self.gain
                envelope = np.minimum(np.minimum(indexes, length - 1 - indexes), 480) / 480
                expected *= envelope[:, None]
                np.testing.assert_array_equal(block, expected)
                pos += n

    def test_steady_callback_silences_whole_output_on_invalid_sample(self):
        self.t.render(self.buffer)
        first = self.t.frame
        for bad in (np.nan, -np.inf, np.inf, 2):
            for mode in ("original", "flat"):
                self.t.set_mode(mode)
                self.t.mix = float(mode == "flat")
                self.t.set_volume(0)
                self.t.level = 1
                self.t.track.audio[mode][first + 47, 1] = bad
                with self.subTest(mode=mode, bad=bad), self.assertRaises(ValueError):
                    self.t.render(self.buffer)
                self.assertEqual(self.t.frame, first)
                np.testing.assert_array_equal(self.buffer, 0.0)

    def test_reject_short_loop_and_clip_seek(self):
        with self.assertRaises(ValueError):
            self.t.set_loop((0, .009))
        self.t.set_loop((.2, .21))
        self.t.seek(9)
        self.assertEqual(self.t.frame, 20159)
        self.t.set_loop(None)
        self.t.seek(-4)
        self.assertEqual(self.t.frame, 0)
