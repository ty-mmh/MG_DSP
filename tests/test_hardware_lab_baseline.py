"""Exercise acquisition through a synthetic transport; CI never opens a HID handle."""

import hashlib
import json
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from hardware_lab import baseline as bl
from tests.synthetic_diagnostic import write_synthetic_diagnostic


# Minimal synthetic Consumer Control application with two 63-byte EQ items.
DESCRIPTOR = bytes.fromhex("05 0c 09 01 a1 01 06 01 ff 85 4b 75 08 95 3f 09 01 81 02 09 02 91 02 c0")


class MockHid:
    def __init__(self, trace):
        self.writes = []
        self.replies = [bytes([e["reportId"], *e["bytes"]]) for e in trace if e["direction"] == "rx"]
        self.target = dict(vendor_id=bl.VID, product_id=bl.PID, usage_page=12, usage=1, bus_type=1,
                           interface_number=3, product_string="MOONDROP Marigold", serial_number="mock",
                           path=b"mock-handle")
        self.targets = [self.target]
        self.descriptor = DESCRIPTOR
        self.closed = False

    def enumerate(self, vid, pid):
        assert (vid, pid) == (bl.VID, bl.PID)
        return self.targets

    def device(self):
        return self

    def open_path(self, path):
        assert path == self.target["path"]

    def get_report_descriptor(self):
        return self.descriptor

    def get_product_string(self):
        return self.target["product_string"]

    def get_serial_number_string(self):
        return self.target["serial_number"]

    def read(self, size, timeout):
        return self.replies.pop(0) if timeout == 1000 else []

    def write(self, packet):
        self.writes.append(packet)
        return len(packet)

    def close(self):
        self.closed = True


class BaselineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.ref = write_synthetic_diagnostic(self.root / "ref.json")
        self.original = json.loads(self.ref.read_bytes())
        d = self.original["deviceInterfaces"][0]
        d["productName"] = "MOONDROP Marigold"
        d["collections"][0].update(usagePage=12, usage=1)
        self.ref.write_bytes(bl.encode(self.original))
        self.hid = MockHid(self.original["trace"])

    def capture(self):
        return bl.acquire(self.hid, self.ref, "baseline", self.root / "runs")

    def test_all_commands_and_artifacts(self):
        run, diff = self.capture()
        allowed = [bytes([0x4b, *e["bytes"]]).ljust(64, b"\0") for e in self.original["trace"][::2]]
        self.assertEqual(self.hid.writes, allowed)
        self.assertTrue(self.hid.closed)
        self.assertTrue(diff["sameReplyPayloads"])
        self.assertEqual((run / "reference.json").read_bytes(), self.ref.read_bytes())
        self.assertEqual((run / "capture.sha256").read_text().split()[0],
                         hashlib.sha256((run / "capture.json").read_bytes()).hexdigest())
        self.assertEqual(len((run / "trace.jsonl").read_text().splitlines()), 20)
        self.assertEqual(bl.load_state(run / "capture.json"), bl.load_state(self.ref))

    def test_unreadable_timeout_preserves_failed_attempt_without_retry(self):
        self.hid.replies[2] = b""
        with self.assertRaisesRegex(ValueError, "timed out"):
            self.capture()
        self.assertEqual(len(self.hid.writes), 3)
        capture, = list(self.root.glob("runs/*/capture.json"))
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            bl.load_state(capture)
        self.assertEqual(json.loads(capture.read_bytes())["status"], "incomplete")

    def test_mismatched_reply_stops_after_one_request(self):
        self.hid.replies[0] = bytes([0x54]) + self.hid.replies[0][1:]
        with self.assertRaisesRegex(ValueError, "report ID"):
            self.capture()
        self.assertEqual(len(self.hid.writes), 1)

    def test_ambiguous_device_is_never_opened(self):
        self.hid.targets *= 2
        with self.assertRaisesRegex(ValueError, "exactly one"):
            self.capture()
        self.assertEqual(self.hid.writes, [])

    def test_descriptor_checked_before_sending(self):
        self.hid.descriptor = DESCRIPTOR.replace(bytes.fromhex("09 02 91"), bytes.fromhex("09 03 91"))
        with self.assertRaisesRegex(ValueError, "EQ input"):
            self.capture()
        self.assertEqual(self.hid.writes, [])

    def test_each_band_word_and_unknown_bytes_compared(self):
        other = deepcopy(self.original)
        other["trace"][9]["bytes"][26] ^= 1  # band 3, word 5
        other["trace"][7]["bytes"][36] ^= 1  # opaque band 2 response byte
        diff = bl.differences(self.original, other)
        self.assertEqual(diff["coefficientWordsChanged"], 1)
        self.assertEqual(diff["coefficientBands"], [3])
        self.assertEqual(diff["metadataBands"], [])
        self.assertEqual(diff["rawRepliesChanged"], [["band", 2], ["band", 3]])

    def test_reference_check_before_opening(self):
        self.original["trace"][0]["bytes"] += [1]
        self.ref.write_bytes(bl.encode(self.original))
        with self.assertRaisesRegex(ValueError, "outbound payload"):
            self.capture()
        self.assertEqual(self.hid.writes, [])

    def test_same_values_do_not_establish_physical_identity(self):
        run, diff = self.capture()
        self.assertEqual(diff["identity"], "work-no-instance-identifier")
        self.assertTrue(diff["equalReadableValues"])
        self.assertIsNone(diff["sameReadableState"])
        first = json.loads((run / "capture.json").read_bytes())
        self.assertEqual(bl.differences(first, first)["identity"], "matching-os-interface")
        for field, result in [("path", "changed-interface-binding"), ("serial_number", "different-serial")]:
            other = deepcopy(first)
            other["device"][field] += "2"
            diff = bl.differences(first, other)
            self.assertEqual(diff["identity"], result)
            self.assertTrue(diff["equalReadableValues"])
            self.assertIsNone(diff["sameReadableState"])

    def test_changed_native_reference_is_rejected_before_any_request(self):
        run, _ = self.capture()
        self.hid.writes.clear()
        self.hid.target["serial_number"] = "different mock"
        with self.assertRaisesRegex(ValueError, "different-serial"):
            bl.acquire(self.hid, run / "capture.json", "post-reconnect", self.root / "runs")
        self.assertEqual(self.hid.writes, [])

    def test_checksum_mismatch_is_rejected(self):
        run, _ = self.capture()
        path = run / "capture.json"
        path.write_bytes(path.read_bytes() + b" ")
        with self.assertRaisesRegex(ValueError, "checksum"):
            bl.load_state(path)

    def test_only_named_queries(self):
        for name, index in [("slot", 7), ("preamp", 0), ("band", -1), ("band", True), ("band", 8), ("save", None)]:
            with self.subTest(name=name, index=index), self.assertRaises(ValueError):
                bl.request(name, index)
