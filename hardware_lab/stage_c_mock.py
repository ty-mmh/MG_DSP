"""In-memory model of the 13 observed B2 operations. No device transport."""

from copy import deepcopy
import struct

from .baseline import REPORT_ID, require
from .candidate import CandidateReport, _pk_words


_PEQ_FIELDS = ("frequencyHz", "q", "gainDb", "typeCode")
_ORDER = (
    ("write-selection", 0x0F, 1),
    *(("write-band", 0x09, 33) for _ in range(8)),
    ("write-enable-bands", 0x0A, 4),
    ("write-pre-gain", 0x23, 2),
    ("write-global-gain", 0x03, 2),
    ("write-eq-flash", 0x01, 0),
)


def _expected_state(before):
    """Expected values independent of the candidate's serialization and its labels."""
    require(before["slot"] == 0 and before["gain23Db"] == before["gain03Db"] == 0,
            "Expected the B2 starting selection and gains.")
    bands = before["bands"]
    require(len(bands) == 8 and all(b["index"] == i and len(b["words"]) == 5
                                   for i, b in enumerate(bands)), "Expected eight ordered stages.")
    source = bands[1]
    require((source["frequencyHz"], source["q"], source["gainDb"], source["typeCode"])
            == (1321, 461 / 256, -666 / 256, 2), "Unexpected B2 target stage.")
    expected = deepcopy(before)
    expected.update(slot=7, gain23Db=-0.5)
    expected["bands"][1].update(words=list(_pk_words(1321, 1.8, -3.6)), gainDb=-922 / 256)
    return expected


def _decode(reports, expected):
    """Validate the entire script before the first simulated send."""
    reports = tuple(reports)
    require(len(reports) == len(_ORDER), "Expected exactly 13 reports.")
    operations = []
    for position, (report, (name, opcode, length)) in enumerate(zip(reports, _ORDER)):
        require(isinstance(report, CandidateReport), "Expected a candidate report.")
        payload = report.payload
        band = position - 1 if name == "write-band" else None
        require(report.name == name and type(report.report_id) is int and report.report_id == REPORT_ID
                and type(report.band) is type(band) and report.band == band,
                f"Report {position + 1}: unexpected operation, report ID or band.")
        require(isinstance(payload, bytes) and len(payload) == 63 and
                payload[:3] == bytes((1, opcode, length)) and not any(payload[3 + length:]),
                f"Report {position + 1}: invalid header, report size or padding.")
        if band is not None:
            require(payload[3:7] == bytes((0, band, 0, 0)) and payload[34:36] == bytes((0, 7)),
                    "Invalid stage index, reserved byte or Custom selection.")
            words = struct.unpack_from("<5i", payload, 7)
            hz, q256, gain256, kind = struct.unpack_from("<HhhB", payload, 27)
            value = dict(index=band, words=list(words), frequencyHz=hz, q=q256 / 256,
                         gainDb=gain256 / 256, typeCode=kind)
            require(value == expected["bands"][band], f"Stage {band + 1} differs from the B2 model.")
        elif name == "write-selection":
            value = payload[3]
            require(value == expected["slot"], "Unexpected selection.")
        elif name == "write-enable-bands":
            require(payload[3:7] == b"\x00\x00\xff\xff", "Invalid apply mask.")
            value = None
        elif name in ("write-pre-gain", "write-global-gain"):
            value = struct.unpack_from("<h", payload, 3)[0] / 256
            key = "gain23Db" if name == "write-pre-gain" else "gain03Db"
            require(value == expected[key], "Unexpected gain value.")
        else:
            value = None
        operations.append((name, value))
    return operations


def _advance(model, name, value):
    applied = model["appliedState"]
    if name == "write-selection":
        applied["slot"] = value
    elif name == "write-band":
        model["stagedBands"][value["index"]] = value
    elif name == "write-enable-bands":
        applied["bands"] = deepcopy(model["stagedBands"])
    elif name == "write-pre-gain":
        applied["gain23Db"] = value
    elif name == "write-global-gain":
        applied["gain03Db"] = value
    elif name == "write-eq-flash":
        model["flashState"] = deepcopy(applied)


def _compare(current, before, expected):
    changed_words = 0
    changed_bands = []
    changed_fields = []
    matched_words = 0
    matched_fields = 0
    for number, (band, old, target) in enumerate(
            zip(current["bands"], before["bands"], expected["bands"]), 1):
        differences = sum(a != b for a, b in zip(band["words"], old["words"]))
        if differences:
            changed_bands.append(number)
        changed_words += differences
        changed_fields.extend({"bandNumber": number, "field": k} for k in _PEQ_FIELDS if band[k] != old[k])
        matched_words += sum(a == b for a, b in zip(band["words"], target["words"]))
        matched_fields += sum(band[k] == target[k] for k in _PEQ_FIELDS)
    return dict(changedWords=changed_words, changedBandNumbers=changed_bands,
                changedPeqFields=changed_fields, matchedExpectedWords=matched_words,
                matchedExpectedPeqFields=matched_fields, matchesExpected=current == expected)


def run_mock(checkpoint, reports, *, fail_before=None, uncertain_after=None):
    """Run once in memory. Fault positions count reports from one.

    An uncertain send stops at the last confirmed state and returns both outcomes.
    Staging starts unknown. Flash represents one hypothetical modeled snapshot.
    """
    require(fail_before is None or uncertain_after is None, "Choose at most one fault.")
    for position in (fail_before, uncertain_after):
        require(position is None or (type(position) is int and 1 <= position <= len(_ORDER)),
                "Fault position must be between 1 and 13.")
    before = checkpoint.state
    expected = _expected_state(before)
    operations = _decode(reports, expected)
    model = dict(stagedBands=[None] * 8, appliedState=deepcopy(before), flashState=None)
    attempted = completed = 0
    possible = None
    status = "completed"
    for position, (name, value) in enumerate(operations, 1):
        if position == fail_before:
            status = "stopped-before"
            break
        attempted += 1
        if position == uncertain_after:
            status = "uncertain-after"
            accepted = deepcopy(model)
            _advance(accepted, name, value)
            possible = {"notAccepted": deepcopy(model), "accepted": accepted}
            break
        _advance(model, name, value)
        completed += 1
    return dict(status=status, attemptedReports=attempted, completedReports=completed,
                failedAt=fail_before if fail_before is not None else uncertain_after,
                possibleStates=possible, comparison=_compare(model["appliedState"], before, expected),
                **model)
