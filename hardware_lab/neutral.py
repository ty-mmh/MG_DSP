"""EXP-001 D, Device Neutral PEQ. Construct and check a plan without HID access."""

from copy import deepcopy
import hashlib
import math
import struct

from . import baseline, candidate, checkpoint as cp


# SHA-256 of the 11 *response payloads* immediately after C's selection of 7.
# A live preflight compares every byte to the operator's saved source checkpoint.
_REFERENCE_PAYLOAD_SHA256 = "e25571213170dcdb1bdb1201e5fbff8b2c41b27e5ce65b5a28232b89e3000ab4"
_Q30 = 1 << 30
_RATE = 96000


def _source(reference):
    baseline.require(reference.stage == "c-select-after" and reference.report["format"] == cp.FORMAT,
                     "D requires the immediate readback of the stage C selection")
    cp._validate_target(reference.target)
    replies = reference.replies
    baseline.require(len(replies) == len(cp.QUERIES), "Expected all eleven readbacks")
    for reply, query in zip(replies, cp.QUERIES, strict=True):
        cp._check_reply(query, reply)
    digest = hashlib.sha256(b"".join(replies)).hexdigest()
    baseline.require(digest == _REFERENCE_PAYLOAD_SHA256, "D baseline response fingerprint differs")
    state = cp._state(replies)
    baseline.require(state == reference.state, "D baseline summary differs from received bytes")
    baseline.require(state["slot"] == 7 and state["gain03Db"] == state["gain23Db"] == 0
                     and all(r[35] == 7 for r in replies[1:9]), "Expected selection 7 and both gains at 0 dB")
    return state


def _unity(words):
    candidate._check_stability(words)
    b0, b1, b2, f1, f2 = words
    baseline.require((b0, b1, b2) == (_Q30, -f1, -f2), "Quantized PK numerator differs from denominator")


def expected_state(reference):
    """Derive the expected 11-query state from the verified measured source."""
    expected = deepcopy(_source(reference))
    for band in expected["bands"]:
        baseline.require(band["typeCode"] == 2 and 20 <= band["frequencyHz"] <= 20000,
                         "Expected a stage C PK band")
        # The official editor designs from displayed Q (0.01) and gain (0.1 dB);
        # the device returns Q8.8 PEQ metadata, which must round-trip separately.
        q = candidate._round_js(band["q"] / 0.01) * 0.01
        gain = candidate._round_js(band["gainDb"] / 0.1) * 0.1
        baseline.require(0.1 <= q <= 10 and -18 <= gain <= 12
                         and candidate._round_js(q * 256) == band["q"] * 256
                         and candidate._round_js(gain * 256) == band["gainDb"] * 256,
                         "D source PEQ metadata round-trip failed")
        original = candidate._pk_words(band["frequencyHz"], q, gain)
        baseline.require(original == tuple(band["words"]), "D source integer coefficients differ from PK design")
        words = candidate._pk_words(band["frequencyHz"], q, 0.0)
        _unity(words)
        band.update(gainDb=0.0, words=list(words))
    return expected


def build_plan(reference: cp.Checkpoint) -> tuple[candidate.CandidateReport, ...]:
    """Eight freshly encoded PK sections in Custom 7, followed by the B2 apply mask."""
    reports = []
    for band in expected_state(reference)["bands"]:
        index, hz, q = band["index"], band["frequencyHz"], band["q"]
        body = struct.pack("<BBBB5iHhhBxB", 0, index, 0, 0, *band["words"], hz, int(q * 256), 0, 2, 7)
        reports.append(candidate._report("write-band", f"第{index + 1}段 {hz} Hz PKを0 dBに設定", body, index))
    reports.append(candidate._report("write-enable-bands", "Custom 7の全8段を適用", bytes((0, 0, 255, 255))))
    return tuple(reports)


def _peak_increase(bands):
    """Numerical maximum of 1/|H_source| over DC..Nyquist, including endpoints."""
    import numpy as np
    from scipy import optimize, signal

    sos = np.array([[*b["words"][:3], _Q30, -b["words"][3], -b["words"][4]] for b in bands],
                   dtype=np.float64) / _Q30
    hz = np.unique(np.r_[np.linspace(0, _RATE / 2, 32769), [b["frequencyHz"] for b in bands]])
    levels = np.abs(signal.sosfreqz(sos, worN=hz, fs=_RATE)[1])
    baseline.require(np.isfinite(levels).all() and np.all(levels > 0), "Invalid source model response")
    peak_index = int(np.argmin(levels))
    frequency, lowest = float(hz[peak_index]), float(levels[peak_index])
    for i in signal.find_peaks(-levels, prominence=1e-10)[0]:
        def magnitude(f):
            return abs(signal.sosfreqz(sos, worN=[f], fs=_RATE)[1][0])

        optimum = optimize.minimize_scalar(magnitude, bounds=(hz[i - 1], hz[i + 1]), method="bounded")
        baseline.require(optimum.success and math.isfinite(optimum.fun) and optimum.fun > 0,
                         "Source response minimum could not be refined")
        if optimum.fun < lowest:
            frequency, lowest = float(optimum.x), float(optimum.fun)
    return frequency, -20 * math.log10(lowest)


def validate_reports(reference, reports):
    """Verify all nine frames against the decoded source and return the expected state."""
    reports = tuple(reports)
    expected = expected_state(reference)
    baseline.require(len(reports) == 9, "Expected eight bands and one apply request")
    for index, report in enumerate(reports):
        baseline.require(isinstance(report, candidate.CandidateReport), "Expected D report object")
        payload = report.payload
        baseline.require(type(report.report_id) is int and report.report_id == baseline.REPORT_ID
                         and type(payload) is bytes and len(payload) == 63, "Unexpected D report or size")
        if index == 8:
            baseline.require(report.name == "write-enable-bands" and report.band is None
                             and payload == bytes((1, 10, 4, 0, 0, 255, 255)).ljust(63, b"\0"),
                             "Expected only the observed final apply mask")
            continue
        baseline.require(report.name == "write-band" and type(report.band) is int and report.band == index
                         and payload[:7] == bytes((1, 9, 33, 0, index, 0, 0))
                         and payload[34:] == bytes((0, 7)).ljust(29, b"\0"), "Unexpected D band frame")
        words = struct.unpack_from("<5i", payload, 7)
        _unity(words)
        band = expected["bands"][index]
        metadata = struct.unpack_from("<HhhB", payload, 27)
        baseline.require(words == tuple(band["words"])
                         and metadata == (band["frequencyHz"], int(band["q"] * 256), 0, 2),
                         "D report differs from the neutral design")
    return expected


def analyze(reference, reports):
    """Validate the actual plan, then measure the change from the original integers."""
    expected = validate_reports(reference, reports)
    hz, increase = _peak_increase(reference.state["bands"])
    changed_words = sum(x != y for a, b in zip(reference.state["bands"], expected["bands"], strict=True)
                        for x, y in zip(a["words"], b["words"], strict=True))
    return dict(designRateHz=_RATE, exactIdentityBands=8, stableBands=8, sourceMinDb=-increase,
                neutralResponseDb=0.0, peakIncreaseDb=increase, peakFrequencyHz=hz,
                changedCoefficientWords=changed_words, searchRangeHz=[0, _RATE // 2], gridIntervals=32768)
