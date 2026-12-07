"""Frame-accurate transport over two aligned, continuously filtered tracks."""

import math
from threading import Lock

import numpy as np


class Transport:
    def __init__(self, track):
        self.track = track
        self.rate = track.rate
        self.frame = 0
        self.loop = None
        self.mode = "original"
        self.mix = 0.0
        self.volume_db = -24.0
        self.level = 10 ** (self.volume_db / 20)
        self.fade_frames = max(1, round(0.025 * self.rate))
        self.edge_frames = max(1, round(0.005 * self.rate))
        self.attack = 0
        self.outgoing = None
        self.lock = Lock()

    def set_mode(self, mode):
        if mode not in ("original", "flat"):
            raise ValueError("モードを確認してください。")
        with self.lock:
            self.mode = mode

    def set_volume(self, db):
        if not math.isfinite(db) or not -80 <= db <= 0:
            raise ValueError("音量は −80〜0 dB です。")
        with self.lock:
            self.volume_db = db

    def set_loop(self, region, *, playing=False):
        if region is not None:
            first, last = (round(s * self.rate) for s in region)
            if not 0 <= first < last <= self.track.frames or last - first < self.edge_frames * 2:
                raise ValueError("10 ms 以上の有効なループ区間を指定してください。")
            region = first, last
        with self.lock:
            if region and not region[0] <= self.frame < region[1]:
                if playing:
                    # Finish the old phrase while the new region fades in.
                    end = self.loop[1] if self.loop else self.track.frames
                    stop = min(self.frame + self.edge_frames, end)
                    sl = slice(self.frame, stop)
                    a, b = self.track.audio["original"][sl], self.track.audio["flat"][sl]
                    j = np.arange(len(a))
                    fade = np.minimum(self.edge_frames - j, end - self.frame - 1 - j) / self.edge_frames
                    old_attack = self.attack + j
                    if self.loop:
                        old_attack = np.minimum(old_attack, self.frame - self.loop[0] + j)
                    fade *= np.minimum(1, old_attack / self.edge_frames)
                    self.outgoing = ((1 - self.mix) * a + self.mix * b) * (fade * self.level)[:, None]
                self.frame = region[0]
                self.attack = 0
            self.loop = region

    def seek(self, seconds):
        if not math.isfinite(seconds):
            raise ValueError("再生位置が不正です。")
        with self.lock:
            frame = max(0, min(round(seconds * self.rate), self.track.frames))
            if self.loop:
                frame = max(self.loop[0], min(frame, self.loop[1] - 1))
            self.frame = frame
            self.attack = 0
            self.outgoing = None

    @staticmethod
    def _ramp(start, target, step, n):
        if start == target:
            return target, target
        distance = np.minimum(np.arange(1, n + 1) * step, abs(target - start))
        values = start + np.sign(target - start) * distance
        return values[:, None], float(values[-1]) if distance[-1] < abs(target - start) else target

    def render(self, out):
        """Return (offset, file-frame, count) spans for DAC-clock position lookup."""
        spans = []
        with self.lock:
            end = self.loop[1] if self.loop else self.track.frames
            mix_target = float(self.mode == "flat")
            level_target = 10 ** (self.volume_db / 20)
            first, last = self.frame, self.frame + len(out)
            # During steady playback the gain is the only per-sample operation.
            # Avoid accessing the inactive map and computing a unity envelope.
            if (len(out) and self.outgoing is None and self.mix == mix_target and self.level == level_target
                    and self.attack >= self.edge_frames and last <= end - self.edge_frames
                    and (self.loop is None or first >= self.loop[0] + self.edge_frames)):
                np.multiply(self.track.audio[self.mode][first:last], self.level, out=out)
                self._check_peak(out, out)
                self.frame = last
                return [(0, first, len(out))]

            out.fill(0)
            offset = 0
            while offset < len(out) and self.frame < self.track.frames:
                count = min(len(out) - offset, end - self.frame)
                section = slice(self.frame, self.frame + count)
                a = self.track.audio["original"][section]
                b = self.track.audio["flat"][section]
                mix, self.mix = self._ramp(self.mix, mix_target, 1 / self.fade_frames, count)
                level, self.level = self._ramp(self.level, level_target, 1 / self.fade_frames, count)
                block = out[offset:offset + count]
                block[:] = (a * (1 - mix) + b * mix) * level
                # Taper the loop boundaries without changing the duration or skipping frames.
                indexes = np.arange(count)
                envelope = np.minimum(self.attack + indexes, end - self.frame - indexes - 1)
                if self.loop:
                    envelope = np.minimum(envelope, self.frame - self.loop[0] + indexes)
                block *= np.minimum(1, envelope / self.edge_frames)[:, None]
                if self.outgoing is not None:
                    n = min(count, len(self.outgoing))
                    block[:n] += self.outgoing[:n]
                    self.outgoing = self.outgoing[n:] if n < len(self.outgoing) else None
                self._check_peak(block, out)
                spans.append((offset, self.frame, count))
                self.frame += count
                self.attack = min(self.edge_frames, self.attack + count)
                offset += count
                if self.loop and self.frame == end:
                    self.frame = self.loop[0]
        return spans

    @staticmethod
    def _check_peak(block, out):
        # max propagates NaN; both infinities become positive infinity in abs.
        if not np.max(np.abs(block)) < 1:
            out.fill(0)
            raise ValueError("数値異常またはクリッピングを検出し、出力を停止しました。")
