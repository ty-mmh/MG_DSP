"""EXP-001 readback. Only ten named native read queries can reach the HID transport."""

import argparse
import hashlib
import json
import struct
import sys
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4


VID, PID, REPORT_ID = 0x35D8, 0x011C, 0x4B
STAGES = ("baseline", "pre-change", "post-change", "post-reverse", "post-reconnect")
RUNS = Path(__file__).resolve().parents[1] / ".lab-data" / "exp-001" / "baselines"
QUERIES = (("slot", None), *(("band", i) for i in range(8)), ("preamp", None))
FORMAT = "exp-001-hid-readback"


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def request(name, index):
    if name == "slot" and index is None:
        return bytes((0x80, 0x0F, 0))
    if name == "preamp" and index is None:
        return bytes((0x80, 0x03))
    if name == "band" and type(index) is int and 0 <= index < 8:
        return bytes((0x80, 0x09, 0x18, 0, index, 0))
    raise ValueError("Unknown read query")


def validate_descriptor(raw):
    """Recognize the 63-byte vendor IN/OUT items in the known consumer collection."""
    globals_ = {}
    usages = []
    found = []
    depth = 0
    i = 0
    while i < len(raw):
        prefix = raw[i]
        size = (0, 1, 2, 4)[prefix & 3]
        require(prefix != 0xFE and i + 1 + size <= len(raw), "Unsupported HID item")
        value = int.from_bytes(raw[i + 1:i + 1 + size], "little")
        i += 1 + size
        tag, kind = prefix >> 4, (prefix >> 2) & 3
        if kind == 1:
            require(tag not in (10, 11), "Unsupported HID globals stack")
            globals_[tag] = value
        elif kind == 2 and tag == 0:
            usages.append(value if size == 4 else (globals_.get(0, 0) << 16) | value)
        elif kind == 0:
            if tag == 10:
                require(depth == 0 and value == 1 and usages == [0x000C0001],
                        "Expected one Consumer Control application collection")
                depth += 1
            elif tag == 12:
                require(depth == 1, "Unexpected HID collection end")
                depth -= 1
            elif tag in (8, 9, 11) and globals_.get(8) == REPORT_ID:
                require(depth == 1 and globals_.get(7) == 8 and globals_.get(9) == 63,
                        "Unexpected EQ report width")
                found.append((tag, tuple(usages)))
            usages = []
    require(depth == 0 and sorted(found) == [(8, (0xFF010001,)), (9, (0xFF010002,))],
            "Expected the known 0x4B EQ input and output usages")


def validate_target(device):
    expected = dict(vendor_id=VID, product_id=PID, usage_page=12, usage=1, bus_type=1,
                    interface_number=3, product_string="MOONDROP Marigold")
    require(all(device.get(k) == v for k, v in expected.items()), "Unexpected Marigold HID interface")


def check_reply(query, payload):
    name, index = query
    require(len(payload) == 63 and payload[:2] == request(*query)[:2],
            "Unexpected reply ID, length or opcode")
    if name == "band":
        require(payload[2] == 0x18 and payload[4] == index, "Unexpected band reply")


def unpack_state(replies):
    bands = []
    for index, payload in enumerate(replies[1:9]):
        values = struct.unpack_from("<5iHhhB", payload, 7)
        bands.append(dict(index=index, words=list(values[:5]), frequencyHz=values[5],
                          q=values[6] / 256, gainDb=values[7] / 256, typeCode=values[8]))
    return dict(slot=replies[0][3], gain03Db=struct.unpack_from("<h", replies[-1], 3)[0] / 256,
                bands=bands)


def report_bytes(value):
    require(isinstance(value, list) and all(type(x) is int and 0 <= x <= 255 for x in value),
            "Invalid HID bytes")
    return bytes(value)


def evidence(report):
    native = report["format"] == FORMAT
    date = datetime.fromisoformat(report["capturedAt"].replace("Z", "+00:00"))
    require(date.tzinfo is not None, "Capture time has no offset")
    if native:
        require(report["version"] == 1 and report["status"] == "complete"
                and report["stage"] in STAGES, "Incomplete native readback")
        validate_target(report["device"])
        validate_descriptor(report_bytes(report["descriptor"]))
    else:
        require(report["format"] == "marigold-diagnostic" and report["schemaVersion"] == 1
                and report["source"] == "hardware" and report["eqStatus"] == "read"
                and report["eq"]["complete"] is True and not report["errors"], "Incomplete Work capture")
        devices = report["deviceInterfaces"]
        idx = report["targetInterfaceIndex"]
        require(type(idx) is int and 0 <= idx < len(devices), "Invalid Work target index")
        d = devices[idx]
        require(all(v["vendorId"] == VID and v["productId"] == PID for v in devices)
                and d["productName"] == "MOONDROP Marigold" and d["matchesMarigold"] is True
                and d["hasEqReports"] is True and sum(v["hasEqReports"] is True for v in devices) == 1,
                "Unexpected Work target")
        require(any(c["usagePage"] == 12 and c["usage"] == 1
                    and all(any(r["reportId"] == REPORT_ID for r in c[k])
                            for k in ("inputReports", "outputReports")) for c in d["collections"]),
                "Work capture has no matching report pair")
    trace = report["trace"]
    require(len(trace) == 20, "Require exactly ten ordered read requests and ten replies")
    if not native and "transport" in report:
        log = report["transport"]
        require(log["scope"] == "webhid-selected-interface" and log["complete"] is True
                and log["incompleteReason"] is None and log["droppedReports"] == log["droppedBytes"] == 0
                and log["capturedReports"] == 20 and log["payloadBytes"] == sum(len(e["bytes"]) for e in trace)
                and len(log["transactions"]) == 10, "Incomplete Work transport")
    replies = []
    for i, query in enumerate(QUERIES):
        tx, rx = trace[2*i:2*i+2]
        for n, entry in enumerate((tx, rx)):
            require(entry["sequence"] == 2*i+n+1 and entry["direction"] == ("tx", "rx")[n]
                    and entry["reportId"] == REPORT_ID and (entry["command"], entry["bandIndex"]) == query,
                    "Unexpected trace sequence, target or query")
        expected = request(*query)
        require(report_bytes(tx["bytes"]) == (expected.ljust(63, b"\0") if native else expected),
                "Unrecognized outbound payload")
        if not native:
            require(tx["matched"] is None and rx["matched"] is True, "Unmatched Work transaction")
            if "transport" in report:
                t = log["transactions"][i]
                require((t["command"], t["bandIndex"]) == query and t["txSequence"] == tx["sequence"]
                        and t["rxSequence"] == rx["sequence"] and t["sendStatus"] == "fulfilled"
                        and t["outcome"] == "matched", "Incomplete Work read transaction")
        payload = report_bytes(rx["bytes"])
        check_reply(query, payload)
        replies.append(payload)
    state = unpack_state(replies)
    if native:
        require(report["state"] == state, "Native summary differs from raw replies")
    else:
        eq = report["eq"]
        require(eq["slot"] == state["slot"] and eq["preampDb"] == state["gain03Db"]
                and len(eq["bands"]) == 8 and all(all(a[k] == v for k, v in b.items() if k != "words")
                    for a, b in zip(eq["bands"], state["bands"])), "Work summary differs from raw replies")
    return state, replies


def load_capture(path):
    path = Path(path)
    raw = path.read_bytes()
    report = json.loads(raw)
    digest_file = path.with_suffix(".sha256")
    if report.get("format") == FORMAT or digest_file.is_file():
        parts = digest_file.read_text(encoding="ascii").strip().split(maxsplit=1)
        require(parts == [hashlib.sha256(raw).hexdigest(), path.name], "Capture checksum or filename differs")
    return raw, report


def load_state(path):
    return evidence(load_capture(path)[1])[0]


def identity(left, right):
    # Windows paths and USB serial strings can be reused, even if all reported fields match.
    if left["format"] != FORMAT or right["format"] != FORMAT:
        return "work-no-instance-identifier"
    a, b = left["device"], right["device"]
    if a.get("serial_number") != b.get("serial_number"):
        return "different-serial"
    keys = ("path", "interface_number", "usage_page", "usage", "release_number", "product_string")
    if any(a.get(k) != b.get(k) for k in keys) or left["descriptor"] != right["descriptor"]:
        return "changed-interface-binding"
    return "matching-os-interface"


def differences(left, right):
    a, ar = evidence(left)
    b, br = evidence(right)
    pairs = list(zip(a["bands"], b["bands"]))
    metadata = ("frequencyHz", "q", "gainDb", "typeCode")
    metadata_bands = [i for i, (x, y) in enumerate(pairs) if any(x[k] != y[k] for k in metadata)]
    word_bands = [i for i, (x, y) in enumerate(pairs) if x["words"] != y["words"]]
    word_count = sum(p != q for x, y in pairs for p, q in zip(x["words"], y["words"]))
    binding = identity(left, right)
    return dict(identity=binding, physicalContinuity="operator-observation-required",
                slotChanged=a["slot"] != b["slot"], gain03Changed=a["gain03Db"] != b["gain03Db"],
                metadataBands=metadata_bands, coefficientBands=word_bands, coefficientWordsChanged=word_count,
                rawRepliesChanged=[list(query) for query, p, q in zip(QUERIES, ar, br) if p != q],
                equalReadableValues=a == b, sameReplyPayloads=ar == br,
                sameReadableState=a == b if binding == "matching-os-interface" else None)


def save(path, raw):
    with path.open("xb") as f:
        f.write(raw)
    digest = hashlib.sha256(raw).hexdigest()
    path.with_suffix(".sha256").write_text(f"{digest}  {path.name}\n", encoding="ascii")


def encode(value):
    return (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode()


def acquire(hid, reference, stage, root=RUNS):
    require(stage in STAGES, "Unknown read stage")
    ref, original = load_capture(reference)
    evidence(original)
    run = root / (datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-") + uuid4().hex[:12])
    run.mkdir(parents=True, exist_ok=False)
    save(run / "reference.json", ref)
    report = dict(format=FORMAT, version=1, stage=stage, status="incomplete", capturedAt=now(),
                  descriptorSource="Windows HIDAPI reconstructed report descriptor", trace=[])
    handle = None
    try:
        devices = hid.enumerate(VID, PID)
        require(len(devices) == 1, "Expected exactly one Marigold HID interface")
        device = devices[0]
        validate_target(device)
        report["device"] = dict(device, path=device["path"].decode("utf8"))
        handle = hid.device()
        handle.open_path(device["path"])
        require(handle.get_product_string() == device["product_string"] and
                handle.get_serial_number_string() == device["serial_number"], "Opened HID target changed")
        descriptor = bytes(handle.get_report_descriptor())
        report["descriptor"] = list(descriptor)
        validate_descriptor(descriptor)
        binding = identity(original, report)
        require(binding in ("work-no-instance-identifier", "matching-os-interface"),
                f"Reference target differs ({binding}); verify physical continuity separately")
        replies = []
        with (run / "trace.jsonl").open("x", encoding="utf8") as journal:
            def record(query, direction, rid, payload):
                row = dict(sequence=len(report["trace"]) + 1, timestamp=now(), direction=direction,
                           command=query[0], bandIndex=query[1], reportId=rid, bytes=list(payload))
                report["trace"].append(row)
                journal.write(json.dumps(row) + "\n")
                journal.flush()

            def quiet():
                pending = handle.read(64, 5)
                if pending:
                    record(("unsolicited", None), "rx", pending[0], pending[1:])
                    raise ValueError("Unsolicited HID input; stopped")

            for query in QUERIES:
                quiet()
                # Windows output reports include the ID and zero padding to the declared width.
                payload = request(*query).ljust(63, b"\0")
                record(query, "tx", REPORT_ID, payload)
                require(handle.write(bytes((REPORT_ID,)) + payload) == 64, "Short HID submission")
                packet = bytes(handle.read(64, 1000))
                require(packet, "Read timed out; no retry")
                record(query, "rx", packet[0], packet[1:])
                require(packet[0] == REPORT_ID, "Unexpected input report ID")
                check_reply(query, packet[1:])
                replies.append(packet[1:])
            quiet()
        handle.close()
        handle = None
        report.update(status="complete", state=unpack_state(replies))
        diff = differences(original, report)
    except BaseException as exc:
        report.update(status="incomplete", error=str(exc))
        raise
    finally:
        try:
            if handle is not None:
                handle.close()
        finally:
            report["endedAt"] = now()
            save(run / "capture.json", encode(report))
    save(run / "comparison.json", encode(diff))
    return run, diff


def main(argv=None):
    parser = argparse.ArgumentParser(description="EXP-001 read-only baseline acquisition and comparison")
    sub = parser.add_subparsers(dest="action", required=True)
    p = sub.add_parser("capture", help="Issue the ten known read requests once (Windows)")
    p.add_argument("--reference", type=Path, required=True, help="Original Work or prior native capture")
    p.add_argument("--stage", choices=STAGES, default="baseline")
    p = sub.add_parser("compare", help="Compare two local captures, without device access")
    p.add_argument("left", type=Path)
    p.add_argument("right", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.action == "capture":
            require(sys.platform == "win32", "Live acquisition uses the Windows USB HID backend")
            import hid
            run, diff = acquire(hid, args.reference, args.stage)
            print("Local evidence:", run)
        else:
            diff = differences(load_capture(args.left)[1], load_capture(args.right)[1])
        print(json.dumps(diff, indent=2))
    except (KeyError, IndexError, AttributeError, TypeError, ValueError, OSError, ImportError) as exc:
        parser.exit(1, f"Stopped: {exc}\n")


if __name__ == "__main__":
    main()
