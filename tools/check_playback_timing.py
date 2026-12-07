"""Time ordinary playback and live analysis with digital silence at the output.

Example (from the project directory):
    python tools/check_playback_timing.py "track.flac" --profile "local-diagnostic.json" --device Marigold --start 113 --seconds 8 --repeat 3

Prints JSON lines with aggregate measurements only. Does not capture an input
or loopback stream. PortAudio's DAC timestamps are scheduling estimates.
"""

import argparse
from contextlib import ExitStack
import json
import math
from pathlib import Path
import sys
import tempfile
import time
import tkinter as tk
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from lab import app, output
from lab.analyzer import VIEWS


def summary(values):
    values = np.asarray(values)
    return {k: round(float(v), 3) for k, v in zip(
        ("p50", "p95", "p99", "max"), np.percentile(values, (50, 95, 99, 100)))}


def muted_stream(native_open, selected, player, rows, latency):
    def open_output(**kwargs):
        if kwargs["device"] != selected.index:
            raise ValueError("測定対象以外の出力先が要求されました。")
        render = kwargs["callback"]
        scratch = np.empty((kwargs["blocksize"], kwargs["channels"]), dtype="float32")
        if latency is not None:
            kwargs["latency"] = latency

        def callback(native, frames, timing, status):
            # The player's renderer receives a separate buffer. Real device
            # memory contains silence throughout, including every error path.
            native.fill(0)
            enter = time.perf_counter()
            scratch_block = scratch[:frames] if frames <= len(scratch) else np.empty_like(native)
            start = player.transport.frame
            try:
                render(scratch_block, frames, timing, status)
            finally:
                done = time.perf_counter()
                native.fill(0)
                rows.append((enter, timing.outputBufferDacTime, timing.currentTime, done-enter,
                             frames, bool(status.output_underflow), bool(native.any()),
                             float(np.abs(scratch_block).max(initial=0)), start, player.transport.frame))

        kwargs["callback"] = callback
        return native_open(**kwargs)
    return open_output


def run_trial(player, mode, args, rows, draws, pump):
    player.book.select(0 if mode == "notes" else 1)
    player.seek(args.start)
    pump(.5)
    rows.clear()
    draws.clear()
    player.play()
    if player.output is None:
        raise RuntimeError("指定した WASAPI ストリームを開けませんでした。")
    sink = player.output
    rate = player.track.rate
    target = round(args.seconds * rate)
    first_frame = round(args.start * rate)
    try:
        reported_latency = sink.stream.latency
        pump(max(5, args.seconds * 2), lambda: player.output is None or
             (rows and rows[-1][9] - first_frame >= target))
    finally:
        player.pause(log=False)
    if len(rows) < 2:
        raise RuntimeError("測定可能なコールバックを取得できませんでした。")
    times = np.asarray(rows)
    host = np.diff(times[:, 0]) * 1000
    dac = np.diff(times[:, 1]) * 1000
    # Compare the first and last callback entry without including UI polling
    # delay, stream start-up time or the final block's future presentation.
    frames = times[:, 4]
    render_span = round(float(frames[:-1].sum() / rate), 6)
    return dict(
        mode=mode, callbacks=len(rows), complete=bool(frames.sum() >= target),
        audio_span_s=render_span, host_span_s=round(float(times[-1, 0]-times[0, 0]), 6),
        frames=int(frames.sum()), host_gap_ms=summary(host), dac_estimated_gap_ms=summary(dac),
        host_over_20ms=int((host > 20).sum()), dac_estimated_over_20ms=int((dac > 20).sum()),
        render_ms=summary(times[:, 3] * 1000),
        dac_estimated_lead_ms=summary((times[:, 1]-times[:, 2]) * 1000),
        output_latency_ms=round(1000 * reported_latency, 3),
        draw_calls=len(draws), plot_update_ms=summary(draws) if draws else None,
        reported_underflows=int(times[:, 5].sum()), nonzero_output_blocks=int(times[:, 6].sum()),
        peak_before_mute=round(float(times[:, 7].max()), 7),
        discontinuous_transport_frames=int(np.count_nonzero(times[1:, 8] != times[:-1, 9])),
        stream_error=sink.error)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("audio", type=Path, nargs="?")
    parser.add_argument("--profile", type=Path, help="local Marigold single-diagnostic JSON")
    parser.add_argument("--list-devices", action="store_true")
    parser.add_argument("--device", help="unique WASAPI output name or unique part of the name")
    parser.add_argument("--start", type=float, default=0, help="start position in seconds")
    parser.add_argument("--seconds", type=float, default=8, help="rendered seconds per trial")
    parser.add_argument("--repeat", type=int, default=1, help="number of paired trials, alternating order")
    parser.add_argument("--view", choices=VIEWS, default="Spectrogram", help="live analysis view to compare with notes")
    parser.add_argument("--latency-ms", type=float, help="optional test override of WASAPI suggested latency")
    args = parser.parse_args()
    if args.list_devices:
        for device in output.devices():
            print(device.name)
        return
    if not args.audio or not args.audio.is_file() or not args.device or not args.device.strip():
        parser.error("ローカル音源と --device を指定してください。")
    profile = args.profile if args.profile is not None else app.BASELINE
    if not profile.is_file():
        parser.error("--profile で手元の Marigold の単体診断 JSON を指定してください。")
    if (not math.isfinite(args.start) or args.start < 0 or not math.isfinite(args.seconds)
            or args.seconds < 1 or args.repeat < 1):
        parser.error("開始は0秒以上、測定時間と反復回数は1以上で指定してください。")
    if args.latency_ms is not None and (not math.isfinite(args.latency_ms) or args.latency_ms <= 0):
        parser.error("--latency-ms は正の有限数です。")

    with tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
        stack.enter_context(patch.object(app, "DATA", Path(folder) / "runtime"))
        root = tk.Tk()
        root.withdraw()
        root.overrideredirect(True)
        root.attributes("-alpha", 0.0)
        player = app.Player(root)
        root.geometry("1170x820+0+0")
        root.deiconify()
        ui_errors = []
        root.report_callback_exception = lambda typ, exc, tb: ui_errors.append(str(exc))

        def pump(seconds, until=None):
            end = time.perf_counter() + seconds
            while time.perf_counter() < end:
                root.update()
                if ui_errors:
                    raise RuntimeError(ui_errors[0])
                if until and until():
                    break
                time.sleep(.003)

        try:
            matches = [(key, d) for key, d in player.device_map.items()
                       if args.device.casefold() in d.name.casefold()]
            if len(matches) != 1:
                raise ValueError("選択した名称が一意ではありません。--list-devices で出力先を確認してください。")
            selection, device = matches[0]
            player.device_name.set(selection)
            rows, draws = [], []
            latency = args.latency_ms / 1000 if args.latency_ms is not None else None
            guarded = muted_stream(output.sd.OutputStream, device, player, rows, latency)
            stack.enter_context(patch.object(output.sd, "OutputStream", guarded))
            draw = player.analysis._draw

            def measured_draw(*params):
                started = time.perf_counter()
                try:
                    return draw(*params)
                finally:
                    draws.append((time.perf_counter() - started) * 1000)

            stack.enter_context(patch.object(player.analysis, "_draw", measured_draw))
            player.begin_load(args.audio.resolve(), profile.resolve())
            while player.pending:
                pump(.1)
            if player.track is None:
                raise RuntimeError("音源の準備に失敗しました。")
            if args.start + args.seconds > player.track.duration:
                raise ValueError("指定区間が音源の長さを超えています。")
            player.analysis.view.set(args.view)
            player.analysis.refresh()
            print(json.dumps(dict(source_rate=player.track.source_rate, processing_rate=player.track.rate,
                                  endpoint=device.name, mix_format=device.mix_format, start_s=args.start,
                                  seconds=args.seconds, analysis=player.analysis.snapshot_preferences(),
                                  suggested_latency_ms=args.latency_ms), ensure_ascii=True), flush=True)
            failed = False
            for idx in range(args.repeat):
                live = args.view.lower()
                modes = ("notes", live) if idx % 2 == 0 else (live, "notes")
                for mode in modes:
                    report = run_trial(player, mode, args, rows, draws, pump)
                    print(json.dumps({"pair": idx + 1, **report}), flush=True)
                    failed |= (not report["complete"] or bool(report["nonzero_output_blocks"]) or
                               bool(report["stream_error"]) or bool(report["discontinuous_transport_frames"]))
            if failed:
                raise SystemExit(1)
        finally:
            with patch.object(app.messagebox, "askyesnocancel", return_value=False):
                player.close()


if __name__ == "__main__":
    main()
