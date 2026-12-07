"""EXP-001 eleven-read acquisition, evidence verification and offline comparison."""

import argparse
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import sys
from uuid import uuid4

from hardware_lab import baseline as base


STAGES = {
    "exp001-b2-11reads": ("pre", "post"),
    "exp001-after-replug": ("after-replug",),
    "exp001-b2-restore": ("before-restore", "after-restore", "after-restore-replug"),
    "exp001-b3-default": ("before-default", "after-default", "after-default-replug"),
}
GAIN23 = ("preGain23", None)
QUERIES = (*base.QUERIES, GAIN23)
WORD_NAMES = ("b0", "b1", "b2", "-a1", "-a2")
FORMAT = "mg-dsp.exp001.checkpoint.v1"
RUNS = base.RUNS.parent / "checkpoints"


@dataclass(frozen=True)
class Checkpoint:
    sha256: str
    stage: str
    target: dict
    state: dict
    replies: tuple[bytes, ...]
    report: dict


def _timestamp(text):
    value = datetime.fromisoformat(text.replace("Z", "+00:00"))
    base.require(value.tzinfo is not None, "Timestamp has no UTC offset")
    return value


def _stage(value):
    base.require(isinstance(value, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", value),
                 "Stage must be a short ASCII identifier")
    return value


def _request(query):
    # Gain 23 was observed in the official Marigold editor and subsequently
    # confirmed in independent B2/B3 readbacks. It belongs to this lab only.
    short = b"\x80\x23" if query == GAIN23 else base.request(*query)
    return short.ljust(63, b"\0")


def _check_reply(query, payload):
    if query == GAIN23:
        base.require(len(payload) == 63 and payload[:3] == b"\x80\x23\x02", "Unexpected gain 23 reply")
    else:
        base.check_reply(query, payload)
        if query[0] == "preamp":
            base.require(payload[2] == 2, "Unexpected gain 03 header")
        elif query[0] == "slot":
            base.require(payload[2] == 0, "Unexpected selection header")


def _check_trace(trace):
    base.require(isinstance(trace, list) and len(trace) == 2 * len(QUERIES), "Require eleven complete read pairs")
    replies = []
    for i, query in enumerate(QUERIES):
        tx, rx = trace[2*i:2*i+2]
        for seq, direction, row in ((2*i+1, "tx", tx), (2*i+2, "rx", rx)):
            index = row["bandIndex"]
            base.require(type(row["sequence"]) is int and row["sequence"] == seq and row["direction"] == direction
                         and type(row["reportId"]) is int and row["reportId"] == base.REPORT_ID
                         and (row["command"], index) == query
                         and (index is None or type(index) is int), "Trace sequence, report or query differs")
            _timestamp(row["timestamp"])
        base.require(base.report_bytes(tx["bytes"]) == _request(query),
                     "Recorded request differs from the eleven evidence queries")
        payload = base.report_bytes(rx["bytes"])
        _check_reply(query, payload)
        replies.append(payload)
    return tuple(replies)


def _validate_target(target):
    base.require(target["format"] == base.FORMAT, "Unknown target format")
    device = target["device"]
    base.validate_target(device)
    base.require(all(type(device.get(k)) is int for k in
                     ("vendor_id", "product_id", "usage_page", "usage", "interface_number", "bus_type", "release_number")),
                 "Invalid USB descriptor fields")
    base.require(all(isinstance(device.get(k), str) and device[k] for k in ("path", "serial_number")),
                 "Missing Windows HID binding")
    base.validate_descriptor(base.report_bytes(target["descriptor"]))


def _state(replies):
    state = base.unpack_state(replies[:10])
    state["gain23Db"] = int.from_bytes(replies[-1][3:5], "little", signed=True) / 256
    return state


def _parse(report, digest):
    stage = _stage(report["stage"])
    if report["format"] == FORMAT:
        base.require(re.fullmatch(r"[0-9a-f]{64}", report["referenceSha256"]), "Invalid reference digest")
    else:
        base.require(stage in STAGES.get(report["format"], ()), "Unknown checkpoint format or stage")
    base.require(report["status"] == "complete", "Incomplete readback")
    base.require(_timestamp(report["startedAt"]) <= _timestamp(report["endedAt"]), "Invalid capture interval")
    target = report["target"]
    _validate_target(target)
    replies = _check_trace(report["trace"])
    state = _state(replies)
    # A JSON boolean compares equal to an integer in Python. The original
    # checkpoint writers serialize all four decoded fields directly.
    base.require(json.dumps(state, sort_keys=True) == json.dumps(report["state"], sort_keys=True),
                 "Decoded summary differs from raw replies")
    return Checkpoint(digest, stage, target, state, replies, report)


def load_checkpoint(path):
    """Verify the named SHA sidecar, identity, all 22 trace rows and decoded state."""
    path = Path(path)
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    signature = path.with_suffix(".sha256").read_text(encoding="ascii").strip().split(maxsplit=1)
    base.require(signature == [digest, path.name], "Checkpoint digest or filename mismatch")
    try:
        return _parse(json.loads(raw), digest)
    except (KeyError, TypeError, AttributeError, IndexError) as exc:
        raise ValueError("Malformed eleven-read checkpoint") from exc


def compare_checkpoints(left, right):
    """Compare all 693 response bytes and decoded observations for one OS binding."""
    base.require(base.identity(left.target, right.target) == "matching-os-interface",
                 "Different device, USB binding or report descriptor")
    bands = []
    for a, z in zip(left.state["bands"], right.state["bands"], strict=True):
        changed_words = [k for k, x, y in zip(WORD_NAMES, a["words"], z["words"], strict=True) if x != y]
        metadata = {k: [a[k], z[k]] for k in ("frequencyHz", "q", "gainDb", "typeCode") if a[k] != z[k]}
        bands.append(dict(bandIndex=a["index"], changedWords=changed_words, metadataChanges=metadata))
    raw = []
    for (cmd, idx), a, z in zip(QUERIES, left.replies, right.replies, strict=True):
        offsets = [i for i, (x, y) in enumerate(zip(a, z, strict=True)) if x != y]
        raw.append(dict(command=cmd, bandIndex=idx, changedPayloadOffsets=offsets))
    return dict(beforeSha256=left.sha256, afterSha256=right.sha256,
                identity="matching-os-interface", physicalContinuity="operator-observation-required",
                readableFields={k: [left.state[k], right.state[k]] for k in ("slot", "gain03Db", "gain23Db")},
                equalResponseCount=sum(not row["changedPayloadOffsets"] for row in raw),
                equalPayloadBytes=693 - sum(len(row["changedPayloadOffsets"]) for row in raw),
                equalWords=40 - sum(len(row["changedWords"]) for row in bands),
                equalMetadataBands=sum(not row["metadataChanges"] for row in bands), bands=bands, raw=raw)


@contextmanager
def bound_handle(hid, reference, report):
    """Keep the verified Windows interface open for a complete experiment."""
    devices = hid.enumerate(base.VID, base.PID)
    base.require(len(devices) == 1, "Expected exactly one Marigold interface")
    device = devices[0]
    base.validate_target(device)
    with closing(hid.device()) as handle:
        handle.open_path(device["path"])
        base.require(handle.get_product_string() == device["product_string"] and
                     handle.get_serial_number_string() == device["serial_number"], "Opened device differs")
        target = dict(format=base.FORMAT, device=dict(device, path=device["path"].decode("utf8")),
                      descriptor=list(handle.get_report_descriptor()))
        report["target"] = target
        _validate_target(target)
        base.require(base.identity(reference.target, target) == "matching-os-interface",
                     "Reference target, Windows binding or HID descriptor differs")
        yield handle, target


def read_queries(handle, run, report):
    """Acquire the eleven allowlisted replies on an already verified interface."""
    with (run / "trace.jsonl").open("x", encoding="utf8") as journal:
        def record(query, direction, packet):
            row = dict(sequence=len(report["trace"])+1, timestamp=base.now(), direction=direction,
                       command=query[0], bandIndex=query[1], reportId=packet[0] if packet else None,
                       bytes=list(packet[1:]))
            report["trace"].append(row)
            journal.write(json.dumps(row) + "\n")
            journal.flush()

        def quiet():
            pending = bytes(handle.read(64, 5))
            if pending:
                record(("unsolicited", None), "rx", pending)
                raise ValueError("Unsolicited input; stopped")

        for query in QUERIES:
            quiet()
            packet = bytes([base.REPORT_ID]) + _request(query)
            record(query, "tx", packet)
            base.require(handle.write(packet) == 64, "Short read request submission")
            reply = bytes(handle.read(64, 1000))
            record(query, "rx", reply)
            base.require(len(reply) == 64 and reply[0] == base.REPORT_ID, "Missing or unexpected HID response")
            _check_reply(query, reply[1:])
        quiet()


def capture(hid, reference, stage, root=RUNS):
    """Issue one read per allowed query and preserve any incomplete attempt."""
    _stage(stage)
    reference = load_checkpoint(reference)
    run = Path(root) / uuid4().hex
    run.mkdir(parents=True, exist_ok=False)
    report = dict(format=FORMAT, stage=stage, referenceSha256=reference.sha256,
                  startedAt=base.now(), status="incomplete", trace=[])
    try:
        with bound_handle(hid, reference, report) as (handle, _):
            read_queries(handle, run, report)
        report["state"] = _state(_check_trace(report["trace"]))
        report["endedAt"] = base.now()
        report["status"] = "complete"
        _parse(report, "")
    except BaseException as exc:
        report.update(status="incomplete", endedAt=base.now(), error=str(exc))
        raise
    finally:
        base.save(run / "capture.json", base.encode(report))
    comparison = compare_checkpoints(reference, load_checkpoint(run / "capture.json"))
    base.save(run / "comparison.json", base.encode(comparison))
    return run, comparison


def main(argv=None):
    parser = argparse.ArgumentParser(description="Read or verify EXP-001 checkpoints")
    sub = parser.add_subparsers(dest="action", required=True)
    verify = sub.add_parser("verify", help="Verify a complete eleven-read checkpoint")
    verify.add_argument("path", type=Path)
    compare = sub.add_parser("compare", help="Compare two complete checkpoints")
    compare.add_argument("left", type=Path)
    compare.add_argument("right", type=Path)
    live = sub.add_parser("capture", help="Read selection, eight bands, gain 03 and gain 23 once")
    live.add_argument("--reference", type=Path, required=True)
    live.add_argument("--stage", required=True)
    args = parser.parse_args(argv)
    try:
        if args.action == "verify":
            sample = load_checkpoint(args.path)
            result = dict(stage=sample.stage, sha256=sample.sha256, verifiedResponses=len(sample.replies))
        elif args.action == "compare":
            result = compare_checkpoints(load_checkpoint(args.left), load_checkpoint(args.right))
        else:
            base.require(sys.platform == "win32", "Live acquisition requires Windows")
            import hid
            run, result = capture(hid, args.reference, args.stage)
            print("Local evidence:", run)
        print(json.dumps(result, indent=2))
    except (OSError, ValueError, ImportError) as exc:
        parser.exit(1, f"Stopped: {exc}\n")


if __name__ == "__main__":
    main()
