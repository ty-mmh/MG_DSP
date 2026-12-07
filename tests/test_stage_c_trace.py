"""Fabricated reports for the stage C marker and evidence comparison."""

from copy import deepcopy
from types import SimpleNamespace
import unittest

from hardware_lab.stage_c import verify_official


def fixture():
    events = []

    def log(**fields):
        events.append(dict(seq=len(events) + 1, **fields))

    def send(call, payload):
        log(phase="call", method="sendReport", direction="host-to-device", reportId=75,
            bytes=list(payload), call=call)
        log(phase="fulfilled", method="sendReport", call=call)

    log(phase="operator-mark", note="B2 書き込み直前")
    reports = [SimpleNamespace(report_id=75, payload=bytes([i]) * 63) for i in range(13)]
    for i, report in enumerate(reports):
        send(i + 1, report.payload)
    native = [None] * 11
    queries = [(bytes((128, 9, 2, 0, i)), i + 1) for i in range(8)]
    queries += [(bytes((128, cmd, 0)), idx) for cmd, idx in [(35, 10), (3, 9), (15, 0)]]
    for i, (query, idx) in enumerate(queries):
        send(14 + i, query.ljust(63, b"\0"))
        response = bytearray(query.ljust(63, b"\0"))
        response[-1] = i + 1
        log(phase="event", method="inputreport", direction="device-to-host", reportId=75,
            bytes=list(response))
        if 1 <= idx <= 8:
            response[2] = 24
        native[idx] = bytes(response)
    log(phase="operator-mark", note="B2 書き込み直後,成功")
    trace = dict(schema="mg-dsp.official-webhid-trace.v1", source="https://hub.moondroplab.tech/",
                 scope="top-frame-webhid-api", events=events,
                 status=dict(bound=True, warnings=[], pending=0, dropped=0, events=len(events)))
    return reports, trace, SimpleNamespace(replies=native, sha256="synthetic")


class OfficialComparisonTests(unittest.TestCase):
    def test_writes_and_independent_readbacks_match(self):
        result = verify_official(*fixture())
        self.assertEqual((result["matchingPayloadBytes"], result["matchingReadbacks"]), (819, 11))

    def test_reject_incomplete_corrupted_or_unrelated_trace(self):
        reports, original, post = fixture()
        for index, change in [(0, {"note": "other"}), (1, {"reportId": 1}),
                              (1, {"bytes": [1] * 63}), (2, {"phase": "rejected"}),
                              (29, {"bytes": [0] * 63}), (57, {"seq": 0})]:
            with self.subTest(index=index, change=list(change)):
                trace = deepcopy(original)
                trace["events"][index].update(change)
                with self.assertRaises(ValueError):
                    verify_official(reports, trace, post)
        original["status"]["dropped"] = 1
        with self.assertRaises(ValueError):
            verify_official(reports, original, post)
