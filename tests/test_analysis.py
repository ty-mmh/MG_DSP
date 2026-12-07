import math
import json
from types import SimpleNamespace
import unittest
from threading import Event
from unittest.mock import patch

import numpy as np
from scipy.signal import chirp

from lab.analyzer import Settings, analyze, spectrum_cell, validate_preferences


class AnalyzerTests(unittest.TestCase):
    def setUp(self):
        self.rate, self.n = 8192, 1024
        self.t = np.arange(8192) / self.rate
        self.s = Settings(self.n, 128, 720, 880)
        tone = np.sin(2 * np.pi * 800 * self.t)
        self.stereo = np.column_stack((tone / 2, tone / 4))

    def measure(self, array=None, **kwargs):
        return analyze(self.stereo if array is None else array, self.rate,
                       0.0625, 0.8125, self.s, **kwargs)

    def test_hann_stereo_peak_rms_band_energy_and_times(self):
        m = self.measure(focus=.3828)
        self.assertEqual(m.freq[np.argmax(m.spectrum)], 800)
        self.assertAlmostEqual(m.spectrum.max(), -6.02059991)
        self.assertAlmostEqual(m.peak_db, -6.02059991)
        self.assertAlmostEqual(m.rms_db, -9.03089987)
        np.testing.assert_allclose(m.band_db, m.rms_db)
        self.assertAlmostEqual(m.spectrum_time, .375)
        self.assertAlmostEqual(self.measure(channel=1).spectrum.max(), -12.04119983)
        self.assertAlmostEqual(self.measure(gain=.5).peak_db, -12.04119983)

    def test_complete_windows_and_unpooled_cursor_in_grouped_display(self):
        a = self.measure(max_columns=4)
        b = self.measure()
        self.assertEqual(a.nframes, b.nframes)
        self.assertEqual(a.frames_per_column, 11)
        self.assertEqual(a.heat.shape, (4, 513))
        np.testing.assert_allclose(a.heat[:, 100], -6.02059991, atol=1e-5)
        np.testing.assert_allclose(a.band_db, np.repeat(b.band_db[0], 4))
        actual = spectrum_cell(self.stereo, self.rate, .8125, 803, self.s,
                               start=.0625, end=.8125)
        self.assertEqual(actual[:2], (.75, 800))
        self.assertAlmostEqual(actual[2], -6.02059991)

    def test_sweep_impulse_harmonics(self):
        harmonic = .2 * np.sin(2*np.pi*800*self.t) + .1 * np.sin(2*np.pi*1600*self.t)
        m = self.measure(harmonic[:, None])
        self.assertAlmostEqual(m.spectrum[100]-m.spectrum[200], 6.02059991)
        impulse = np.zeros_like(self.t)
        impulse[1024] = .9
        imp = self.measure(impulse[:, None])
        self.assertAlmostEqual(imp.peak_db, 20*math.log10(.9))
        self.assertAlmostEqual(imp.rms_db, 20*math.log10(.9/math.sqrt(6144)))
        sweep = chirp(self.t, 200, 1, 3000)[:, None]
        start = self.measure(sweep, focus=.15)
        end = self.measure(sweep, focus=.72)
        self.assertLess(start.freq[np.argmax(start.spectrum)], end.freq[np.argmax(end.spectrum)])

    def test_decaying_sine_and_shared_scaling(self):
        decaying = self.stereo * np.exp(-4*self.t[:, None])
        a = self.measure(decaying)
        b = self.measure(decaying, gain=.25)
        centers = (a.time_edges[:-1] + a.time_edges[1:]) / 2
        self.assertAlmostEqual(np.polyfit(centers, a.band_db, 1)[0], -80/math.log(10), places=6)
        np.testing.assert_allclose(b.band_db - a.band_db, 20*math.log10(.25))
        np.testing.assert_allclose(b.heat[:,100]-a.heat[:,100], 20*math.log10(.25), atol=1e-5)

    def test_dc_nyquist_and_silence(self):
        for frame, i in ((np.ones_like(self.t), 0), ((-1.)**np.arange(len(self.t)), -1)):
            self.assertAlmostEqual(self.measure(frame[:,None]).spectrum[i], 0.)
        a = self.measure(np.zeros_like(self.stereo))
        self.assertTrue(np.isneginf(a.heat).all())
        self.assertEqual(a.rms_db, -np.inf)

    def test_invalid_ranges_nonfinite_and_empty_band(self):
        with self.assertRaises(ValueError):
            analyze(self.stereo, self.rate, .25, .26, self.s)
        with self.assertRaises(ValueError):
            analyze(self.stereo, self.rate, 0, .5, Settings(1024, 1025))
        invalid = self.stereo.copy()
        invalid[1040, 0] = np.nan
        with self.assertRaises(ValueError):
            self.measure(invalid)
        narrow = analyze(self.stereo, self.rate, 0, .5, Settings(1024, 128, 731, 732))
        self.assertTrue(np.isnan(narrow.band_db).all())

    def test_absolute_selection_times_with_two_native_rates(self):
        at_96k = np.zeros((96000, 1))
        at_48k = np.zeros((48000, 1))
        for a, rate in ((at_96k,96000), (at_48k,48000)):
            a[round(.32*rate)] = .8
            m = analyze(a, rate, .25, .4, Settings())
            i = np.argmax(m.wave_max)
            self.assertLessEqual(m.wave_edges[i], .32)
            self.assertGreaterEqual(m.wave_edges[i+1], .32)

    def test_zoomed_waveform_uses_samples_even_below_one_fft_window(self):
        samples = np.array([.1, .2, .6, -.3], dtype="f4")[:, None]
        m = analyze(samples, self.rate, 1/self.rate, 3/self.rate, self.s, waveform_only=True)
        np.testing.assert_allclose(m.wave_edges, np.array([1,2,3])/self.rate)
        np.testing.assert_allclose(m.wave_min, [.2, .6])
        np.testing.assert_allclose(m.wave_max, [.2, .6])
        self.assertAlmostEqual(m.rms_db, 20*math.log10(math.sqrt(.2)), places=6)

    def test_fft_only_uses_the_same_complete_window_and_whole_interval_levels(self):
        full = self.measure(focus=.3828, channel=1)
        fft = self.measure(focus=.3828, channel=1, spectrum_only=True)
        np.testing.assert_array_equal(fft.freq, full.freq)
        np.testing.assert_array_equal(fft.spectrum, full.spectrum)
        self.assertEqual((fft.spectrum_time, fft.rms_db, fft.peak_db),
                         (full.spectrum_time, full.rms_db, full.peak_db))


class PanelTests(unittest.TestCase):
    def test_live_spectrogram_blits_cursor_and_updates_absolute_file_time_meshes(self):
        import tkinter as tk
        from matplotlib.backend_bases import ResizeEvent
        from lab.analysis_panel import AnalysisPanel, _log_pixels, _measure
        try:
            root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(str(error))
        root.withdraw()
        self.addCleanup(root.destroy)
        rate = 8192
        t = np.arange(rate * 7) / rate
        tone = (.4 * np.sin(2*np.pi*800*t) * np.exp(-t/3))[:, None]
        track = SimpleNamespace(rate=rate, source_rate=rate, channels=1,
                                audio={"original": tone, "flat": tone/2})
        panel = AnalysisPanel(root, lambda: track, lambda: 0, lambda: (1, 5),
                              lambda a,b: None, lambda: -12)
        self.addCleanup(panel.close)
        panel.fft.set("1024")
        panel.hop.set("128")

        def scroll(pos):
            req = panel._request(track, pos)
            results = _measure(req, Event())
            panel._draw(req, results, pos)
            return results

        scroll(3.25)
        panel.canvas.draw()
        before = np.asarray(panel.canvas.buffer_rgba()).copy()
        axes, meshes = tuple(panel._axes), tuple(panel._meshes)
        base_times = panel._mesh_times.copy()
        with patch.object(panel.canvas, "draw_idle", side_effect=AssertionError("unexpected full redraw")), \
             patch.object(panel.canvas, "blit", wraps=panel.canvas.blit) as blit:
            panel._move_cursor(3.33)
            self.assertEqual(blit.call_count, 2)
            moved = np.asarray(panel.canvas.buffer_rgba()).copy()
            changed = np.any(before != moved, axis=(0, 2))
            self.assertGreater(changed.sum(), 0)
            self.assertLess(changed.sum(), 14)  # only old and new cursor columns
            results = scroll(3.75)
            self.assertEqual(blit.call_count, 3)
        self.assertEqual(tuple(panel._axes), axes)
        self.assertEqual(tuple(panel._meshes), meshes)
        for ax, mesh, (_, result) in zip(axes, meshes, results):
            np.testing.assert_array_equal(mesh.get_array(), _log_pixels(result, -120)[1])
            np.testing.assert_allclose(mesh.get_transform().transform([base_times[0], 800]),
                                       ax.transData.transform([result.time_edges[0], 800]))
        # Zoom/resize invalidate pixel caches, and a real redraw repopulates them.
        axes[0].set_ylim(200, 2500)
        self.assertIsNone(panel._cursor_backgrounds)
        panel.canvas.draw()
        self.assertIsNotNone(panel._cursor_backgrounds)
        panel.canvas.callbacks.process("resize_event", ResizeEvent("resize_event", panel.canvas))
        self.assertIsNone(panel._plot_background)
        panel.canvas.draw()
        self.assertIsNotNone(panel._plot_background)
        panel._move_cursor(3.8)
        self.assertEqual(list(axes[-1].get_ylim()), [200, 2500])
        panel.view.set("FFT")
        scroll(3.25)
        panel.canvas.draw()
        fft_axes = panel._axes[0]
        lines = tuple(panel._fft_lines)
        legend = fft_axes.get_legend()
        with patch.object(panel.canvas, "draw_idle", side_effect=AssertionError("unexpected FFT redraw")):
            updated = scroll(3.8)
        self.assertIs(panel._axes[0], fft_axes)
        self.assertEqual(tuple(panel._fft_lines), lines)
        self.assertIs(fft_axes.get_legend(), legend)
        for line, (_, result) in zip(lines, updated):
            np.testing.assert_array_equal(line.get_ydata(), np.maximum(-120, result.spectrum[1:]))
        self.assertIn(f"{updated[0][1].spectrum_time:.4f}", panel.levels.get())

    def test_restore_preferences_without_track_or_playback(self):
        import tkinter as tk
        from lab.analysis_panel import AnalysisPanel
        try:
            root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(str(error))
        root.withdraw()
        self.addCleanup(root.destroy)
        panel = AnalysisPanel(root, lambda: None, lambda: 0, lambda: (0, 0),
                              lambda a,b: None, lambda: -24)
        self.addCleanup(panel.close)
        prefs = dict(point="Estimated Device Output", view="Band decay", channel="R",
                     fft=8192, hop=256, dynamic_db=140, band_hz=[100, 430.25], live=False)
        panel.restore_preferences(json.loads(json.dumps(prefs)))
        self.assertEqual(panel.snapshot_preferences(), prefs)
        self.assertIsNone(panel._job)
        for key, invalid in (("fft", True), ("fft", 256.0), ("fft", 128), ("point", "foo"),
                             ("band_hz", [3, -3]), ("band_hz", [0, math.inf]), ("live", "yes")):
            with self.assertRaises(ValueError):
                panel.restore_preferences(prefs | {key: invalid})
        self.assertEqual(panel.snapshot_preferences(), prefs)
        with self.assertRaises(ValueError):
            validate_preferences(prefs | {"fft": 256, "hop": 512})
        panel.fft.set("256")
        panel.hop.set("1024")
        panel._adjust_hops()
        self.assertEqual(panel.snapshot_preferences()["hop"], 256)

    def test_tk_render_follow_selection_probe_and_release(self):
        import tkinter as tk
        from lab.analysis_panel import AnalysisPanel
        try:
            root = tk.Tk()
        except tk.TclError as error:
            self.skipTest(str(error))
        root.withdraw()
        self.addCleanup(root.destroy)
        rate = 8192
        t = np.arange(rate) / rate
        samples = np.stack((np.sin(2*np.pi*800*t), np.cos(2*np.pi*800*t)), axis=1)
        track = SimpleNamespace(rate=rate, source_rate=rate, channels=2,
                                audio={"original": samples, "flat": samples/2, "source": samples,
                                       "estimated_original": samples, "estimated_flat": samples/2})
        marked = []
        playhead = [.75]
        panel = AnalysisPanel(root, lambda: track, lambda: playhead[0], lambda: (.125, .875),
                              lambda a,b: marked.append((a,b)), lambda: -12)
        self.addCleanup(panel.close)
        panel.fft.set("1024")
        panel.hop.set("128")

        def render():
            panel._update()
            panel._job.result(timeout=3)
            panel._update()
            panel.canvas.draw()

        render()
        self.assertLessEqual(panel.selection_reference()["start"], .75)
        self.assertGreater(panel.selection_reference()["end"], .75)
        playhead[0] = .79
        panel._update()
        self.assertIsNone(panel._job)
        self.assertEqual(list(panel._cursors[0].get_xdata()), [.79, .79])
        for view in ("FFT", "Waveform", "Band decay", "Spectrogram"):
            panel.view.set(view)
            panel.analyze_selection()
            render()
            self.assertEqual(panel.selection_reference()["start"], .125)
        ax = panel._axes[1]
        click = SimpleNamespace(button=1, inaxes=ax, x=300, xdata=.5, ydata=800)
        panel._press(click)
        panel._release(click)
        self.assertIn("− Original -6.02 dB", panel.probe.get())
        evidence = panel.selection_reference()["spectrum_probe"]
        self.assertEqual(evidence["time"], .5)
        self.assertEqual(evidence["frequency_hz"], 800)
        self.assertAlmostEqual(evidence["levels_dbfs"]["Original"] - evidence["levels_dbfs"]["Flat"], 6.02059991)
        panel._press(click)
        panel._release(SimpleNamespace(inaxes=ax, x=400, xdata=.6, ydata=800))
        self.assertEqual(marked, [(.5, .6)])
        panel._get_region = lambda: (.5, .501)
        panel.refresh()
        panel._update()
        with self.assertRaises(ValueError):
            panel._job.result(timeout=3)
        panel._update()
        self.assertIsNone(panel.selection_reference())
        self.assertEqual(panel.levels.get(), "")
        self.assertEqual(panel._axes, [])
        panel.view.set("Waveform")
        panel.refresh()
        render()
        self.assertEqual(panel.selection_reference()["view"], "Waveform")
        panel.release_track()
        self.assertIsNone(panel.selection_reference())
        idle_id = panel.canvas._idle_draw_id
        self.assertIsNotNone(idle_id)
        panel.close()
        self.assertIsNone(panel.canvas._idle_draw_id)
        self.assertNotIn(idle_id, root.tk.call("after", "info"))


if __name__ == "__main__":
    unittest.main()
