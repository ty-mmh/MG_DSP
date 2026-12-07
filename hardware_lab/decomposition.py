"""EXP-002 offline conditions derived from two measured, signed checkpoints."""

import argparse
import hashlib
from pathlib import Path

import numpy as np
from scipy import signal

from hardware_lab import baseline as base, checkpoint as cp, neutral, neutral_once
from lab import engine


CONDITIONS = ("N", *(f"S{i}" for i in range(1, 9)), "F7")


def _validate_sources(factory, neutral_sample):
    base.require(neutral_sample.stage == "d-first-band-after" and
                 neutral_sample.report["format"] == cp.FORMAT, "Expected the measured stage D neutral readback")
    base.require(base.identity(factory.target, neutral_sample.target) == "matching-os-interface",
                 "Factory and neutral checkpoints have different device bindings")
    # The D plan authenticates C's complete reference payload and reconstructs the
    # expected D bytes for verification only. Conditions below use received bytes.
    expected = neutral_once._expected_replies(factory, neutral.build_plan(factory))
    base.require(neutral_sample.replies == expected, "Stage D neutral evidence differs from the 693 expected bytes")
    base.require(cp._timestamp(factory.report["endedAt"]) <= cp._timestamp(neutral_sample.report["startedAt"]),
                 "Neutral evidence predates the factory reference")


def load_sources(factory_path, neutral_path):
    """Verify both complete read traces, checksums, source profiles and device binding."""
    factory = cp.load_checkpoint(factory_path)
    neutral_sample = cp.load_checkpoint(neutral_path)
    _validate_sources(factory, neutral_sample)
    return factory, neutral_sample


def profile_replies(factory, neutral_sample, condition):
    """Predict the eleven replies by substituting complete, measured band payloads."""
    _validate_sources(factory, neutral_sample)
    base.require(condition in CONDITIONS, "Unknown EXP-002 condition")
    if condition == "N":
        return neutral_sample.replies
    if condition == "F7":
        return factory.replies
    reply_index = int(condition[1:])  # reply 0 is the selected slot
    replies = list(neutral_sample.replies)
    replies[reply_index] = factory.replies[reply_index]
    return tuple(replies)


def condition_model(replies):
    """Forward response relative to N; inverse peak is the increase for the return to N."""
    bands = cp._state(replies)["bands"]
    words = [b["words"] for b in bands]
    forward, inverse, roots = engine._sections(words)
    inspected = engine.inspect_filters(forward, inverse, roots)
    # Keep the nearest evaluated frequencies for the separately refined maxima.
    hz = np.unique(np.r_[np.linspace(0, engine.RATE / 2, 32769), [b["frequencyHz"] for b in bands]])
    amplitude = abs(signal.sosfreqz(forward, worN=hz, fs=engine.RATE)[1])
    impulse = np.zeros(inspected["impulse_frames"])
    impulse[0] = 1
    impulse_peak = float(np.max(np.abs(signal.sosfilt(forward, impulse))))
    base.require(np.isfinite(impulse_peak), "Non-finite forward impulse response")
    return dict(designRateHz=engine.RATE, maxPoleRadius=inspected["max_pole_radius"],
                maxZeroRadius=inspected["max_zero_radius"], forwardMaxDb=inspected["forward_max_db"],
                inverseMaxDb=inspected["inverse_max_db"], forwardMaxHz=float(hz[np.argmax(amplitude)]),
                inverseMaxHz=float(hz[np.argmin(amplitude)]), peakLocationGridStepHz=engine.RATE / 65536,
                responseHz=inspected["response_hz"], forwardDb=inspected["forward_db"],
                forwardPhaseRad=inspected["forward_phase_rad"], impulseFrames=inspected["impulse_frames"],
                impulseFirst256=inspected["impulse_first_256"]["forward"], impulsePeak=impulse_peak,
                maxCompositeImpulseError=inspected["max_impulse_composite_error"])


def catalogue(factory, neutral_sample):
    """Build all ten predicted conditions with provenance and a shared model gain limit."""
    profiles = {}
    for condition in CONDITIONS:
        replies = profile_replies(factory, neutral_sample, condition)
        state = cp._state(replies)
        profiles[condition] = dict(
            payloadsSha256=hashlib.sha256(b"".join(replies)).hexdigest(),
            slot=state["slot"], gain03Db=state["gain03Db"], gain23Db=state["gain23Db"],
            bands=[dict(b, bandNumber=b["index"] + 1, replyPosition35=r[35])
                   for b, r in zip(state["bands"], replies[1:9], strict=True)],
            model=condition_model(replies))
    # Include the inverse bound used by the ordinary player when it prepares both
    # branches. Track-specific SRC and nonsinusoidal peaks require a separate check.
    peak_db = max(max(p["model"]["forwardMaxDb"], p["model"]["inverseMaxDb"]) for p in profiles.values())
    return dict(format="mg-dsp.exp002.catalogue.v1", kind="offline-predictions",
                factorySha256=factory.sha256, neutralSha256=neutral_sample.sha256,
                target=factory.target, reportId=base.REPORT_ID,
                sourceStages=[factory.stage, neutral_sample.stage], profiles=profiles,
                modelCommonGainDb=-3.0 - max(0.0, peak_db), sampleCeilingDbfs=-3.0,
                requiresFullTrackPeakCheck=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description="EXP-002 offline N, S1-S8 and F7 model catalogue")
    parser.add_argument("--factory", type=Path, required=True, help="Stage C post-selection checkpoint")
    parser.add_argument("--neutral", type=Path, required=True, help="Stage D final neutral checkpoint")
    parser.add_argument("--out", type=Path, required=True, help="Local output directory for catalogue.json and SHA")
    args = parser.parse_args(argv)
    try:
        factory, neutral_sample = load_sources(args.factory, args.neutral)
        summary = catalogue(factory, neutral_sample)
        out = args.out.resolve()
        repo = Path(__file__).resolve().parents[1]
        base.require(not out.is_relative_to(repo) or out.is_relative_to(repo / ".lab-data"),
                     "Store private evidence in .lab-data or outside the repository")
        out.mkdir(parents=True, exist_ok=True)
        dest = out / "catalogue.json"
        base.save(dest, base.encode(summary))
        print(f"10 offline profiles, model common gain {summary['modelCommonGainDb']:.3f} dB. {dest}")
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Stopped: {exc}\n")


if __name__ == "__main__":
    main()
