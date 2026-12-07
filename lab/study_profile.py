"""File-only support for issued EXP-002 player sessions. No device or transport."""

import hashlib
import json
from pathlib import Path
import struct

from . import engine


def _capture(path, digest):
    path = Path(path)
    raw = path.read_bytes()
    engine.require(hashlib.sha256(raw).hexdigest() == digest and
                   path.with_suffix(".sha256").read_text(encoding="ascii").split() == [digest, path.name],
                   "指定した読戻し原本のSHA-256を照合できません。")
    data = json.loads(raw)
    trace = data["trace"]
    engine.require(data["format"] == "mg-dsp.exp001.checkpoint.v1" and data["status"] == "complete"
                   and len(trace) == 22, "完了した11組の読戻しが必要です。")
    keys = [("slot", None), *(("band", i) for i in range(8)), ("preamp", None), ("preGain23", None)]
    replies = []
    for i, (cmd, idx) in enumerate(keys):
        tx, rx = trace[2*i:2*i+2]
        for j, row in enumerate((tx, rx)):
            engine.require(row["sequence"] == 2*i+j+1 and row["direction"] == ("tx", "rx")[j]
                           and row["reportId"] == 0x4b and row["command"] == cmd and row["bandIndex"] == idx
                           and len(row["bytes"]) == 63, "読戻し原本の並びが一致しません。")
        replies.append(bytes(rx["bytes"]))
    return raw, data, replies


def load_profile(path, trial, digest):
    """Reconstruct the model from pinned originals and signed readbacks only."""
    raw, measured, replies = _capture(path, digest)
    _, factory, initial = _capture(trial["factory"], trial["factory_sha256"])
    _, neutral, unity = _capture(trial["neutral"], trial["neutral_sha256"])
    _, obs, _ = _capture(trial["observation"], trial["observation_sha256"])
    engine.require(factory["stage"] == "c-select-after" and neutral["stage"] == "d-first-band-after"
                   and obs["stage"] == "e-after-smartphone" and obs["referenceSha256"] == trial["neutral_sha256"]
                   and factory["target"] == neutral["target"] == obs["target"] == measured["target"],
                   "EXP-002 の対象機器または基準原本が異なります。")
    condition = trial["condition"]
    expected = list(unity)
    if condition == "F7":
        expected = initial
    elif condition != "N":
        engine.require(condition in {f"S{i}" for i in range(1, 9)}, "未対応の条件名です。")
        index = int(condition[1:])
        expected[index] = initial[index]
    engine.require(replies == expected and replies[0][3] == 7
                   and all(p[3:5] == b"\0\0" for p in replies[-2:]),
                   "読戻した693バイトが登録条件と異なります。")
    words, bands = [], []
    for i, payload in enumerate(replies[1:9]):
        values = struct.unpack_from("<5iHhhB", payload, 7)
        hz, q, gain, kind = values[5:]
        row = dict(index=i, words=list(values[:5]), frequencyHz=hz, q=q/256, gainDb=gain/256, typeCode=kind)
        engine.require(row == measured["state"]["bands"][i] and kind == 2 and payload[35] == 7,
                       "PEQと読戻し原本が一致しません。")
        words.append(values[:5])
        bands.append(row)
    forward, inverse, roots = engine._sections(words)
    report = dict(capturedAt=measured["endedAt"], eq=dict(slot=7, preampDb=0, bands=bands))
    return engine.Profile(raw, digest, report, tuple(words), forward, inverse,
                          engine.inspect_filters(forward, inverse, roots))


def verify_prepared(journal, state, track):
    host_sha = track.metadata["host_original_sha256"]
    ready = [e["conditions"] for e in journal.events if e["action"] == "EXP-002 試聴準備"]
    engine.require(len(ready) == 1 and ready[0].get("host_original_sha256") == host_sha
                   and ready[0].get("readback_sha256") == state["profile_sha256"]
                   and ready[0].get("track_sha256") == state["track_sha256"] and ready[0].get("exp002") == state["exp002"],
                   "準備時の読戻し・試聴条件・Host Originalの全曲PCMを再現できません。")
    return host_sha
