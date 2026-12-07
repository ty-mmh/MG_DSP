import hashlib
import json
from pathlib import Path
import shutil
import struct
import tempfile
import threading
import unittest

import numpy as np
from scipy import signal
from scipy.io import wavfile

from lab import engine
from tests.synthetic_diagnostic import write_synthetic_diagnostic


BASE = Path(__file__).resolve().parents[1] / "marigold-original-hardware.json"


class ProfileTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.fixture = write_synthetic_diagnostic(Path(temp.name) / "synthetic.json")
        cls.profile = engine.load_profile(cls.fixture)

    def test_capture_and_all_forty_words(self):
        raw = self.fixture.read_bytes()
        profile = self.profile
        self.assertEqual(profile.raw, raw)
        self.assertEqual(profile.sha256, hashlib.sha256(raw).hexdigest())
        self.assertEqual(sum(map(len, profile.words)), 40)
        replies = [r for r in profile.report["trace"] if r["direction"] == "rx" and r["command"] == "band"]
        for band, reply in zip(profile.words, replies, strict=True):
            self.assertEqual(struct.pack("<5i", *band), bytes(reply["bytes"][7:27]))
        with tempfile.TemporaryDirectory() as folder:
            engine.load_profile(self.fixture, folder)
            engine.load_profile(self.fixture, folder)
            archived, = Path(folder).glob("*")
            self.assertEqual(archived.read_bytes(), raw)

    def test_cascade_and_inverse(self):
        p = self.profile
        # Evaluate the raw difference equation directly, independently of scipy SOS conventions.
        hz = np.array([20, 60, 300, 1321, 4700, 15200, 20000])
        z = np.exp(-2j*np.pi*hz/96000)
        expected = np.ones_like(z)
        for b0, b1, b2, f1, f2 in p.words:
            expected *= (b0 + b1*z + b2*z*z) / (engine.Q30 - f1*z - f2*z*z)
        forward = signal.sosfreqz(p.forward, worN=hz, fs=96000)[1]
        inverse = signal.sosfreqz(p.inverse, worN=hz, fs=96000)[1]
        np.testing.assert_allclose(forward, expected, atol=1e-9)
        np.testing.assert_allclose(inverse * forward, 1, atol=1e-9)
        r = p.inspection
        self.assertLess(r["max_pole_radius"], 1)
        self.assertLess(r["max_zero_radius"], 1)
        self.assertAlmostEqual(r["inverse_max_db"], 12, places=2)
        self.assertLess(r["max_impulse_composite_error"], 1e-9)
        self.assertLess(r["impulse_tail_peak"], 1e-9)

    def test_corrupt_log_parameters_and_unstable_inverse_rejected(self):
        def unstable_first_section(d):
            # A unity PK numerator equal to its denominator, both with poles
            # exactly on the unit circle: reject even though H(z) would cancel.
            row = struct.pack("<5i", engine.Q30, 0, engine.Q30, 0, -engine.Q30)
            d["trace"][3]["bytes"][7:27] = row

        changes = [
            lambda d: d["trace"].pop(),
            lambda d: d["trace"][0]["bytes"].__setitem__(0, 1),
            lambda d: d["trace"][3].__setitem__("reportId", 0),
            lambda d: d["trace"][3]["bytes"].__setitem__(7, 256),
            lambda d: d["trace"][3]["bytes"].__setitem__(slice(7, 11), [0]*4),
            unstable_first_section,
            lambda d: d["eq"]["bands"][3].__setitem__("frequencyHz", 30),
            lambda d: d["deviceInterfaces"][0].__setitem__("productId", 0),
        ]
        with tempfile.TemporaryDirectory() as folder:
            f = Path(folder, "capture.json")
            for idx, change in enumerate(changes):
                d = json.loads(self.fixture.read_bytes())
                change(d)
                f.write_text(json.dumps(d), encoding="utf-8")
                with self.subTest(change=idx), self.assertRaises(ValueError):
                    engine.load_profile(f)

    @unittest.skipUnless(BASE.is_file(), "Private hardware capture not present")
    def test_local_hardware_baseline(self):
        profile = engine.load_profile(BASE)
        self.assertEqual(profile.sha256, "0657faee6de8ca3bfa17f8c44e5c2ce69eff2ba5b318b66d22ab7a207cd59946")
        self.assertAlmostEqual(profile.inspection["inverse_max_db"], 10.674, places=2)
        replies = [r for r in profile.report["trace"] if r["direction"] == "rx" and r["command"] == "band"]
        self.assertEqual(len(replies), 8)
        for band, reply in zip(profile.words, replies, strict=True):
            self.assertEqual(struct.pack("<5i", *band), bytes(reply["bytes"][7:27]))


@unittest.skipUnless(shutil.which("ffprobe") and shutil.which("ffmpeg"), "FFmpeg/FFprobe required")
class RenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.profile = engine.load_profile(write_synthetic_diagnostic(Path(temp.name) / "synthetic.json"))

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / "実験.wav"

    def test_native_rate_and_resampling(self):
        for fs in (44100, 48000, 96000, 192000):
            with self.subTest(rate=fs):
                t = np.arange(fs) / fs
                signal_in = (0.3*np.sin(2*np.pi*1000*t)).astype("float32")
                wavfile.write(self.path, fs, np.column_stack((signal_in, -signal_in)))
                track = engine.prepare_track(self.path, self.profile)
                self.addCleanup(track.close)
                np.testing.assert_array_equal(track.audio["source"][:, 0], signal_in)
                self.assertEqual(track.audio["flat"].shape, (engine.RATE, 2))
                self.assertEqual((track.source_rate, track.rate), (fs, engine.RATE))
                self.assertEqual(track.metadata["bit_depth"], 32)
                self.assertTrue(track.common_db < -13)
                gain = 10 ** (track.common_db / 20)
                reference = 0.3 * np.sin(2*np.pi*1000*np.arange(engine.RATE)/engine.RATE)
                # Exclude FIR extension at the clip boundaries for steady-state SRC error.
                np.testing.assert_allclose(track.audio["original"][256:-256, 0]/gain,
                                           reference[256:-256], atol=1e-4)
                np.testing.assert_allclose(track.audio["estimated_flat"], track.audio["original"],
                                           rtol=1e-5, atol=1e-6)
                track.close()

    def test_flac_decode_and_continuous_state_across_block(self):
        fs = engine.RATE
        t = np.arange(engine.BLOCK + fs // 2) / fs
        # A sweep overlapping a decaying harmonic and a late impulse across the chunk seam.
        left = 0.25 * signal.chirp(t, 35, t[-1], 16000, method="logarithmic")
        left += 0.1 * np.exp(-3*t) * (np.sin(2*np.pi*220*t) + np.sin(2*np.pi*440*t))
        left[engine.BLOCK - 1] += 0.4
        wavfile.write(self.path, fs, (left * 32768).astype("int16"))
        flac = self.path.with_suffix(".flac")
        engine._run(["ffmpeg", "-v", "error", "-i", str(self.path), str(flac)])
        track = engine.prepare_track(flac, self.profile)
        self.addCleanup(track.close)
        original = track.audio["source"][:, 0].astype("float64")
        full_inverse = signal.sosfilt(self.profile.inverse, original)
        gain = 10 ** (track.common_db / 20)
        np.testing.assert_allclose(track.audio["flat"][:, 0], full_inverse * gain, atol=1e-6)
        for tap in engine.HOST_TAPS:
            self.assertLessEqual(np.abs(track.audio[tap]).max(), engine.CEILING + 1e-6)
        self.assertEqual(track.metadata["codec"], "flac")

    def test_headroom_for_would_clip_nonfinite_and_cancel(self):
        fs = engine.RATE
        data = np.zeros((4096,), dtype="float32")
        data[5] = 7.0
        wavfile.write(self.path, fs, data)
        track = engine.prepare_track(self.path, self.profile)
        self.addCleanup(track.close)
        self.assertGreater(max(track.metadata["unattenuated_peaks"].values()), 1)
        self.assertLessEqual(max(np.abs(track.audio[k]).max() for k in engine.HOST_TAPS), engine.CEILING+1e-6)
        for bad in (np.nan, np.inf, -np.inf, 100.0):
            data[0] = bad
            wavfile.write(self.path, fs, data)
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                engine.prepare_track(self.path, self.profile)
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(InterruptedError):
            engine.prepare_track(self.path, self.profile, cancel)


if __name__ == "__main__":
    unittest.main()
