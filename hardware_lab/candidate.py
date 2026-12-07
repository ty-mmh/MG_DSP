"""Build the single observed EXP-001 B2 candidate in memory. No device I/O."""

import cmath
import hashlib
import math
import struct
from dataclasses import dataclass

from . import baseline
from .checkpoint import Checkpoint


_RATE = 96000
_Q30 = 1 << 30
_SOURCE_PROFILE_SHA256 = "7baaff105562a1d1495dcb6f1ab667370987ec5f4533a0b92b55be7b60eb9065"
_BAND_INDEX = 1
# 26B1228, B2, Marigold. For this exact draft the official tool sent -0.5 dB.
# Its automatic pre-gain algorithm is not a general property of a PK filter.
_PRE_GAIN_Q8 = -128
_PAYLOAD_BYTES = 63
_COMMANDS = {
    "write-selection": (0x0F, 1),
    "write-band": (0x09, 33),
    "write-enable-bands": (0x0A, 4),
    "write-pre-gain": (0x23, 2),
    "write-global-gain": (0x03, 2),
    "write-eq-flash": (0x01, 0),
}


@dataclass(frozen=True, slots=True)
class CandidateReport:
    name: str
    meaning: str
    report_id: int
    payload: bytes
    band: int | None = None


def _report(name, meaning, body, band=None):
    command, length = _COMMANDS[name]
    baseline.require(len(body) == length, "Unexpected B2 operation length.")
    header = bytes((1, command, length))
    return CandidateReport(name, meaning, baseline.REPORT_ID, (header + body).ljust(_PAYLOAD_BYTES, b"\0"), band)


def _round_js(value):
    """Math.round rounds half-integers toward positive infinity."""
    lower = math.floor(value)
    return lower if value - lower < 0.5 else lower + 1


def _check_stability(words):
    baseline.require(len(words) == 5 and all(type(w) is int and -(1 << 31) <= w < 1 << 31 for w in words),
                     "Quantized coefficient exceeds int32.")
    feedback1, feedback2 = words[3:]
    # Exact second-order Jury test for z² - feedback1*z/Q30 - feedback2/Q30.
    baseline.require(abs(feedback2) < _Q30 and _Q30 - feedback1 - feedback2 > 0 and
                     _Q30 + feedback1 - feedback2 > 0, "Unstable quantized PK denominator.")


def _pk_words(frequency, q, gain_db):
    # Official 26B1228 PK design: round denominator words before negating the feedback.
    gain = math.sqrt(10 ** (gain_db / 20))
    w = frequency * math.pi * 2 / _RATE
    alpha = math.sin(w) / (2 * q)
    divisor = 1 + alpha / gain
    b1 = -2 * math.cos(w) / divisor
    numerators = ((1 + alpha * gain) / divisor, b1, (1 - alpha * gain) / divisor)
    words = (*(_round_js(v * _Q30) for v in numerators),
             -_round_js(b1 * _Q30), -_round_js((1 - alpha / gain) / divisor * _Q30))
    _check_stability(words)
    return words


def _source(checkpoint):
    baseline.require(checkpoint.target.get("format") == baseline.FORMAT, "Expected a native Marigold readback.")
    baseline.validate_target(checkpoint.target["device"])
    baseline.validate_descriptor(bytes(checkpoint.target["descriptor"]))
    replies = checkpoint.replies
    baseline.require(len(replies) == 11 and all(isinstance(r, bytes) and len(r) == _PAYLOAD_BYTES for r in replies),
                     "Expected eleven complete 63-byte readback payloads.")
    for query, reply in zip(baseline.QUERIES, replies[:10], strict=True):
        baseline.check_reply(query, reply)
    baseline.require(replies[0][:3] == b"\x80\x0f\x00" and replies[9][:3] == b"\x80\x03\x02"
                     and replies[10][:3] == b"\x80\x23\x02", "Unexpected selection or gain reply header.")
    state = baseline.unpack_state(replies[:10])
    state["gain23Db"] = struct.unpack_from("<h", replies[10], 3)[0] / 256
    baseline.require(state == checkpoint.state, "Decoded checkpoint disagrees with its source bytes.")
    baseline.require(state["slot"] == 0 and state["gain03Db"] == 0 and state["gain23Db"] == 0 and
                     all(r[35] == 0 for r in replies[1:9]), "Expected B2 selection, band byte 35 and both gains at zero.")
    # Digest only of the eight ordered blocks of 20 coefficient bytes + 7 PEQ bytes.
    # Local filenames, timestamps, serial numbers and unused bytes are outside this identity.
    fingerprint = hashlib.sha256(b"".join(r[7:34] for r in replies[1:9])).hexdigest()
    baseline.require(fingerprint == _SOURCE_PROFILE_SHA256, "This source profile is outside the observed B2 trial.")
    return state["bands"]


def _response_maxima(original, candidate, centers):
    def magnitude(sections, z):
        total = 1.0
        for b0, b1, b2, f1, f2 in sections:
            total *= abs((b0 + z * (b1 + z * b2)) / (_Q30 - z * (f1 + z * f2)))
        return total

    # This is a sampled model check. The design grid also includes every center and both endpoints.
    frequencies = {i * (_RATE / 2) / 8192 for i in range(8193)} | set(centers)
    maxima = [-math.inf, -math.inf]
    for hz in frequencies:
        z = cmath.exp(-2j * math.pi * hz / _RATE)
        source, output = magnitude(original, z), magnitude(candidate, z)
        baseline.require(all(math.isfinite(x) and x > 0 for x in (source, output)), "Invalid modeled response.")
        maxima[0] = max(maxima[0], output)
        maxima[1] = max(maxima[1], output / source)
    output_db, relative_db = (20 * math.log10(x) for x in maxima)
    baseline.require(output_db < 0.001 and relative_db < 0.001, "Unexpected modeled amplification in B2.")
    return output_db, relative_db


def build_candidate(checkpoint: Checkpoint) -> tuple[CandidateReport, ...]:
    """Return the 13 constructed B2 WebHID reports. No report bytes are replayed."""
    bands = _source(checkpoint)
    reports = [_report("write-selection", "Custom 7 を選択", b"\x07")]
    original, candidate = [], []
    for band in bands:
        index, frequency = band["index"], band["frequencyHz"]
        source_q, source_gain = band["q"], band["gainDb"]
        baseline.require(band["typeCode"] == 2 and 20 <= frequency <= 20000 and
                         0.1 <= source_q <= 10 and -18 <= source_gain <= 12, "Outside the observed PK range.")
        # The UI uses 0.01 Q and 0.1 dB steps; the stored descriptors use signed Q8.
        q = _round_js(source_q / 0.01) * 0.01
        source_gain = _round_js(source_gain / 0.1) * 0.1
        measured_words = tuple(band["words"])
        baseline.require(_pk_words(frequency, q, source_gain) == measured_words and
                         _round_js(q * 256) == band["q"] * 256 and
                         _round_js(source_gain * 256) == band["gainDb"] * 256,
                         "Original coefficient or PEQ round-trip failed.")
        design_gain = source_gain
        if index == _BAND_INDEX:
            baseline.require(frequency == 1321 and q == 1.8 and source_gain == -2.6, "B2 target band mismatch.")
            design_gain = -3.6
        words = _pk_words(frequency, q, design_gain)
        original.append(measured_words)
        candidate.append(words)
        # Bytes within the 33-byte body: bank field at 32, five words at 4, PEQ at 24.
        # All reserved bytes, including the byte after the type, are constructed as zero.
        body = struct.pack("<BBBB5iHhhBxB", 0, index, 0, 0, *words, frequency,
                           _round_js(q * 256), _round_js(design_gain * 256), 2, 7)
        meaning = f"第{index + 1}段のPKをCustom 7へ設定（{frequency} Hz、Q {q:g}、{design_gain:g} dB）"
        reports.append(_report("write-band", meaning, body, index))
    peak, change = _response_maxima(original, candidate, [b["frequencyHz"] for b in bands])
    reports.extend((
        _report("write-enable-bands", f"全8段を適用。96 kHzモデルの評価点で最大 {peak:.4f} dB、"
                f"元の係数に対する最大変化 {change:.4f} dB", b"\0\0\xff\xff"),
        _report("write-pre-gain", "23 プレゲインを観測値 −0.5 dB に設定", struct.pack("<h", _PRE_GAIN_Q8)),
        _report("write-global-gain", "03 全体ゲインを 0 dB に設定", b"\0\0"),
        _report("write-eq-flash", "EQ の Flash 保存を要求。保存領域の全範囲は未確認", b""),
    ))
    return tuple(reports)
