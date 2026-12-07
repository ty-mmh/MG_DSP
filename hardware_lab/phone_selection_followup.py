"""Bind a fresh selection ticket to the stopped preflight and independent read-only capture."""

import hashlib
import json
from pathlib import Path

from . import baseline as base, checkpoint as cp, select_after_phone_return as original
from .first_band_once import _saved


def build(stopped, communication):
    stopped, communication = Path(stopped).resolve(), Path(communication).resolve()
    saved, plan_sha = _saved(stopped / "plan.json")
    returned, neutral, factory, plan = original._inputs(saved["returned"], saved["neutral"], saved["factory"])
    base.require(saved == plan, "Stopped ticket differs from the three measured references")

    result, result_sha = _saved(stopped / "result.json")
    base.require(result["format"] == "mg-dsp.exp001.select-once-result.v1"
                 and result["referenceSha256"] == returned.sha256 and result["status"] == "stopped"
                 and result["error"] == "Missing or unexpected HID response"
                 and type(result["attemptedSettingWrites"]) is int and result["attemptedSettingWrites"] == 0
                 and result["selectionSubmission"] == "not-attempted"
                 and not {"beforeSha256", "preflightComparison", "afterSha256"}.intersection(result)
                 and not (stopped / "attempt.json").exists() and not (stopped / "after").exists(),
                 "Previous attempt must have stopped before any selection submission")
    claim = (stopped / "claimed").read_bytes()
    base.require(json.loads(claim) == dict(operatorConfirmation=original.CONFIRMATION, timestamp=result["startedAt"]),
                 "Stopped selection has no matching operator confirmation")

    before = stopped / "before"
    partial, partial_sha = _saved(before / "capture.json")
    base.require(partial["format"] == cp.FORMAT and partial["stage"] == "exp002-phone-selection-before"
                 and partial["referenceSha256"] == returned.sha256 and partial["status"] == "incomplete"
                 and partial["error"] == result["error"] and "state" not in partial
                 and partial["target"] == result["target"]
                 and base.identity(partial["target"], returned.target) == "matching-os-interface",
                 "Partial preflight differs from the stopped experiment")
    rows = partial["trace"]
    journal = (before / "trace.jsonl").read_bytes()
    base.require(isinstance(rows, list) and len(rows) == 16
                 and json.dumps([json.loads(line) for line in journal.splitlines()], sort_keys=True)
                 == json.dumps(rows, sort_keys=True), "Require sixteen matching partial trace and journal rows")
    # The reference records the same queries. Only the last RX must be empty (band index 6).
    expected = [dict(row, timestamp=actual["timestamp"])
                for row, actual in zip(returned.report["trace"][:16], rows, strict=True)]
    expected[-1].update(reportId=None, bytes=[])
    base.require(json.dumps(rows, sort_keys=True) == json.dumps(expected, sort_keys=True),
                 "Require seven matching replies followed by a missing band 7 response")

    comm = cp.load_checkpoint(communication)
    base.require(comm.report["format"] == cp.FORMAT and comm.stage == "exp002-phone-selection-communication"
                 and comm.report["referenceSha256"] == returned.sha256
                 and base.identity(comm.target, returned.target) == "matching-os-interface"
                 and comm.replies == returned.replies, "Independent communication read must reproduce all 693 bytes")
    times = [returned.report["endedAt"], result["startedAt"], partial["startedAt"],
             *(row["timestamp"] for row in rows), partial["endedAt"], result["endedAt"],
             comm.report["startedAt"], *(row["timestamp"] for row in comm.report["trace"]), comm.report["endedAt"]]
    timestamps = [cp._timestamp(value) for value in times]
    base.require(timestamps == sorted(timestamps), "Stopped attempt and communication check are out of sequence")

    plan.update(format="mg-dsp.exp002.select-after-phone-return-followup.v1", referenceSha256=comm.sha256,
                stopped=str(stopped), communication=str(communication), stoppedPlanSha256=plan_sha,
                stoppedResultSha256=result_sha, stoppedClaimSha256=hashlib.sha256(claim).hexdigest(),
                stoppedPartialSha256=partial_sha, stoppedTraceSha256=hashlib.sha256(journal).hexdigest(),
                communicationSha256=comm.sha256)
    return comm, neutral, factory, plan
