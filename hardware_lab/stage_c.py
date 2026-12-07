"""EXP-001 stage C. Generate and compare reports offline. No HID transport."""

import argparse
import hashlib
import json
import sys
from pathlib import Path
from tempfile import mkdtemp

from .baseline import REPORT_ID, RUNS, report_bytes, require
from .candidate import build_candidate
from .checkpoint import load_checkpoint
from .stage_c_mock import run_mock


def verify_official(reports, trace, post):
    """Compare the B2 marker window, including the independent post-write readback."""
    require(trace["schema"] == "mg-dsp.official-webhid-trace.v1"
            and trace["source"] == "https://hub.moondroplab.tech/"
            and trace["scope"] == "top-frame-webhid-api", "Unexpected observer or origin")
    status, events = trace["status"], trace["events"]
    require(status["bound"] and not status["warnings"] and status["pending"] == status["dropped"] == 0
            and status["events"] == len(events), "Incomplete observer trace")
    require([e["seq"] for e in events] == list(range(1, len(events) + 1)), "Observer sequence gap")
    markers = [e for e in events if e["phase"] == "operator-mark"]

    def marker(note):
        found = [e["seq"] for e in markers if e.get("note") == note]
        require(len(found) == 1, "Missing or ambiguous B2 marker")
        return found[0]

    start, end = marker("B2 書き込み直前"), marker("B2 書き込み直後,成功")
    require(start < end, "Invalid B2 marker order")
    window = events[start:end - 1]
    sends = [e for e in window if e["phase"] == "call"]
    completions = [e for e in window if e["phase"] == "fulfilled"]
    inputs = [e for e in window if e["phase"] == "event"]
    require(len(sends) == len(completions) == 24 and len(inputs) == 11
            and len(window) == 59, "Unexpected events inside B2 window")
    require(len({e["call"] for e in sends}) == 24, "Repeated call ID")
    settled = {e["call"]: e for e in completions}
    require(len(settled) == 24, "Repeated completion")
    for e in sends:
        result = settled.get(e["call"])
        require(e["method"] == "sendReport" and e["direction"] == "host-to-device"
                and e["reportId"] == REPORT_ID and result and result["method"] == "sendReport"
                and result["seq"] > e["seq"], "Unmatched or unexpected send")
    require(len(reports) == 13, "Expected thirteen candidate reports")
    for n, (e, r) in enumerate(zip(sends[:13], reports, strict=True), start=1):
        require(e["reportId"] == r.report_id and report_bytes(e["bytes"]) == r.payload,
                f"Candidate differs from official write at position {n}")

    queries = [bytes((128, 9, 2, 0, i)) for i in range(8)]
    queries.extend(bytes((128, cmd, 0)) for cmd in (35, 3, 15))
    # Independent native readback order is selection, bands 0..7, global, pre.
    reply_indices = (*range(1, 9), 10, 9, 0)
    for qry, idx, sent, rx in zip(queries, reply_indices, sends[13:], inputs, strict=True):
        require(report_bytes(sent["bytes"]) == qry.ljust(63, b"\0"), "Unexpected B2 query/order")
        require(rx["method"] == "inputreport" and rx["direction"] == "device-to-host"
                and rx["reportId"] == REPORT_ID and rx["seq"] > sent["seq"],
                "Unexpected B2 input report")
        # The official band request/reply uses size 2; the native query uses size 0x18.
        native = post.replies[idx]
        official = report_bytes(rx["bytes"])
        require(len(official) == 63, "Unexpected B2 input size")
        if 1 <= idx <= 8:
            require(native[2] == 24 and official[2] == 2, "Unexpected band reply envelope")
            fields_match = official[:2] == native[:2] and official[3:] == native[3:]
        else:
            fields_match = official == native
        require(fields_match, "Official readback differs from independent capture")
    return dict(markerSequence=[start, end], matchingReports=13, matchingPayloadBytes=13 * 63,
                matchingReadbacks=11, nativePostSha256=post.sha256)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    for name, help_text in (("preview", "Print all generated payloads and their meanings"),
                            ("simulate", "Decode the plan on an in-memory device"),
                            ("verify-b2", "Compare the plan to the official B2 observation")):
        p = commands.add_parser(name, help=help_text)
        p.add_argument("--reference", required=True, type=Path, help="Local verified 11-query capture")
        p.add_argument("--save-local", action="store_true", help="Archive JSON under .lab-data/exp-001")
        if name == "simulate":
            fault = p.add_mutually_exclusive_group()
            fault.add_argument("--fail-before", type=int, metavar="N", choices=range(1, 14))
            fault.add_argument("--uncertain-after", type=int, metavar="N", choices=range(1, 14))
        if name == "verify-b2":
            p.add_argument("--trace", type=Path, required=True, help="Official B2 snapshot after success")
            p.add_argument("--post", type=Path, required=True, help="Independent native B2 post-write capture")
    args = parser.parse_args(argv)
    try:
        checkpoint = load_checkpoint(args.reference)
        reports = build_candidate(checkpoint)
        result = dict(schema="mg-dsp.stage-c-offline.v1", action=args.action, deviceWrites=0,
                      referenceSha256=checkpoint.sha256, referenceStage=checkpoint.stage)
        if args.action == "preview":
            result.update(goal="1321 Hz PK, displayed gain -2.6 to -3.6 dB",
                          scope="Select Custom 7, submit 8 bands, apply, set both gains, request EQ Flash",
                          limitations="Persistence, active playback bank and previous Custom contents are unknown",
                          reports=[dict(order=i, reportId=r.report_id, name=r.name, bandIndex=r.band,
                                        meaning=r.meaning, payloadHex=r.payload.hex(" "))
                                   for i, r in enumerate(reports, start=1)])
        elif args.action == "simulate":
            result["simulation"] = run_mock(checkpoint, reports, fail_before=args.fail_before,
                                            uncertain_after=args.uncertain_after)
        else:
            raw = args.trace.read_bytes()
            post = load_checkpoint(args.post)
            require(checkpoint.target == post.target, "Checkpoints refer to different targets")
            require(post.stage == "post" and post.report["format"] == "exp001-b2-11reads",
                    "Expected the independent B2 immediate post-write checkpoint")
            result["verification"] = verify_official(reports, json.loads(raw), post)
            model = run_mock(checkpoint, reports)
            require(model["appliedState"] == post.state, "Modeled result differs from native B2 readback")
            result["verification"]["modeledStateMatchesB2Post"] = True
            result["verification"]["traceSha256"] = hashlib.sha256(raw).hexdigest()
        rendered = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)
        if args.save_local:
            root = RUNS.parent / "stage-c"
            root.mkdir(parents=True, exist_ok=True)
            path = Path(mkdtemp(prefix=args.action + "-", dir=root)) / "result.json"
            path.write_text(rendered + "\n", encoding="utf-8")
            print(path)
        else:
            print(rendered)
        return 0
    except (OSError, ValueError, KeyError, TypeError, IndexError, ArithmeticError) as exc:
        print(f"Stopped: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
