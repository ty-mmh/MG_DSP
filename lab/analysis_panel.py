"""Tk analysis view. Audio buffers are read only by the measurement worker."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import Event
import tkinter as tk
from tkinter import ttk

from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk
from matplotlib.colors import Normalize
from matplotlib.figure import Figure
from matplotlib.ticker import FuncFormatter
from matplotlib.transforms import Affine2D
import numpy as np

from .analyzer import DB_RANGES, FFT_SIZES, HOP_SIZES, VIEWS, Settings, analyze, spectrum_cell, validate_preferences


OBSERVATIONS = {
    "Source": (("Source", "source"),),
    "Host Output": (("Original", "original"), ("Flat", "flat")),
    "Estimated Device Output": (("Original", "estimated_original"), ("Flat", "estimated_flat")),
}
COLORS = {"Original": "#21799c", "Flat": "#bc591f", "Source": "#526b77"}


@dataclass
class Request:
    settings: Settings
    rate: int
    start: float
    end: float
    focus: float
    signals: list
    channel: int
    gain: float
    view: str
    point: str
    floor: float
    live: bool


def _measure(req, cancel):
    return [(name, analyze(samples, req.rate, req.start, req.end, req.settings,
                           channel=req.channel, gain=req.gain, focus=req.focus, cancel=cancel,
                           waveform_only=req.view == "Waveform", spectrum_only=req.view == "FFT"))
            for name, samples in req.signals]


def _log_pixels(result, floor):
    """Take the loudest bin inside each log-frequency display pixel."""
    freq = result.freq
    edges = np.geomspace(freq[1] / 2, freq[-1] + freq[1] / 2, 289)
    indices = np.clip(np.searchsorted(freq, edges), 1, len(freq))
    nonempty = np.flatnonzero(np.diff(indices) > 0)
    # Empty pixels at low frequencies span parts of one FFT bin. Give each
    # occupied cell the midpoint boundaries of its contributing native bins.
    idx = indices[nonempty]
    half_bin = freq[1] / 2
    y = np.r_[freq[idx] - half_bin, freq[-1] + half_bin]
    heat = np.maximum.reduceat(result.heat, idx, axis=1)
    return y, np.maximum(heat.T, floor)


def _db_label(value):
    if np.isneginf(value):
        return "−∞"
    if np.isposinf(value):
        return "+∞"
    return f"{value:+.2f}" if np.isfinite(value) else "—"


class AnalysisPanel(ttk.Frame):
    def __init__(self, parent, get_track, get_position, get_region, set_region, get_volume_db):
        super().__init__(parent)
        self._get_track, self._get_position = get_track, get_position
        self._get_region, self._set_region = get_region, set_region
        self._get_volume_db = get_volume_db
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="measurement")
        self._job = self._pending = self._display = self._drag = None
        self._probe_result = None
        self._draw_key = self._job_key = self._error_key = None
        self._job_cancel = Event()
        self._last_cursor = None
        self._closed = False
        self._dirty = False
        self._axes, self._cursors = [], []
        self._meshes = []
        self._mesh_key = self._mesh_times = None
        self._fft_lines = []
        self._fft_key = self._fft_top = None
        self._cursor_backgrounds = self._plot_background = None
        self._moving_window = False
        self.point = tk.StringVar(self, "Host Output")
        self.view = tk.StringVar(self, VIEWS[0])
        self.channel = tk.StringVar(self, "L")
        self.fft = tk.StringVar(self, "4096")
        self.hop = tk.StringVar(self, "1024")
        self.dynamic = tk.StringVar(self, "120")
        self.band_low = tk.StringVar(self, "250")
        self.band_high = tk.StringVar(self, "2000")
        self.live = tk.BooleanVar(self, True)
        self.info = tk.StringVar(self, "音源を開いてください。")
        self.levels = tk.StringVar(self)
        self.probe = tk.StringVar(self)
        top = ttk.Frame(self)
        top.pack(fill="x", pady=(4, 2))
        self._combo(top, "観測点", self.point, tuple(OBSERVATIONS), 23)
        self._combo(top, "表示", self.view, VIEWS, 13)
        self._combo(top, "ch", self.channel, ("L", "R"), 3)
        ttk.Checkbutton(top, text="再生位置に追従", variable=self.live,
                        command=self.refresh).pack(side="left", padx=5)
        ttk.Button(top, text="選択区間を分析", command=self.analyze_selection).pack(side="left")
        line = ttk.Frame(self)
        line.pack(fill="x", pady=2)
        fft_menu = self._combo(line, "FFT", self.fft, FFT_SIZES, 7)
        self._hop_menu = self._combo(line, "Hop", self.hop, HOP_SIZES, 6)
        fft_menu.bind("<<ComboboxSelected>>", self._adjust_hops)
        self._adjust_hops()
        self._combo(line, "表示幅 dB", self.dynamic, DB_RANGES, 5)
        ttk.Label(line, text="帯域 Hz").pack(side="left", padx=(8, 2))
        for label, var in (("", self.band_low), ("～", self.band_high)):
            ttk.Label(line, text=label).pack(side="left")
            entry = ttk.Entry(line, width=7, textvariable=var)
            entry.pack(side="left")
            entry.bind("<Return>", lambda _: self.refresh())
        ttk.Button(line, text="適用", command=self.refresh).pack(side="left", padx=3)
        ttk.Label(self, textvariable=self.info, wraplength=950).pack(fill="x")
        ttk.Label(self, textvariable=self.levels, wraplength=950).pack(fill="x")
        ttk.Label(self, textvariable=self.probe, wraplength=950).pack(fill="x")

        self.fig = Figure(figsize=(8.0, 3.5), dpi=90, layout="constrained")
        self.canvas = FigureCanvasTkAgg(self.fig, master=self)
        self.toolbar = NavigationToolbar2Tk(self.canvas, self, pack_toolbar=False)
        self.toolbar.pack(side="bottom", fill="x")
        self.canvas.get_tk_widget().pack(fill="both", expand=True)
        self.fig.text(.5, .5, "Select an audio file", ha="center", color="#596b75")
        self.canvas.mpl_connect("button_press_event", self._press)
        self.canvas.mpl_connect("button_release_event", self._release)
        self.canvas.mpl_connect("draw_event", self._draw_overlays)
        self.canvas.mpl_connect("resize_event", self._invalidate_background)
        self.after_id = self.after(150, self._tick)

    def _combo(self, frame, label, var, values, width):
        ttk.Label(frame, text=label).pack(side="left", padx=(5, 2))
        menu = ttk.Combobox(frame, state="readonly", textvariable=var, values=values, width=width)
        menu.pack(side="left")
        menu.bind("<<ComboboxSelected>>", lambda _: self.refresh())
        return menu

    def _adjust_hops(self, event=None):
        valid = [h for h in HOP_SIZES if h <= int(self.fft.get())]
        self._hop_menu.configure(values=valid)
        if int(self.hop.get()) > valid[-1]:
            self.hop.set(str(valid[-1]))
        self.refresh()

    def selection_reference(self):
        """Serializable settings of the most recently displayed measurement."""
        if self._display is None:
            return None
        req, results = self._display
        if req.view == "Waveform":
            return dict(point=req.point, view=req.view, channel=req.channel, start=req.start,
                        end=req.end, sample_rate=req.rate, gain_linear=req.gain)
        ref = dict(point=req.point, view=req.view, channel=req.channel, start=req.start,
                   end=req.end, focus=results[0][1].spectrum_time, sample_rate=req.rate, fft=req.settings.fft,
                   hop=req.settings.hop, band_hz=[req.settings.band_lo, req.settings.band_hi],
                   range_db=-req.floor, gain_linear=req.gain, window="periodic Hann")
        if self._probe_result:
            ref["spectrum_probe"] = self._probe_result
        return ref

    def snapshot_preferences(self):
        return validate_preferences(dict(point=self.point.get(), view=self.view.get(),
                                         channel=self.channel.get(), fft=int(self.fft.get()),
                                         hop=int(self.hop.get()), dynamic_db=int(self.dynamic.get()),
                                         band_hz=[float(self.band_low.get()), float(self.band_high.get())],
                                         live=self.live.get()))

    def restore_preferences(self, prefs):
        values = validate_preferences(prefs)
        for var, key in ((self.point, "point"), (self.view, "view"), (self.channel, "channel"),
                         (self.fft, "fft"), (self.hop, "hop"), (self.dynamic, "dynamic_db"),
                         (self.live, "live")):
            var.set(values[key])
        self.band_low.set(str(values["band_hz"][0]))
        self.band_high.set(str(values["band_hz"][1]))
        self._adjust_hops()

    def refresh(self):
        self._dirty = True
        self._error_key = None
        if self._job:
            self._job_cancel.set()

    def analyze_selection(self):
        self.live.set(False)
        self.refresh()

    def release_track(self):
        """Cancel and drain the one worker before releasing mapped track buffers."""
        self._job_cancel.set()
        if self._job:
            try:
                self._job.result()
            except Exception:
                pass
        self._job = self._pending = self._display = None
        self._probe_result = None
        self._draw_key = self._job_key = self._error_key = None
        self._last_cursor = self._drag = None
        self._axes, self._cursors = [], []
        self._reset_plot()
        self.info.set("音源を開いてください。")
        self.levels.set("")
        self.probe.set("")
        self.fig.clear()
        if not self._closed:
            self.canvas.draw_idle()

    def close(self):
        if self._closed:
            return
        self._closed = True
        self.after_cancel(self.after_id)
        # The embedded TkAgg canvas has no FigureManagerTk to cancel its Tcl
        # idle callback when the player destroys the widget.
        idle_id = self.canvas._idle_draw_id
        if idle_id is not None:
            self.canvas.get_tk_widget().after_cancel(idle_id)
            self.canvas._idle_draw_id = None
        self.release_track()
        self._pool.shutdown(wait=True, cancel_futures=True)

    def _request(self, track, pos):
        point, view = self.point.get(), self.view.get()
        channels = track.channels
        channel = 1 if self.channel.get() == "R" else 0
        if channels == 1:
            self.channel.set("L")
            channel = 0
        rate = track.source_rate if point == "Source" else track.rate
        settings = Settings(int(self.fft.get()), int(self.hop.get()),
                            float(self.band_low.get()), float(self.band_high.get()))
        if view != "Waveform":
            settings.check(rate)
        taps = OBSERVATIONS[point]
        if "host_original_sha256" in getattr(track, "metadata", {}):
            taps = tuple((label, key) for label, key in taps if label != "Flat")
        signals = [(label, track.audio[key]) for label, key in taps
                   if key in track.audio and track.audio[key] is not None]
        if not signals:
            raise ValueError("この観測点には検証済みのプロファイルが必要です。")
        dur = len(signals[0][1]) / rate
        volume = 1.0 if point == "Source" else 10 ** (self._get_volume_db() / 20)
        if self.live.get():
            if view == "FFT":
                end_i = min(len(signals[0][1]), max(settings.fft, int(pos * rate / settings.hop) * settings.hop))
                start, end = max(0, end_i - settings.fft) / rate, end_i / rate
                focus = end - settings.fft / (2 * rate)
            else:
                # Analyze known file samples ahead of the playhead too. A view
                # ending at the worker's submission time would place a moving
                # DAC cursor beyond the right edge when results reach Tk.
                step = max(1, rate // 2)
                anchor = int(pos * rate) // step * step
                start_i = max(0, anchor - 2 * rate)
                end_i = min(len(signals[0][1]), max(start_i + settings.fft, anchor + rate))
                start, end = start_i / rate, end_i / rate
                focus = pos
        else:
            lo, hi = self._get_region()
            start, end = max(0.0, lo), min(dur, hi)
            # Freeze the inspected frame for offline FFT until the next request.
            focus = min(end, max(start, pos))
        return Request(settings, rate, start, end, focus, signals, channel, volume, view, point,
                       -abs(float(self.dynamic.get())), self.live.get())

    def _tick(self):
        if self._closed:
            return
        try:
            if self.winfo_ismapped():
                self._update()
        except (ValueError, TypeError, OverflowError, KeyError) as error:
            self._measurement_error(error)
        finally:
            self.after_id = self.after(160, self._tick)

    def _measurement_error(self, error):
        self.info.set(str(error))
        if self._display is not None:
            self._display = self._draw_key = self._drag = None
            self._probe_result = None
            self._axes, self._cursors = [], []
            self._reset_plot()
            self.levels.set("")
            self.probe.set("")
            self.fig.clear()
            self.canvas.draw_idle()

    def _update(self):
        track = self._get_track()
        if track is None:
            return
        if self._drag or self.toolbar.mode:
            return
        pos = self._get_position()
        if self._display:
            self._move_cursor(pos)
        if self._job and self._job.done():
            job, self._job = self._job, None
            if not self._job_cancel.is_set():
                try:
                    results = job.result()
                    previous = self._display[0] if self._display else None
                    req = self._pending
                    if (self._probe_result and
                            (req.view != "Spectrogram" or not previous or
                             req.point != previous.point or req.settings != previous.settings or
                             req.channel != previous.channel or req.gain != previous.gain or
                             not req.start <= self._probe_result["time"] <= req.end)):
                        self._probe_result = None
                    self._display = req, results
                    self._draw(*self._display, pos)
                    self._draw_key = self._job_key
                except (ValueError, OSError, MemoryError) as error:
                    self._measurement_error(error)
                    self._error_key = self._job_key
            self._pending = None
        if self._job:
            return
        req = self._request(track, pos)
        key = (id(track), req.start, req.end, req.settings, req.channel, req.gain, req.view,
               req.point, req.floor, req.live)
        if not self._dirty and key in (self._draw_key, self._error_key):
            return
        self._job_cancel = Event()
        self._dirty = False
        self._pending, self._job_key = req, key
        self._job = self._pool.submit(_measure, req, self._job_cancel)

    def _reset_plot(self):
        self._meshes = []
        self._mesh_key = self._mesh_times = None
        self._fft_lines = []
        self._fft_key = self._fft_top = None
        self._invalidate_background()

    def _invalidate_background(self, *_):
        if not self._moving_window:
            self._plot_background = self._cursor_backgrounds = None

    def _draw_overlays(self, event):
        # TkAgg performs its own screen blit immediately after this draw event.
        # Savefig draws animated artists itself, potentially on a different renderer.
        if event.canvas is not self.canvas or self.canvas.is_saving() or self._closed:
            return
        if self._mesh_key is not None or self._fft_key is not None:
            self._plot_background = self.canvas.copy_from_bbox(self.fig.bbox)
        self._overlay_artists()

    def _overlay_artists(self):
        if self._fft_lines:
            ax = self._axes[0]
            for line in self._fft_lines:
                ax.draw_artist(line)
            ax.draw_artist(ax.get_legend())
        for ax, mesh in zip(self._axes, self._meshes):
            ax.draw_artist(mesh)
            ax.draw_artist(ax.xaxis)
        self._cursor_backgrounds = [self.canvas.copy_from_bbox(ax.bbox) for ax in self._axes] if self._cursors else None
        for ax, line in zip(self._axes, self._cursors):
            ax.draw_artist(line)

    def _update_meshes(self, results, req, pos):
        times = results[0][1].time_edges
        previous = self._mesh_times
        same_grid = (times.shape == previous.shape and
                     np.allclose(times - times[0], previous - previous[0], rtol=0, atol=1e-8))
        for i, (ax, (_, result)) in enumerate(zip(self._axes, results)):
            y, intensities = _log_pixels(result, req.floor)
            if same_grid:
                mesh = self._meshes[i]
                mesh.set_array(intensities)
                mesh.set_transform(Affine2D().translate(times[0] - previous[0], 0) + ax.transData)
            else:
                self._meshes[i].remove()
                self._meshes[i] = ax.pcolormesh(times, y, intensities, cmap="magma",
                                                vmin=req.floor, vmax=0, animated=True, shading="flat")
        if not same_grid:
            self._mesh_times = times.copy()
        self._moving_window = True
        try:
            self._axes[-1].set_xlim(results[0][1].start, results[0][1].end)
        finally:
            self._moving_window = False
        for line in self._cursors:
            line.set_xdata([pos, pos])
        self._last_cursor = pos
        self._paint_updated_plot()

    def _paint_updated_plot(self):
        if self._plot_background is None:
            self.canvas.draw_idle()
        else:
            self.canvas.restore_region(self._plot_background)
            self._overlay_artists()
            self.canvas.blit()

    def _draw(self, req, results, pos):
        first = results[0][1]
        layout = (req.point, req.channel, req.rate, req.settings, req.floor, tuple(name for name, _ in results))
        key = layout if req.live and req.view == "Spectrogram" else None
        fft_key = layout if req.live and req.view == "FFT" else None
        if key is not None and key == self._mesh_key:
            self._update_meshes(results, req, pos)
            self._labels(req, results)
            return
        fft_top = max(0, max(np.max(r.spectrum) for _, r in results)) + 1 if req.view == "FFT" else None
        if fft_key is not None and fft_key == self._fft_key:
            for line, (_, result) in zip(self._fft_lines, results):
                line.set_ydata(np.maximum(req.floor, result.spectrum[1:]))
            if self._fft_top != fft_top:
                self._axes[0].set_ylim(req.floor, fft_top)
                self._fft_top = fft_top
            self._paint_updated_plot()
            self._labels(req, results)
            return
        self._reset_plot()
        self.fig.clear()
        self._mesh_key = key
        self._fft_key, self._fft_top = fft_key, fft_top
        self._cursors = []
        self._last_cursor = None
        self._drag = None
        scale = Normalize(req.floor, 0, clip=True)
        if req.view == "Spectrogram":
            axes = self.fig.subplots(len(results), 1, squeeze=False, sharex=True, sharey=True)[:, 0]
            for ax, (name, result) in zip(axes, results):
                y, intensities = _log_pixels(result, req.floor)
                image = ax.pcolormesh(result.time_edges, y, intensities, cmap="magma",
                                      norm=scale, shading="flat", rasterized=True, animated=key is not None)
                if key is not None:
                    self._meshes.append(image)
                    ax.xaxis.set_animated(True)
                ax.set_yscale("log")
                ax.set_ylim(max(10, y[0]), min(req.rate / 2, y[-1]))
                ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"{v:g}"))
                ax.set_ylabel(f"{name}\nHz")
            bar = self.fig.colorbar(image, ax=list(axes), pad=.02)
            bar.set_label("dBFS")
            self._mesh_times = first.time_edges.copy()
        else:
            ax = self.fig.subplots()
            axes = [ax]
            for name, result in results:
                color = COLORS[name]
                if req.view == "FFT":
                    line, = ax.plot(result.freq[1:], np.maximum(req.floor, result.spectrum[1:]),
                                    color=color, label=name, linewidth=1, animated=fft_key is not None)
                    if fft_key is not None:
                        self._fft_lines.append(line)
                elif req.view == "Waveform":
                    # For sample-resolution zoom, min == max in every column.
                    # A step trace keeps individual samples visible in that case.
                    t = result.wave_edges
                    lo = np.r_[result.wave_min, result.wave_min[-1]]
                    hi = np.r_[result.wave_max, result.wave_max[-1]]
                    ax.fill_between(t, lo, hi, step="post", color=color, alpha=.45)
                    ax.step(t, hi, where="post", label=name, color=color, linewidth=.7)
                else:
                    t = (result.time_edges[:-1] + result.time_edges[1:]) / 2
                    ax.plot(t, np.maximum(req.floor, result.band_db),
                            label=name, color=color, linewidth=1.3, marker="." if len(t) == 1 else None)
            ax.legend(loc="upper right").set_animated(fft_key is not None)
            ax.grid(True, alpha=.2)
            if req.view == "FFT":
                ax.set_xscale("log")
                ax.set_xlim(first.freq[1], first.freq[-1])
                ax.set_xlabel("Frequency (Hz)")
                ax.set_ylabel("Peak amplitude (dBFS)")
                ax.set_ylim(req.floor, fft_top)
                if fft_key is not None:
                    ax.callbacks.connect("xlim_changed", self._invalidate_background)
                    ax.callbacks.connect("ylim_changed", self._invalidate_background)
            elif req.view == "Waveform":
                ax.set_ylabel("PCM amplitude")
            else:
                ax.set_ylabel("Band RMS (dBFS)")
                ax.set_ylim(req.floor, 1)
        if req.view != "FFT":
            axes[-1].set_xlabel("File time (s)")
            axes[-1].set_xlim(first.start, first.end)
            for ax in axes:
                self._cursors.append(ax.axvline(pos, color="#208e78", linewidth=1.3, animated=True))
                ax.callbacks.connect("xlim_changed", self._invalidate_background)
                ax.callbacks.connect("ylim_changed", self._invalidate_background)
        self._axes = list(axes)
        self.canvas.draw_idle()
        self._labels(req, results)

    def _labels(self, req, results):
        first = results[0][1]
        mode = ("追従・音源時間" if req.live else "選択区間")
        summary = f"{mode}  {first.start:.3f}–{first.end:.3f} s   ·   {req.rate:g} Hz"
        if req.view == "Waveform":
            summary += "   ·   各時間列のサンプル最小値・最大値"
        else:
            summary += (f"   ·   Δf {req.rate / req.settings.fft:.3f} Hz   ·   Hann (periodic), "
                        "片側ピーク振幅 2|FFT|/Σw（DC・Nyquist は 1 倍）")
        if req.point == "Estimated Device Output":
            summary += "   ·   係数による推定。DAC・装着を含む音響実測は未実施。"
        self.info.set(summary)
        stats = "     ".join(f"{name}  RMS {_db_label(r.rms_db)} / Peak {_db_label(r.peak_db)} dBFS"
                             for name, r in results)
        if req.view == "FFT":
            stats += f"     FFT 中心 {first.spectrum_time:.4f} s"
        elif req.view != "Waveform":
            stats += f"     1 表示列あたり最大 {first.frames_per_column} 窓"
        self.levels.set(stats)
        if req.view == "Spectrogram":
            if self._probe_result is None:
                action = "同時刻・同周波数の A/B 差" if len(results) == 2 else "選んだ時刻・周波数のレベル"
                self.probe.set(f"クリックで{action}。ドラッグで区間選択。色は窓間の二乗平均、周波数画素内の最大値。")
        elif req.view == "Band decay":
            has_bin = np.any((first.freq >= req.settings.band_lo) & (first.freq <= req.settings.band_hi))
            self.probe.set(f"{req.settings.band_lo:g}–{req.settings.band_hi:g} Hz   ·   "
                           + ("片側ビン電力の和 / 窓の二乗和で補正。時間軸をドラッグして区間選択。"
                              if has_bin else "この帯域に FFT ビン中心がありません。"))
        else:
            self.probe.set("拡大・移動は下部ツールバー。時間軸のドラッグで区間を選択できます。")

    def _move_cursor(self, pos):
        if self._last_cursor == pos or not self._cursors:
            return
        self._last_cursor = pos
        for line in self._cursors:
            line.set_xdata([pos, pos])
        if self._cursor_backgrounds is None:
            self.canvas.draw_idle()
        else:
            for ax, line, background in zip(self._axes, self._cursors, self._cursor_backgrounds):
                self.canvas.restore_region(background)
                ax.draw_artist(line)
                self.canvas.blit(ax.bbox)

    def _press(self, event):
        if event.button == 1 and event.inaxes in self._axes and not self.toolbar.mode:
            self._drag = (event.inaxes, event.x, event.xdata)

    def _release(self, event):
        drag, self._drag = self._drag, None
        if not drag or event.inaxes is not drag[0] or event.xdata is None or not self._display:
            return
        req, _ = self._display
        if req.view == "FFT":
            return
        if abs(event.x - drag[1]) >= 5:
            lo, hi = sorted((drag[2], event.xdata))
            self._set_region(max(req.start, lo), min(req.end, hi))
            self.analyze_selection()
        elif req.view == "Spectrogram" and event.ydata is not None:
            values = []
            for name, samples in req.signals:
                time, hz, level = spectrum_cell(samples, req.rate, event.xdata, event.ydata,
                                                req.settings, start=req.start, end=req.end,
                                                channel=req.channel, gain=req.gain)
                values.append((name, level))
            self._probe_result = dict(time=time, frequency_hz=hz, start=req.start, end=req.end,
                                      levels_dbfs={k: (v if np.isfinite(v) else "−∞") for k, v in values})
            details = "     ".join(f"{name} {_db_label(level)} dBFS" for name, level in values)
            if len(values) == 2:
                a, b = values[0][1], values[1][1]
                delta = b - a if np.isfinite(a) or np.isfinite(b) else np.nan
                details += f"     Flat − Original {_db_label(delta)} dB"
            self.probe.set(f"{time:.5f} s  ·  {hz:.2f} Hz     {details}")
