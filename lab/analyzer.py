"""Measurements on continuous, unmixed observation taps. Times are file seconds."""

from dataclasses import dataclass
import math
from threading import Event

import numpy as np
from scipy.fft import rfft
from scipy.signal.windows import hann


FFT_SIZES = (256, 512, 1024, 2048, 4096, 8192, 16384)
HOP_SIZES = (64, 128, 256, 512, 1024, 2048, 4096)
DB_RANGES = (60, 80, 100, 120, 140, 160)
POINTS = ("Source", "Host Output", "Estimated Device Output")
VIEWS = ("Spectrogram", "FFT", "Waveform", "Band decay")


def validate_preferences(prefs):
    """Validate persisted settings without Tk, a track, or a playback device."""
    if not isinstance(prefs, dict):
        raise ValueError("分析表示の設定形式が無効です。")
    for name, choices in (("point", POINTS), ("view", VIEWS), ("channel", ("L", "R"))):
        if prefs.get(name) not in choices:
            raise ValueError(f"分析表示の {name} が無効です。")
    for name, choices in (("fft", FFT_SIZES), ("hop", HOP_SIZES), ("dynamic_db", DB_RANGES)):
        if type(prefs.get(name)) is not int or prefs[name] not in choices:
            raise ValueError(f"分析表示の {name} が無効です。")
    if prefs["hop"] > prefs["fft"] or type(prefs.get("live")) is not bool:
        raise ValueError("分析表示のホップまたは追従設定が無効です。")
    band = prefs.get("band_hz")
    if (not isinstance(band, list) or len(band) != 2
            or not all(type(v) in (int, float) and math.isfinite(v) for v in band)
            or not 0 <= band[0] < band[1]):
        raise ValueError("分析表示の周波数帯域が無効です。")
    return {name: prefs[name] for name in ("point", "view", "channel", "fft", "hop", "dynamic_db", "live")} | {
        "band_hz": [float(band[0]), float(band[1])],
    }


@dataclass(frozen=True)
class Settings:
    fft: int = 4096
    hop: int = 1024
    band_lo: float = 250
    band_hi: float = 2000

    def check(self, rate):
        if self.fft not in FFT_SIZES:
            raise ValueError("FFT サイズは 256～16384 の 2 の累乗を指定してください。")
        if not 1 <= self.hop <= self.fft:
            raise ValueError("ホップは 1 サンプル以上、FFT サイズ以下を指定してください。")
        if not 0 <= self.band_lo < self.band_hi <= rate / 2:
            raise ValueError("帯域は 0 Hz から対象信号のナイキスト周波数の間で指定してください。")


def db(amplitude):
    """Amplitude dBFS, referenced to PCM 1.0. Exact silence is negative infinity."""
    with np.errstate(divide="ignore"):
        return 20 * np.log10(np.asarray(amplitude, dtype=np.float64))


@dataclass
class WaveMeasurement:
    rate: int
    start: float
    end: float
    wave_edges: np.ndarray
    wave_min: np.ndarray
    wave_max: np.ndarray
    rms_db: float
    peak_db: float


@dataclass
class SpectrumMeasurement(WaveMeasurement):
    freq: np.ndarray
    spectrum: np.ndarray
    spectrum_time: float


@dataclass
class Measurement(SpectrumMeasurement):
    time_edges: np.ndarray
    heat: np.ndarray
    band_db: np.ndarray
    frames_per_column: int
    nframes: int


def _window_spectrum(frame, window, amplitude_scale):
    return np.abs(rfft(frame * window)) * amplitude_scale


def analyze(samples, rate, start, end, settings=Settings(), *, channel=0, gain=1.0,
            focus=None, max_columns=480, cancel: Event | None = None, waveform_only=False, spectrum_only=False):
    """Measure all complete Hann windows without crossing the selection boundary.

    Long intervals pool squared line amplitudes and band powers over consecutive
    frames for display. Every hop contributes and both A/B taps use the same grid.
    """
    rate = int(rate)
    if not (math.isfinite(start) and math.isfinite(end) and 0 <= start < end):
        raise ValueError("有効な開始・終了時刻を指定してください。")
    if not math.isfinite(gain) or gain < 0 or max_columns < 1:
        raise ValueError("分析ゲインまたは列数が無効です。")
    first = max(0, math.ceil(start * rate - 1e-7))
    last = min(len(samples), math.floor(end * rate + 1e-7))
    if last <= first:
        raise ValueError("区間に音声サンプルがありません。")
    if samples.ndim != 2 or not 0 <= channel < samples.shape[1]:
        raise ValueError("選択したチャンネルがありません。")
    def check():
        if cancel is not None and cancel.is_set():
            raise InterruptedError("分析を中断しました。")

    values = samples[first:last, channel]
    wave_edges = np.linspace(0, len(values), min(900, len(values)) + 1, dtype=np.int64)
    wave_min = np.empty(len(wave_edges) - 1)
    wave_max = np.empty_like(wave_min)
    energy = 0.0
    column = 0
    while column < len(wave_min):
        check()
        # Batch min/max reductions; calling three NumPy operations for each
        # of 900 columns repeatedly acquired the GIL during live playback.
        lo = wave_edges[column]
        stop = min(len(wave_min), max(column + 1, np.searchsorted(wave_edges, lo + 131072, side="right") - 1))
        starts = wave_edges[column:stop] - lo
        chunk = np.asarray(values[lo:wave_edges[stop]], dtype=np.float64) * gain
        wave_min[column:stop] = np.minimum.reduceat(chunk, starts)
        wave_max[column:stop] = np.maximum.reduceat(chunk, starts)
        energy += np.square(chunk).sum()
        column = stop
    peak = max(-wave_min.min(), wave_max.max())
    if not math.isfinite(energy):
        raise ValueError("波形の RMS が非有限値です。")
    wave = WaveMeasurement(rate, first / rate, last / rate, (wave_edges + first) / rate,
                           wave_min, wave_max, float(db(math.sqrt(energy / len(values)))), float(db(peak)))
    if waveform_only:
        return wave
    settings.check(rate)
    size, hop = settings.fft, settings.hop
    if last - first < size:
        raise ValueError(f"区間が FFT 1 窓分 ({size / rate:.4f} 秒) より短いため、区間を広げてください。")
    nframes = 1 + (last - first - size) // hop
    grouping = (nframes + max_columns - 1) // max_columns
    columns = (nframes + grouping - 1) // grouping
    freq = np.fft.rfftfreq(size, 1 / rate)
    bins = (freq >= settings.band_lo) & (freq <= settings.band_hi)
    bins_available = bool(bins.any())
    window = hann(size, sym=False)
    sides = np.ones(len(freq))
    sides[1:-1] = 2
    amplitude_scale = sides * gain / window.sum()
    centers = first + size / 2
    focus_seconds = centers / rate if focus is None else focus
    nearest = int(np.clip(round((focus_seconds * rate - centers) / hop), 0, nframes - 1))
    spec = db(_window_spectrum(values[nearest * hop:nearest * hop + size], window, amplitude_scale))
    spectrum = SpectrumMeasurement(**vars(wave), freq=freq, spectrum=spec, spectrum_time=(centers + nearest * hop) / rate)
    if spectrum_only:
        return spectrum
    power_scale = sides * gain**2 / (size * np.dot(window, window))
    heat_power = np.zeros((columns, len(freq)), dtype=np.float64)
    band_power = np.zeros(columns)
    counts = np.minimum(grouping, nframes - np.arange(columns) * grouping)
    batch = max(1, min(64, 262144 // size))
    for frame in range(0, nframes, batch):
        check()
        stop = min(frame + batch, nframes)
        segment = values[frame * hop:(stop - 1) * hop + size]
        windows = np.lib.stride_tricks.sliding_window_view(segment, size)[::hop]
        squared = np.abs(rfft(windows * window, axis=1)) ** 2
        if not np.isfinite(squared).all():
            raise ValueError("音源に非有限値があるため分析を中止しました。")
        groups = np.arange(frame, stop) // grouping
        breaks = np.r_[0, np.flatnonzero(np.diff(groups)) + 1]
        sums = np.add.reduceat(squared, breaks, axis=0)
        heat_power[groups[breaks]] += sums
        if bins_available:
            band_power[groups[breaks]] += np.sum(sums[:, bins] * power_scale[bins], axis=1)

    # Normalize after pooling. Each column represents the actual number of frames.
    heat_power /= counts[:, None]
    heat = db(np.sqrt(heat_power) * amplitude_scale).astype(np.float32)
    band_db = (db(np.sqrt(band_power / counts)) if bins_available
               else np.full(columns, np.nan))
    offsets = np.r_[np.arange(columns) * grouping, nframes]
    time_edges = (centers + (offsets - 0.5) * hop) / rate
    return Measurement(**vars(spectrum), time_edges=time_edges, heat=heat, band_db=band_db,
                       frames_per_column=grouping, nframes=nframes)


def spectrum_cell(samples, rate, time, frequency, settings, *, start, end, channel=0, gain=1.0):
    """Unpooled level in the nearest complete STFT frame and nearest FFT bin."""
    first = math.ceil(start * rate - 1e-7)
    last = min(len(samples), math.floor(end * rate + 1e-7))
    n, h = settings.fft, settings.hop
    idx = int(np.clip(round((time * rate - first - n / 2) / h), 0, (last - first - n) // h))
    k = int(np.clip(round(frequency * n / rate), 0, n // 2))
    offset = first + idx * h
    window = hann(n, sym=False)
    scale = gain * (1 if k in (0, n // 2) else 2) / window.sum()
    magnitude = abs(rfft(samples[offset:offset+n, channel] * window)[k])
    return (offset + n / 2) / rate, k * rate / n, float(db(magnitude * scale))
