"""Local EXP-002 listening sessions and aligned analysis of measured PEQ conditions."""

import argparse
import hashlib
import math
from pathlib import Path
from threading import Event

import numpy as np

from hardware_lab import baseline, checkpoint, decomposition
from hardware_lab.decomposition_once import validate_measured_condition
from lab import analyzer, engine, study_profile
from lab.session import Session


def private_path(path):
    path = Path(path).resolve()
    repo = Path(__file__).resolve().parents[1]
    engine.require(not path.is_relative_to(repo) or path.is_relative_to(repo / ".lab-data"),
                   "個人の試聴データは .lab-data またはリポジトリ外に保存してください。")
    return path


def verified_profile(trial, readback_path):
    """Use the actual received words only after validating the experiment evidence."""
    factory, neutral = decomposition.load_sources(trial["factory"], trial["neutral"])
    obs = checkpoint.load_checkpoint(trial["observation"])
    for name, sample in (("factory", factory), ("neutral", neutral), ("observation", obs)):
        engine.require(sample.sha256 == trial[name + "_sha256"], "試聴セッションの基準原本が異なります。")
    path = Path(readback_path).resolve()
    measured = checkpoint.load_checkpoint(path)
    expected = decomposition.profile_replies(factory, neutral, trial["condition"])
    validate_measured_condition(path, measured, obs, factory, neutral, trial["condition"], expected)
    return study_profile.load_profile(path, trial, measured.sha256)


def create_session(factory_path, neutral_path, observation_path, readback_path, condition, template, out,
                   *, common_db=None, volume_db=-36.0):
    from lab.app import prepare

    out = private_path(out)
    _, state = Session.load(template)
    engine.require(state["track"] and state["track_sha256"] and state["device_id"] and state["end"] > state["start"],
                   "プレイヤーで音源、区間、Windows出力先を設定してセッションを保存してください。")
    engine.require(type(volume_db) in (int, float) and -80 <= volume_db <= -24 and round(volume_db, 1) == volume_db,
                   "試聴音量は −80〜−24 dB、0.1 dB単位で指定してください。")
    factory, neutral = decomposition.load_sources(factory_path, neutral_path)
    obs = checkpoint.load_checkpoint(observation_path)
    trial = dict(condition=condition, factory=str(Path(factory_path).resolve()), factory_sha256=factory.sha256,
                 neutral=str(Path(neutral_path).resolve()), neutral_sha256=neutral.sha256,
                 observation=str(Path(observation_path).resolve()), observation_sha256=obs.sha256,
                 endpoint_id=state["device_id"], volume_db=volume_db)
    path = Path(readback_path).resolve()
    profile = verified_profile(trial, path)
    # Round toward greater attenuation so the same value can be entered for every condition.
    limit = decomposition.catalogue(factory, neutral)["modelCommonGainDb"]
    trial["common_db"] = math.floor(limit * 10) / 10 if common_db is None else common_db
    engine.require(math.isfinite(trial["common_db"]) and -100 <= trial["common_db"] <= limit + 1e-9,
                   "共通ゲインは全候補のモデル上限以下で指定してください。")
    track, _ = prepare(Path(state["track"]), profile, state["track_sha256"], Event(), trial["common_db"])
    try:
        engine.require(state["end"] <= track.duration and state["end"] - state["start"] >= 0.01,
                       "同じ曲内で10 ms以上の区間を選択してください。")
        host_sha = track.metadata["host_original_sha256"]
    finally:
        track.close()
    journal = Session()
    state.update(profile=str(path), profile_sha256=profile.sha256, mode="Original", loop=True,
                 position=state["start"], volume_db=volume_db, analysis_visible=False, exp002=trial)
    journal.event("EXP-002 試聴準備", state["start"], dict(exp002=trial, readback_sha256=profile.sha256,
                  host_original_sha256=host_sha, track_sha256=state["track_sha256"], mode="Original",
                  region_seconds=[state["start"], state["end"]]))
    out.parent.mkdir(parents=True, exist_ok=True)
    journal.save(out, state)
    return journal, state


def _measure_session(journal, state, settings, channel, include_source_host):
    from lab.app import prepare

    trial = state["exp002"]
    profile = verified_profile(trial, state["profile"])
    engine.require(profile.sha256 == state["profile_sha256"], "試聴時の読戻し原本が異なります。")
    track, _ = prepare(Path(state["track"]), profile, state["track_sha256"], Event(), trial["common_db"])
    try:
        host_sha = study_profile.verify_prepared(journal, state, track)
        gain = 10 ** (state["volume_db"] / 20)
        options = dict(start=state["start"], end=state["end"], settings=settings, channel=channel)
        results = {}
        if include_source_host:
            results["source"] = analyzer.analyze(track.audio["source"], track.source_rate, **options)
            results["host"] = analyzer.analyze(track.audio["original"], track.rate, gain=gain, **options)
        results[trial["condition"]] = analyzer.analyze(track.audio["estimated_original"], track.rate, gain=gain, **options)
        return results, host_sha
    finally:
        track.close()


def _dbfs(value):
    return float(value) if np.isfinite(value) else None


def compare_sessions(base_path, candidate_path, out, *, settings=analyzer.Settings(), channel=0, dynamic_db=120):
    """Measure the same PCM interval and record one amplitude scale for all conditions."""
    out = private_path(out)
    jn, n = Session.load(base_path)
    js, s = Session.load(candidate_path)
    engine.require(dynamic_db in analyzer.DB_RANGES and channel in (0, 1), "表示レンジまたはチャンネルが無効です。")
    engine.require(all("exp002" in item for item in (n, s)) and n["exp002"]["condition"] == "N"
                   and s["exp002"]["condition"] != "N", "N と比較対象の EXP-002 セッションを指定してください。")
    for field in ("track_sha256", "device_id", "volume_db", "mode", "start", "end"):
        engine.require(n[field] == s[field], f"比較セッションの {field} が異なります。")
    engine.require(n["device_id"] == n["exp002"]["endpoint_id"], "試聴の出力先が固定条件と異なります。")
    for field in ("factory_sha256", "neutral_sha256", "observation_sha256", "endpoint_id", "common_db"):
        engine.require(n["exp002"][field] == s["exp002"][field], f"試聴条件の {field} が異なります。")
    results, n_hash = _measure_session(jn, n, settings, channel, True)
    second, s_hash = _measure_session(js, s, settings, channel, False)
    engine.require(n_hash == s_hash, "比較する全曲のHost Original PCMが異なります。")
    results.update(second)
    label = s["exp002"]["condition"]
    ref, alt = results["N"], results[label]
    engine.require(np.array_equal(ref.freq, alt.freq) and np.array_equal(ref.time_edges, alt.time_edges),
                   "モデル比較の時間または周波数軸が異なります。")
    delta = np.full(ref.heat.shape, np.nan, dtype=np.float32)
    np.subtract(alt.heat, ref.heat, out=delta, where=np.isfinite(alt.heat) & np.isfinite(ref.heat))
    out.mkdir(parents=True, exist_ok=False)
    arrays = {"difference_db": delta}
    metrics = {}
    for key, value in results.items():
        arrays.update({f"{key}_{name}": getattr(value, name)
                       for name in ("time_edges", "freq", "heat", "band_db")})
        metrics[key] = dict(rate=value.rate, rms_dbfs=_dbfs(value.rms_db), peak_dbfs=_dbfs(value.peak_db),
                            columns=len(value.heat), frames_per_column=value.frames_per_column)
    np.savez_compressed(out / "measurements.npz", **arrays)
    _figure(out / "comparison.png", results, label, delta, settings, dynamic_db, n["start"], n["end"])
    summary = dict(format="mg-dsp.exp002.listening-comparison.v1", measuredAt=baseline.now(),
                   interval=[n["start"], n["end"]], trackSha256=n["track_sha256"], endpointId=n["device_id"],
                   hostOriginalSha256=n_hash, commonDb=n["exp002"]["common_db"], volumeDb=n["volume_db"],
                   hostMode="Original", channel="LR"[channel], fft=settings.fft, hop=settings.hop,
                   window="periodic Hann", bandHz=[settings.band_lo, settings.band_hi],
                   amplitudeScaleDbfs=[-dynamic_db, 0], reference="PCM full scale",
                   metrics=metrics, kind="decoded source, rendered host, modelled device outputs",
                   difference=f"{label} minus N in dB; nonfinite cells undefined",
                   sessions=[dict(id=j.id, path=str(Path(p).resolve()), fileSha256=hashlib.sha256(Path(p).read_bytes()).hexdigest(),
                                  condition=state["exp002"]["condition"], readbackSha256=state["profile_sha256"],
                                  noteCount=len(j.notes)) for j, state, p in ((jn, n, base_path), (js, s, candidate_path))])
    baseline.save(out / "comparison.json", baseline.encode(summary))
    return summary


def _figure(path, results, label, delta, settings, dynamic_db, start, end):
    from matplotlib.figure import Figure
    fig = Figure(figsize=(13, 8), layout="constrained")
    axes = fig.subplots(2, 3, sharex=True).flat
    labels = {"source": "Decoded source", "host": "Host Original", "N": "Estimated device N",
              label: "Estimated device " + label}
    top = min(result.freq[-1] for result in results.values())
    bottom = max(20, max(result.freq[1] / 2 for result in results.values()))
    data = list(results.items()) + [("difference", results["N"])]
    for i, (key, result) in enumerate(data):
        ax = axes[i]
        difference = key == "difference"
        freq_edges = np.r_[result.freq[1:] - result.freq[1]/2, result.freq[-1] + result.freq[1]/2]
        image = (delta if difference else np.maximum(-dynamic_db, result.heat))[:, 1:]
        mesh = ax.pcolormesh(result.time_edges, freq_edges, image.T, shading="flat",
                             cmap="RdBu_r" if difference else "magma",
                             vmin=-12 if difference else -dynamic_db, vmax=12 if difference else 0,
                             rasterized=True)
        ax.set(yscale="log", ylim=(bottom, top), ylabel="Frequency (Hz)",
               title=(label + " minus N") if difference else labels[key])
        fig.colorbar(mesh, ax=ax, label="dB" if difference else "dBFS")
    ax = axes[5]
    for key in ("N", label):
        m = results[key]
        t = (m.time_edges[1:] + m.time_edges[:-1]) / 2
        ax.plot(t, m.band_db, label=key)
    ax.set(title=f"Band energy {settings.band_lo:g}–{settings.band_hi:g} Hz", ylabel="RMS (dBFS)")
    ax.legend()
    for ax in axes:
        ax.set(xlim=(start, end), xlabel="File time (s)")
    fig.savefig(path, dpi=120)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    session = sub.add_parser("session", help="Create a stopped Original-only player session from verified readback")
    for name in ("factory", "neutral", "observation", "readback", "template", "out"):
        session.add_argument("--" + name, type=Path, required=True)
    session.add_argument("--condition", choices=decomposition.CONDITIONS, required=True)
    session.add_argument("--common-db", type=float)
    session.add_argument("--volume-db", type=float, default=-36)
    compare = sub.add_parser("compare", help="Export a PNG, calibrated measurements and linked session IDs")
    for name in ("control", "candidate", "out"):
        compare.add_argument("--" + name, type=Path, required=True)
    compare.add_argument("--fft", type=int, choices=analyzer.FFT_SIZES, default=4096)
    compare.add_argument("--hop", type=int, default=1024)
    compare.add_argument("--band", type=float, nargs=2, default=[250, 2000], metavar=("LOW", "HIGH"))
    compare.add_argument("--channel", choices=("L", "R"), default="L")
    compare.add_argument("--range-db", type=int, choices=analyzer.DB_RANGES, default=120)
    args = parser.parse_args(argv)
    try:
        if args.action == "session":
            create_session(args.factory, args.neutral, args.observation, args.readback, args.condition,
                           args.template, args.out, common_db=args.common_db, volume_db=args.volume_db)
        else:
            compare_sessions(args.control, args.candidate, args.out, settings=analyzer.Settings(args.fft, args.hop, *args.band),
                             channel="LR".index(args.channel), dynamic_db=args.range_db)
        print(args.out)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        parser.exit(1, f"Stopped: {exc}\n")


if __name__ == "__main__":
    main()
