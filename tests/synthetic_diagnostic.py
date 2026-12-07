"""Build an artificial eight-band report for parser tests, entirely in memory."""

import json
import math
import struct


def write_synthetic_diagnostic(path):
    trace = []
    bands = []

    def reply(command, index, request):
        payload = bytearray(63)
        payload[:len(request)] = bytes(request)
        for direction, data in (("tx", request), ("rx", payload)):
            trace.append(dict(sequence=len(trace) + 1, direction=direction, bytes=data,
                              command=command, bandIndex=index, reportId=0x4b,
                              matched=True if direction == "rx" else None))
        return payload

    slot = reply("slot", None, [0x80, 0x0f, 0])
    slot[3] = 4
    for index in range(8):
        hz, q = 1700 + 1300 * index, .75
        gain = -12 if index == 0 else 0
        # RBJ peaking EQ; these frequencies and gains are synthetic.
        a = 10 ** (gain / 40)
        w = 2 * math.pi * hz / 96000
        alpha = math.sin(w) / (2*q)
        a0 = 1 + alpha/a
        values = (1 + alpha*a, -2*math.cos(w), 1 - alpha*a, 2*math.cos(w), -(1 - alpha/a))
        words = tuple(round(x / a0 * (1 << 30)) for x in values)
        payload = reply("band", index, [0x80, 0x09, 0x18, 0, index, 0])
        struct.pack_into("<5iHhhB", payload, 7, *words, hz, round(q * 256), gain * 256, 2)
        bands.append(dict(index=index, frequencyHz=hz, q=q, gainDb=gain,
                          typeCode=2, type="PK", enabled=True))
    reply("preamp", None, [0x80, 0x03])
    for record in trace:
        record["bytes"] = list(record["bytes"])

    # The parser requires the hardware source discriminator. Label this mock
    # explicitly at the report and interface level; it never talks to HID.
    model = "peq8Band6dBPkOnly"
    device = dict(index=0, productName="Synthetic Marigold unit test", vendorId=0x35d8, productId=0x011c,
                  matchesMarigold=True, hasEqReports=True,
                  collections=[dict(inputReports=[dict(reportId=0x4b)], outputReports=[dict(reportId=0x4b)])])
    report = dict(fixtureNote="Artificial unit test; no physical capture", format="marigold-diagnostic",
                  schemaVersion=1, source="hardware", capturedAt="2000-01-01T00:00:00Z", eqStatus="read",
                  upstream=dict(commit="5305e7ee40ede585d7d08e6323009501de08a8cc", profile=model),
                  capabilities=dict(profile=model, protocol="native"), deviceInterfaces=[device],
                  targetInterfaceIndex=0, errors=[], trace=trace,
                  eq=dict(protocol="MoondropHID/native", complete=True, slot=4, bands=bands, preampDb=0))
    path.write_text(json.dumps(report), encoding="utf-8")
    return path
