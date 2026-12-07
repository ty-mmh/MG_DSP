"""Fabricated integer registers and replies for the offline checkpoint verifier."""

from contextlib import redirect_stderr, redirect_stdout
from copy import deepcopy
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest

from hardware_lab import baseline as base
from hardware_lab import checkpoint as cp
from tests.test_hardware_lab_baseline import DESCRIPTOR, MockHid


def synthetic_report():
    instant = "2000-01-01T00:00:00.000+00:00"
    trace = []
    replies = []
    # Construct the expected test packets independently of the verifier.
    queries = [("slot", None, [128, 15, 0])]
    queries += [("band", i, [128, 9, 24, 0, i, 0]) for i in range(8)]
    queries += [("preamp", None, [128, 3]), ("preGain23", None, [128, 35])]
    for name, index, header in queries:
        tx = bytes(header).ljust(63, b"\0")
        rx = bytearray(tx)
        if name == "slot":
            rx[3] = 4
        elif name == "band":
            gain_q8 = -256 * (index % 4)
            struct.pack_into("<5iHhhB", rx, 7, 2**30, -index, 0, index, 0,
                             1700 + 115 * index, 192, gain_q8, 2)
        else:
            rx[2] = 2
            struct.pack_into("<h", rx, 3, -128 if name == "preGain23" else 256)
        for direction, data in (("tx", tx), ("rx", rx)):
            trace.append(dict(sequence=len(trace)+1, timestamp=instant, direction=direction,
                              command=name, bandIndex=index, reportId=75, bytes=list(data)))
        replies.append(bytes(rx))
    device = dict(vendor_id=base.VID, product_id=base.PID, usage_page=12, usage=1, bus_type=1,
                  interface_number=3, product_string="MOONDROP Marigold", release_number=1234,
                  serial_number="synthetic-unit", path="simulated-usb")
    state = base.unpack_state(replies[:10])
    state["gain23Db"] = -0.5
    return dict(format="exp001-b2-11reads", stage="pre", startedAt=instant, endedAt=instant,
                status="complete", fixture="synthetic", target=dict(format=base.FORMAT, device=device,
                descriptor=list(DESCRIPTOR)), trace=trace, state=state)


class CheckpointTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.report = synthetic_report()

    def save(self, report, name="capture"):
        path = self.root / (name + ".json")
        base.save(path, base.encode(report))
        return path

    def test_supported_private_shapes_and_complete_numeric_state(self):
        for fmt, stages in cp.STAGES.items():
            for stage in stages:
                with self.subTest(stage=stage):
                    path = self.save(dict(self.report, format=fmt, stage=stage), stage)
                    result = cp.load_checkpoint(path)
                    self.assertEqual(result.state["gain03Db"], 1)
                    self.assertEqual(result.state["gain23Db"], -0.5)
                    self.assertEqual(len(result.replies), 11)
                    self.assertTrue(all(len(x) == 63 for x in result.replies))

    def test_change_counts_per_field_and_opaque_bytes(self):
        before = cp.load_checkpoint(self.save(self.report, "before"))
        after = deepcopy(self.report)
        band2, band6 = after["trace"][7]["bytes"], after["trace"][15]["bytes"]
        band2[7] ^= 1
        band6[35] ^= 1
        after["state"]["bands"][2]["words"][0] ^= 1
        after["trace"][21]["bytes"][3:5] = [0, 0]
        after["state"]["gain23Db"] = 0.0
        diff = cp.compare_checkpoints(before, cp.load_checkpoint(self.save(after, "after")))
        self.assertEqual(diff["equalWords"], 39)
        self.assertEqual(diff["equalMetadataBands"], 8)
        self.assertEqual(diff["equalResponseCount"], 8)
        self.assertEqual(diff["equalPayloadBytes"], 689)
        self.assertEqual(diff["raw"][3]["changedPayloadOffsets"], [7])
        self.assertEqual(diff["raw"][7]["changedPayloadOffsets"], [35])
        self.assertEqual(diff["bands"][2]["changedWords"], ["b0"])
        self.assertEqual(diff["readableFields"]["gain23Db"], [-0.5, 0.0])

    def test_sidecar_required_and_named(self):
        path = self.save(self.report)
        with path.open("ab") as stream:
            stream.write(b" ")
        with self.assertRaisesRegex(ValueError, "digest"):
            cp.load_checkpoint(path)
        path = self.save(self.report, "new")
        path.with_suffix(".sha256").write_text(path.with_suffix(".sha256").read_text().replace("new.json", "other.json"))
        with self.assertRaisesRegex(ValueError, "filename"):
            cp.load_checkpoint(path)
        path.with_suffix(".sha256").unlink()
        with self.assertRaises(FileNotFoundError):
            cp.load_checkpoint(path)

    def test_rejects_malformed_capture_even_with_matching_digest(self):
        changes = [
            lambda r: r.update(status="incomplete"),
            lambda r: r.update(stage="after-default"),  # belongs to a different format
            lambda r: r.update(endedAt="2000-01-01"),
            lambda r: r["target"]["device"].update(vendor_id=0),
            lambda r: r["target"].update(descriptor=[1]),
            lambda r: r["trace"].pop(),
            lambda r: r["trace"][0]["bytes"].__setitem__(-1, 1),  # nonzero padding
            lambda r: r["trace"][2]["bytes"].__setitem__(0, 1),   # setting request
            lambda r: r["trace"][3]["bytes"].__setitem__(4, 1),   # mismatched band
            lambda r: r["trace"][20].update(direction="rx"),
            lambda r: r["trace"][20]["bytes"].__setitem__(1, 3),  # duplicate gain03
            lambda r: r["trace"][21]["bytes"].__setitem__(2, 0),
            lambda r: r["trace"][21].update(reportId=84),
            lambda r: r["trace"][21].update(sequence=21),
            lambda r: r["trace"][21]["bytes"].pop(),
            lambda r: r["state"]["bands"][1]["words"].__setitem__(2, False),
            lambda r: r["state"].update(gain23Db=0),
        ]
        for i, change in enumerate(changes):
            with self.subTest(i=i):
                report = deepcopy(self.report)
                change(report)
                with self.assertRaises(ValueError):
                    cp.load_checkpoint(self.save(report, str(i)))

    def test_comparison_rejects_equal_data_from_different_os_binding(self):
        a = cp.load_checkpoint(self.save(self.report, "original"))
        for key in ("path", "serial_number"):
            r = deepcopy(self.report)
            r["target"]["device"][key] += "-other"
            with self.assertRaisesRegex(ValueError, "Different"):
                cp.compare_checkpoints(a, cp.load_checkpoint(self.save(r, key)))

    def test_offline_cli(self):
        path = str(self.save(self.report))
        with redirect_stdout(io.StringIO()) as output:
            cp.main(["verify", path])
        self.assertEqual(json.loads(output.getvalue())["verifiedResponses"], 11)
        with redirect_stdout(io.StringIO()) as output:
            cp.main(["compare", path, path])
        self.assertEqual(json.loads(output.getvalue())["equalPayloadBytes"], 693)
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cp.main(["capture"])

    def mock_hid(self):
        hid = MockHid(self.report["trace"])
        device = dict(self.report["target"]["device"])
        device["path"] = device["path"].encode("utf8")
        hid.target = device
        hid.targets = [device]
        return hid

    def test_capture_all_requests_once_and_verify_new_schema(self):
        ref = self.save(self.report)
        hid = self.mock_hid()
        folder, diff = cp.capture(hid, ref, "c-preflight", self.root / "runs")
        expected = [bytes([75, *r["bytes"]]) for r in self.report["trace"][::2]]
        self.assertEqual(hid.writes, expected)
        self.assertTrue(hid.closed)
        self.assertEqual(diff["equalPayloadBytes"], 693)
        sample = cp.load_checkpoint(folder / "capture.json")
        self.assertEqual(sample.report["referenceSha256"], cp.load_checkpoint(ref).sha256)
        self.assertEqual(sample.stage, "c-preflight")
        self.assertEqual(len((folder / "trace.jsonl").read_text().splitlines()), 22)
        self.assertEqual(json.loads((folder / "comparison.json").read_bytes()), diff)

    def test_capture_rejects_wrong_target_ambiguity_and_bad_descriptor(self):
        ref = self.save(self.report)
        for i in range(3):
            hid = self.mock_hid()
            if i == 0:
                hid.target["serial_number"] += "-other"
            elif i == 1:
                hid.targets *= 2
            else:
                hid.descriptor = bytes([0])
            with self.subTest(i=i), self.assertRaises(ValueError):
                cp.capture(hid, ref, "pre", self.root / "runs")
            self.assertFalse(hid.writes)

    def test_capture_timeouts_stop_without_retry_and_preserve_partial_trace(self):
        ref = self.save(self.report)
        for n in (0, 3, 10):
            with self.subTest(n=n):
                hid = self.mock_hid()
                hid.replies[n] = b""
                dest = self.root / f"runs-{n}"
                with self.assertRaisesRegex(ValueError, "response"):
                    cp.capture(hid, ref, "post", dest)
                self.assertEqual(len(hid.writes), n+1)
                self.assertTrue(hid.closed)
                partial, = dest.glob("*/capture.json")
                self.assertEqual(json.loads(partial.read_bytes())["status"], "incomplete")
                self.assertTrue(partial.with_suffix(".sha256").is_file())
                with self.assertRaisesRegex(ValueError, "Incomplete"):
                    cp.load_checkpoint(partial)

    def test_wrong_gain_reply_and_unsolicited_input_stop_immediately(self):
        ref = self.save(self.report)
        hid = self.mock_hid()
        hid.replies[9] = hid.replies[10]  # gain 23 cannot answer gain 03
        with self.assertRaisesRegex(ValueError, "reply"):
            cp.capture(hid, ref, "checking", self.root / "runs")
        self.assertEqual(len(hid.writes), 10)
        hid = self.mock_hid()
        hid.read = lambda size, timeout: bytes([75]) + bytes(63)
        with self.assertRaisesRegex(ValueError, "Unsolicited"):
            cp.capture(hid, ref, "checking", self.root / "runs")
        self.assertFalse(hid.writes)
