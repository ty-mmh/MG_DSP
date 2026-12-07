"""EXP-001 C: one human-triggered selection of Custom 7, with eleven before/after reads."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import time

from . import baseline as base, checkpoint as cp


RUNS = base.RUNS.parent / "stage-c-selection"
TICKET_NAME = "select-0-to-7-once"
CONFIRMATION = "SELECT 7"
PLAN_FORMAT = "mg-dsp.exp001.select-0-to-7.v1"
# The B2 selection request, constructed from known fields (Report ID and 63-byte data).
_SELECT_7 = bytes((0x4B, 1, 0x0F, 1, 7)).ljust(64, b"\0")


def _plan(reference, checkpoint):
    base.require(checkpoint.stage == "c-preflight" and checkpoint.report["format"] == cp.FORMAT,
                 "Use the verified stage C preflight capture")
    base.require(checkpoint.state["slot"] == 0 and checkpoint.state["gain03Db"] == 0
                 and checkpoint.state["gain23Db"] == 0 and all(r[35] == 0 for r in checkpoint.replies[1:9]),
                 "Expected the stage C initial selection, gains and band byte 35")
    return dict(format=PLAN_FORMAT, reference=str(reference), referenceSha256=checkpoint.sha256,
                operation="select-0-to-7", reportId=base.REPORT_ID, payloadHex=_SELECT_7[1:].hex(),
                settingRequests=1, bandWrites=0, gainWrites=0, flashRequests=0)


def _load(ticket):
    path = ticket / "plan.json"
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    base.require(path.with_suffix(".sha256").read_text(encoding="ascii").split() == [digest, path.name],
                 "Operation ticket checksum differs")
    plan = json.loads(raw)
    reference = Path(plan["reference"]).resolve()
    checkpoint = cp.load_checkpoint(reference)
    base.require(plan == _plan(reference, checkpoint), "Operation ticket or reference differs")
    return checkpoint


def prepare(reference, *, root=RUNS):
    """Bind the single workspace ticket to the verified local baseline. No HID access."""
    reference = Path(reference).resolve()
    checkpoint = cp.load_checkpoint(reference)
    plan = _plan(reference, checkpoint)
    ticket = Path(root).resolve() / TICKET_NAME
    try:
        ticket.mkdir(parents=True)
    except FileExistsError:
        base.require(_load(ticket).sha256 == checkpoint.sha256, "Ticket already bound to another baseline")
    else:
        base.save(ticket / "plan.json", base.encode(plan))
    base.require(not (ticket / "claimed").exists(), "This experiment ticket has already been used")
    return ticket


def _snapshot(handle, directory, stage, reference, target):
    """Use the same open handle and the checkpoint verifier for every request/reply."""
    directory.mkdir()
    report = dict(format=cp.FORMAT, stage=stage, referenceSha256=reference.sha256,
                  target=target, startedAt=base.now(), status="incomplete", trace=[])
    path = directory / "capture.json"
    try:
        cp.read_queries(handle, directory, report)
        report["state"] = cp._state(cp._check_trace(report["trace"]))
        report["status"] = "complete"
    except BaseException as exc:
        report["error"] = str(exc)
        raise
    finally:
        report["endedAt"] = base.now()
        base.save(path, base.encode(report))
    return cp.load_checkpoint(path)


def _exclusive(path, data):
    with path.open("xb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def execute(hid, ticket, *, confirm=input, sleeper=time.sleep):
    """The only configuration write in this operation is the fixed selection report."""
    ticket = Path(ticket).resolve()
    reference = _load(ticket)
    prompt = (
        "EXP-001 Marigold 選択番号 0 → 7 （1回）\n"
        "再生を止め、イヤホンを外し、公式ツールを閉じてください。\n"
        "対象は段階C基準原本と同じUSB接続のMarigoldです。直前に11項目を照合します。\n"
        "設定要求は選択1件。8段・両ゲインへの書き込み、全段適用、Flash要求は0件です。\n"
        "選択だけで読値や音量が変わり、再接続後も残る可能性があります。直後に11項目を読み取ります。\n"
        "実行するときだけ SELECT 7 と入力して Enter を押してください。空のEnterで中止します。\n> "
    )
    return _select_seven(hid, ticket, reference, prompt, CONFIRMATION, "c-select", confirm, sleeper)


def _select_seven(hid, ticket, reference, prompt, confirmation, stage, confirm, sleeper,
                  expected_conditions=None):
    """One fixed selection on one bound handle; record complete replies even for an unknown bank."""
    base.require(not (ticket / "claimed").exists(), "Ticket already used; do not repeat")
    base.require(confirm(prompt) == confirmation, "Cancelled before device access")
    started = base.now()
    _exclusive(ticket / "claimed", base.encode(dict(operatorConfirmation=confirmation, timestamp=started)))
    result = dict(format="mg-dsp.exp001.select-once-result.v1", referenceSha256=reference.sha256,
                  startedAt=started, attemptedSettingWrites=0, selectionSubmission="not-attempted",
                  status="stopped")
    try:
        with cp.bound_handle(hid, reference, result) as (handle, target):
            before = _snapshot(handle, ticket / "before", stage + "-before", reference, target)
            result["beforeSha256"] = before.sha256
            result["preflightComparison"] = cp.compare_checkpoints(reference, before)
            base.require(result["preflightComparison"]["equalResponseCount"] == 11,
                         "Current readback differs from the baseline; selection not submitted")
            # Mark the intent durably before touching the device. A crash in this interval is ambiguous.
            _exclusive(ticket / "attempt.json", base.encode(dict(timestamp=base.now(), reportId=base.REPORT_ID,
                                                                  payloadHex=_SELECT_7[1:].hex())))
            result.update(attemptedSettingWrites=1, selectionSubmission="uncertain", sentAt=base.now())
            count = handle.write(_SELECT_7)
            result["hidWriteCount"] = count
            base.require(count == 64, "Short selection submission; outcome unknown, do not repeat")
            result.update(selectionSubmission="submitted", submittedAt=base.now())
            sleeper(0.150)
            after = _snapshot(handle, ticket / "after", stage + "-after", reference, target)
            result["afterSha256"] = after.sha256
            result["comparison"] = cp.compare_checkpoints(reference, after)
            result["bandByte35"] = dict(before=[r[35] for r in before.replies[1:9]],
                                        after=[r[35] for r in after.replies[1:9]])
            result["status"] = "readback-complete" if after.state["slot"] == 7 else "readback-selection-mismatch"
            if expected_conditions is not None:
                condition = next((name for name, replies in expected_conditions.items()
                                  if after.replies == replies), None)
                result["observedCondition"] = condition
                if condition is None:
                    result["status"] = "readback-unclassified"
    except BaseException as exc:
        result["error"] = str(exc)
        raise
    finally:
        result["endedAt"] = base.now()
        base.save(ticket / "result.json", base.encode(result))
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    pre = sub.add_parser("prepare", help="Create or inspect the fixed local ticket; offline")
    pre.add_argument("--reference", type=Path, required=True)
    run = sub.add_parser("run", help="Use the prepared ticket in an interactive Windows terminal")
    run.add_argument("--ticket", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.action == "prepare":
            print(prepare(args.reference))
            return 0
        base.require(sys.platform == "win32" and sys.stdin.isatty(), "Run from an interactive Windows terminal")
        ticket = args.ticket.resolve()
        base.require(ticket == (RUNS / TICKET_NAME).resolve(), "Use the prepared ticket in this workspace")
        import hid
        result = execute(hid, ticket)
        print("実機読戻し:", result["status"])
        print("照合結果:", ticket / "result.json")
        return 0 if result["status"] == "readback-complete" else 1
    except (ValueError, OSError, KeyError, TypeError, ImportError, EOFError, KeyboardInterrupt) as exc:
        print(f"停止: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
