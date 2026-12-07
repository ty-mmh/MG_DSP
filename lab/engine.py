"""Offline signal path. All coefficients operate at their 96 kHz design rate."""

from __future__ import annotations

import hashlib
import json
import math
import os
import shutil
import struct
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import numpy as np
from scipy import optimize, signal


RATE = 96_000
CEILING = 10 ** (-3 / 20)
Q30 = 1 << 30
BLOCK = 65_536
REFERENCE = "5305e7ee40ede585d7d08e6323009501de08a8cc"
RESAMPLE = "aresample=96000:resampler=swr:filter_size=64:cutoff=0.95:exact_rational=1"
HOST_TAPS = ("original", "flat", "estimated_original", "estimated_flat")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def _db(amplitude):
    return 20 * math.log10(amplitude)


def _matched_payloads(report):
    trace = report["trace"]
    log = report.get("transport")
    if log is not None:
        require(log["scope"] == "webhid-selected-interface" and log["complete"] is True
                and log["incompleteReason"] is None and log["droppedReports"] == log["droppedBytes"] == 0
                and log["capturedReports"] == len(trace) and len(log["transactions"]) == 10,
                "HID記録に欠落があります。")
    pairs = []
    total = 0
    for seq, entry in enumerate(trace, 1):
        payload = entry["bytes"]
        require(entry["sequence"] == seq and isinstance(payload, list)
                and all(type(b) is int and 0 <= b <= 255 for b in payload),
                "HID記録の連番またはバイト列が壊れています。")
        total += len(payload)
        if entry["direction"] == "rx" and entry["matched"] is False:
            continue
        pairs.append(entry)
    require(len(pairs) == 20 and (log is None or log["payloadBytes"] == total),
            "照会10件と対応する全応答が必要です。")
    commands = [("slot", None, [128, 15, 0])]
    commands.extend(("band", i, [128, 9, 24, 0, i, 0]) for i in range(8))
    commands.append(("preamp", None, [128, 3]))
    results = []
    for i, (name, band, expected) in enumerate(commands):
        tx, rx = pairs[2*i:2*i+2]
        require(tx["direction"] == "tx" and tx["matched"] is None
                and rx["direction"] == "rx" and rx["matched"] is True
                and tx["command"] == rx["command"] == name and tx["bandIndex"] == rx["bandIndex"] == band
                and rx["reportId"] == tx["reportId"] == 0x4b and tx["bytes"] == expected,
                "HID照会の種類、ID、またはバンド番号が一致しません。")
        payload = bytes(rx["bytes"])
        require(len(payload) == 63 and payload[:2] == bytes(expected[:2])
                and (band is None or (payload[2] == 24 and payload[4] == band)),
                "HID応答の長さまたはヘッダーが一致しません。")
        if log is not None:
            t = log["transactions"][i]
            require(t["command"] == name and t["bandIndex"] == band
                    and t["txSequence"] == tx["sequence"] and t["rxSequence"] == rx["sequence"]
                    and t["outcome"] == "matched" and t["sendStatus"] == "fulfilled"
                    and tx["disposition"] == "submitted" and rx["disposition"] == "matched",
                    "HIDトランザクションが完了していません。")
        results.append(payload)
    return results


def _read_words(report):
    require(report["format"] == "marigold-diagnostic" and report["schemaVersion"] == 1
            and report["source"] == "hardware" and report["eqStatus"] == "read"
            and report["eq"]["complete"] is True and report["errors"] == [],
            "完了したMarigold実機診断JSONを選択してください。")
    require(report["eq"]["protocol"] == "MoondropHID/native"
            and report["upstream"]["commit"] == REFERENCE
            and report["upstream"]["profile"] == report["capabilities"]["profile"] == "peq8Band6dBPkOnly"
            and report["capabilities"]["protocol"] == "native", "診断の参照実装を確認できません。")
    devices = report["deviceInterfaces"]
    index = report["targetInterfaceIndex"]
    require(type(index) is int and 0 <= index < len(devices), "対象インターフェースが不明です。")
    device = devices[index]
    def has_report_pair(d):
        collections = list(d["collections"])
        while collections:
            collection = collections.pop()
            collections.extend(collection.get("children", []))
            if all(any(r["reportId"] == 0x4b for r in collection[key])
                   for key in ("inputReports", "outputReports")):
                return True
        return False

    require(device["index"] == index and "marigold" in device["productName"].lower()
            and device["matchesMarigold"] is True and device["hasEqReports"] is True
            and all(d["vendorId"] == 0x35d8 and d["productId"] == 0x011c for d in devices)
            and has_report_pair(device) and sum(has_report_pair(d) for d in devices) == 1,
            "対象のMarigold VID/PIDが一致しません。")
    captured = datetime.fromisoformat(report["capturedAt"].replace("Z", "+00:00"))
    require(captured.tzinfo is not None, "取得日時のタイムゾーンが必要です。")
    payloads = _matched_payloads(report)
    eq = report["eq"]
    require(eq["slot"] == payloads[0][3] and len(eq["bands"]) == 8
            and eq["preampDb"] == struct.unpack_from("<h", payloads[-1], 3)[0] / 256,
            "選択番号、ゲイン03、またはバンド数の記録が一致しません。")
    words = []
    for i, (b, payload) in enumerate(zip(eq["bands"], payloads[1:9])):
        hz, q, gain, kind = struct.unpack_from("<HhhB", payload, 27)
        require(b["index"] == i and b["frequencyHz"] == hz and b["q"] == q / 256
                and b["gainDb"] == gain / 256 and b["typeCode"] == kind == 2 and b["type"] == "PK"
                and b["enabled"] is True and 20 <= hz <= 20_000 and 0.1 <= q / 256 <= 10
                and -12 <= gain / 256 <= 6, f"バンド{i + 1}のPEQ表示と生応答が一致しません。")
        row = struct.unpack_from("<5i", payload, 7)
        b0, b1, b2, fb1, fb2 = row
        require(abs(b1 + fb1) <= 1 and abs(b0 + b2 + fb2 - Q30) <= 1,
                f"バンド{i + 1}の係数がnative PK形式と整合しません。")
        words.append(row)
    return tuple(words)


def _sections(words):
    sos = []
    roots = []
    for i, (b0, b1, b2, fb1, fb2) in enumerate(words):
        # Integer Jury test avoids near-DC cancellation and covers the inverse.
        for p, q, r in ((Q30, -fb1, -fb2), (b0, b1, b2)):
            require(p > abs(r) and p + q + r > 0 and p - q + r > 0,
                    f"バンド{i + 1}の正方向または逆方向の安定性を確認できません。")
        b = np.array([b0, b1, b2]) / Q30
        a = np.array([Q30, -fb1, -fb2]) / Q30
        poles, zeros = np.roots(a), np.roots(b)
        require(max(max(abs(poles)), max(abs(zeros))) < 0.99999,
                f"バンド{i + 1}の極または零点が単位円に近すぎます。")
        roots.append({"poles": [[v.real.item(), v.imag.item()] for v in poles],
                      "zeros": [[v.real.item(), v.imag.item()] for v in zeros]})
        sos.append(np.r_[b, a])
    forward = np.array(sos)
    inverse = np.c_[forward[:, 3:], forward[:, :3]] / forward[:, 0, None]
    return forward, inverse[::-1].copy(), roots


def _peak_response(sos, hz, response):
    amplitude = abs(response)
    best = float(amplitude.max())
    # Refine all local maxima of the dense grid rather than rounding a narrow peak to a bin.
    for i in signal.find_peaks(amplitude, prominence=1e-9)[0]:
        def negative_gain(f):
            return -abs(signal.sosfreqz(sos, worN=[f], fs=RATE)[1][0])
        result = optimize.minimize_scalar(negative_gain, bounds=(hz[i-1], hz[i+1]), method="bounded")
        best = max(best, -float(result.fun))
    return best


def inspect_filters(forward, inverse, roots):
    hz = np.linspace(0, RATE / 2, 32769)
    f = signal.sosfreqz(forward, worN=hz, fs=RATE)[1]
    inv = signal.sosfreqz(inverse, worN=hz, fs=RATE)[1]
    composite_error = float(abs(f * inv - 1).max())
    require(np.isfinite(f).all() and np.isfinite(inv).all() and composite_error < 1e-6,
            "周波数応答が非有限または正逆フィルターの合成誤差が過大です。")
    fpeak, ipeak = _peak_response(forward, hz, f), _peak_response(inverse, hz, inv)
    require(max(fpeak, ipeak) <= 64, "モデル増幅量が安全検査の上限（約36 dB）を超えました。")
    impulse = np.zeros(131072)
    impulse[0] = 1
    impulse_f = signal.sosfilt(forward, impulse)
    impulse_i = signal.sosfilt(inverse, impulse)
    err = float(abs(signal.sosfilt(forward, impulse_i) - impulse).max())
    tail = float(max(abs(impulse_i[-1024:]).max(), abs(impulse_f[-1024:]).max()))
    require(math.isfinite(err) and err < 1e-6 and math.isfinite(tail) and tail < 1e-7,
            "インパルスの合成誤差または末尾残留が過大です。")
    display = np.unique(np.r_[0, np.geomspace(1, len(hz)-1, 200).astype(int)])
    return {"design_rate": RATE, "roots": roots, "max_pole_radius": max(math.hypot(*p) for row in roots for p in row["poles"]),
            "max_zero_radius": max(math.hypot(*z) for row in roots for z in row["zeros"]),
            "forward_max_db": _db(fpeak), "inverse_max_db": _db(ipeak),
            "max_complex_composite_error": composite_error, "max_impulse_composite_error": err,
            "impulse_tail_peak": tail, "impulse_frames": len(impulse),
            "impulse_first_256": {"forward": impulse_f[:256].tolist(), "inverse": impulse_i[:256].tolist()},
            "response_hz": hz[display].tolist(), "forward_db": (20*np.log10(abs(f[display]))).tolist(),
            "inverse_db": (20*np.log10(abs(inv[display]))).tolist(),
            "forward_phase_rad": np.unwrap(np.angle(f))[display].tolist(),
            "inverse_phase_rad": np.unwrap(np.angle(inv))[display].tolist()}


@dataclass
class Profile:
    raw: bytes
    sha256: str
    report: dict
    words: tuple
    forward: np.ndarray
    inverse: np.ndarray
    inspection: dict


def load_profile(path, archive_dir=None):
    raw = Path(path).read_bytes()
    try:
        report = json.loads(raw)
        words = _read_words(report)
    except (KeyError, IndexError, TypeError, AttributeError, OverflowError) as exc:
        raise ValueError("不完全なMarigold診断JSONです。") from exc
    forward, inverse, roots = _sections(words)
    inspection = inspect_filters(forward, inverse, roots)
    sha = hashlib.sha256(raw).hexdigest()
    if archive_dir is not None:
        archive = Path(archive_dir)
        archive.mkdir(parents=True, exist_ok=True)
        target = archive / (sha + ".json")
        if target.exists():
            require(target.read_bytes() == raw, "保存済み診断JSONのハッシュを照合できません。")
        else:
            with tempfile.NamedTemporaryFile(dir=archive, delete=False) as temp:
                staging = Path(temp.name)
                try:
                    temp.write(raw)
                    temp.flush()
                    os.fsync(temp.fileno())
                except BaseException:
                    temp.close()
                    staging.unlink(missing_ok=True)
                    raise
            try:
                os.replace(staging, target)
            finally:
                staging.unlink(missing_ok=True)
    return Profile(raw, sha, report, words, forward, inverse, inspection)


def _check_cancel(cancel):
    if cancel is not None and cancel.is_set():
        raise InterruptedError("音声の準備を中断しました。")


def _run(args, cancel=None, **kwargs):
    executable = shutil.which(args[0])
    if not executable:
        raise RuntimeError(f"{args[0]} がPATHにありません。")
    _check_cancel(cancel)
    with subprocess.Popen([executable, *args[1:]], stderr=subprocess.PIPE,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **kwargs) as process:
        try:
            while True:
                _check_cancel(cancel)
                try:
                    out, err = process.communicate(timeout=0.2 if cancel is not None else None)
                    break
                except subprocess.TimeoutExpired:
                    continue
        except BaseException:
            process.kill()
            process.communicate()
            raise
        if process.returncode:
            raise ValueError(err.decode("utf-8", errors="replace").strip() or f"{args[0]} failed")
    return out


def _source_info(path, cancel):
    require(path.is_file() and path.suffix.lower() in {".wav", ".flac", ".m4a"},
            "ローカルのFLAC・WAV・M4Aファイルを指定してください。")
    args = ["ffprobe", "-v", "error", "-protocol_whitelist", "file,pipe",
            "-select_streams", "a:0", "-show_streams", "-of", "json", str(path)]
    streams = json.loads(_run(args, cancel=cancel, stdout=subprocess.PIPE))["streams"]
    require(len(streams) == 1, "音声ストリームを確認できません。")
    info = streams[0]
    rate, channels = int(info["sample_rate"]), int(info["channels"])
    require(8000 <= rate <= 384000 and channels in (1, 2),
            "対応範囲は8～384 kHzのモノラル／ステレオです。")
    bits = int(info.get("bits_per_raw_sample") or 0) or int(info.get("bits_per_sample") or 0)
    return {"codec": info["codec_name"], "source_rate": rate, "channels": channels,
            "bit_depth": bits or None, "sample_format": info.get("sample_fmt"),
            "container_duration": float(info.get("duration") or 0)}


def _mapped_temp(frames, channels):
    # Closing the file handle after mapping leaves its lifetime attached to the
    # mapping. On Windows TemporaryFile uses delete-on-close. Array views held
    # by the UI worker remain valid after the track owner releases its reference.
    with tempfile.TemporaryFile() as file:
        file.truncate(frames * channels * 4)
        return np.memmap(file, mode="r+", dtype="<f4", shape=(frames, channels))


def _render(args, channels, cancel, file, stdin=None):
    _run(["ffmpeg", "-nostdin", "-v", "error", "-xerror", *args,
          "-c:a", "pcm_f32le", "-f", "f32le", "pipe:1"], cancel=cancel, stdout=file, stdin=stdin)
    size = file.seek(0, os.SEEK_END)
    require(size > 0 and size % (4*channels) == 0, "デコーダーのPCM長が不正です。")
    return np.memmap(file, mode="r", dtype="<f4", shape=(size // (4*channels), channels))


def _decode(path, rate, channels, cancel):
    args = ["-protocol_whitelist", "file,pipe", "-i", str(path), "-map", "0:a:0"]
    with tempfile.TemporaryFile() as native_file:
        source = _render(args, channels, cancel, native_file)
        if rate == RATE:
            return source, source
        # Read the same decoded PCM as the native observation tap. FFmpeg
        # maintains the resampler's delay line from beginning to end.
        native_file.seek(0)
        with tempfile.TemporaryFile() as resampled_file:
            args = ["-f", "f32le", "-ar", str(rate), "-ac", str(channels), "-i", "pipe:0", "-af", RESAMPLE]
            return source, _render(args, channels, cancel, resampled_file, stdin=native_file)


def _safe_peak(samples):
    require(np.isfinite(samples).all(), "PCMにNaNまたはInfinityが含まれています。")
    peak = float(np.abs(samples).max(initial=0))
    require(peak <= 64, "PCMのピークが安全検査の上限を超えました。")
    return peak


@dataclass
class Track:
    path: Path
    rate: int
    source_rate: int
    channels: int
    frames: int
    duration: float
    metadata: dict
    common_db: float
    audio: dict

    def close(self):
        self.audio.clear()


def prepare_track(path, profile: Profile, cancel=None, *, fixed_common_db=None):
    """Decode once per rate, pre-render continuous-state branches, then inspect every sample."""
    path = Path(path).resolve()
    info = _source_info(path, cancel)
    rate, channels = info["source_rate"], info["channels"]
    seconds = info["container_duration"]
    free = shutil.disk_usage(tempfile.gettempdir()).free
    # PCM scratch lives in the system temp directory, outside the music library.
    estimated_size = seconds * channels * 4 * (rate + (4 + int(rate != RATE)) * RATE)
    require(estimated_size < free, "一時PCMに必要なディスク空き容量がありません。")
    source, dry = _decode(path, rate, channels, cancel)
    _check_cancel(cancel)
    pcm = {name: _mapped_temp(len(dry), channels) for name in HOST_TAPS}
    shape = (len(profile.forward), 2, channels)
    state_b, state_model_a, state_model_b = (np.zeros(shape) for _ in range(3))
    peaks = dict.fromkeys(HOST_TAPS, 0.0)
    if rate != RATE:
        for start in range(0, len(source), BLOCK):
            _check_cancel(cancel)
            _safe_peak(source[start:start + BLOCK])
    for start in range(0, len(dry), BLOCK):
        _check_cancel(cancel)
        region = slice(start, start + BLOCK)
        a = dry[region]
        peaks["original"] = max(peaks["original"], _safe_peak(a))
        b, state_b = signal.sosfilt(profile.inverse, a, axis=0, zi=state_b)
        _safe_peak(b)
        b = b.astype("float32")
        ma, state_model_a = signal.sosfilt(profile.forward, a, axis=0, zi=state_model_a)
        mb, state_model_b = signal.sosfilt(profile.forward, b, axis=0, zi=state_model_b)
        for name, block in zip(HOST_TAPS, (a, b, ma, mb)):
            peaks[name] = max(peaks[name], _safe_peak(block))
            pcm[name][region] = block
    # Protect full-scale sinusoids at the predicted peak frequency AND this
    # particular recording (including nonsinusoidal peaks and SRC overshoot).
    transfer_gain = 10 ** (max(0, profile.inspection["forward_max_db"], profile.inspection["inverse_max_db"]) / 20)
    gain = CEILING / max(1, transfer_gain, max(peaks.values()))
    if fixed_common_db is not None:
        require(math.isfinite(fixed_common_db) and -100 <= fixed_common_db <= 0
                and fixed_common_db <= _db(gain) + 1e-9,
                "固定共通ゲインがこの音源・プロファイルの安全上限を超えています。全条件の減衰を見直してください。")
        gain = 10 ** (fixed_common_db / 20)
    for samples in pcm.values():
        for start in range(0, len(samples), BLOCK):
            _check_cancel(cancel)
            chunk = samples[start:start + BLOCK]
            chunk *= gain
            require(_safe_peak(chunk) <= CEILING + 1e-6, "共通ゲイン適用後のピークが上限を超えました。")
        samples.flags.writeable = False
    pcm["source"] = source
    info.update({"source_frames": len(source), "processing_rate": RATE,
                 "resampler": "identity" if rate == RATE else RESAMPLE, "processing_format": "SOS float64 / PCM float32",
                 "common_db": _db(gain), "sample_ceiling_dbfs": -3.0, "unattenuated_peaks": peaks,
                 "individual_db": {"original": 0.0, "flat": 0.0},
                 "profile_sha256": profile.sha256, "gain03_read_db": profile.report["eq"]["preampDb"],
                 "gain03_applied": False})
    return Track(path, RATE, rate, channels, len(dry), len(dry)/RATE, info, _db(gain), pcm)
