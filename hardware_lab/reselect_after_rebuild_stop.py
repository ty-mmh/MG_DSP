"""One manual selection of Custom 7 after the N rebuild stopped at a measured selection 0."""

import argparse
import hashlib
import json
from pathlib import Path
import sys
import time

from . import baseline as base, checkpoint as cp, decomposition_once, rebuild_neutral, reselect_after_e, select_once
from .first_band_once import _saved


TICKET = rebuild_neutral.TICKET.parent / "reselect-after-rebuild-stop"
CONFIRMATION = "SELECT 7 AFTER STOP"


def _build(selection, stopped):
    selection, stopped = Path(selection).resolve(), Path(stopped).resolve()
    rebuild_plan, factory, neutral, f7, _ = rebuild_neutral._build(selection)
    stored, rebuild_sha = _saved(stopped / "plan.json")
    base.require(stored == rebuild_plan, "Stopped rebuild is bound to a different selection")
    selection_plan, _ = _saved(selection / "plan.json")
    observation = cp.load_checkpoint(selection_plan["observation"])
    base.require(observation.sha256 == rebuild_plan["observationSha256"], "Stage E evidence changed")

    result, result_sha = _saved(stopped / "result.json")
    base.require(result["format"] == "mg-dsp.exp002.rebuild-neutral-result.v1"
                 and result["status"] == "stopped" and result["error"] == "Current state differs from verified F7; stopped"
                 and result["planSha256"] == rebuild_sha and result["observationSha256"] == observation.sha256
                 and result["factorySha256"] == factory.sha256 and result["neutralSha256"] == neutral.sha256
                 and result["referenceSha256"] == f7.sha256, "Require the verified F7 preflight mismatch")
    base.require(result["attemptedSettingWrites"] == result["completedSubmissions"] == 0
                 and result["uncertainSetting"] is None and "settingsJournalSha256" not in result
                 and "afterSha256" not in result and not (stopped / "settings.jsonl").exists()
                 and not (stopped / "after").exists(), "Prior rebuild may have submitted settings")
    claim = (stopped / "claimed").read_bytes()
    base.require(json.loads(claim) == dict(confirmation=rebuild_neutral.CONFIRMATION, timestamp=result["startedAt"]),
                 "Stopped rebuild has no matching operator confirmation")
    current = cp.load_checkpoint(stopped / "before" / "capture.json")
    base.require(current.sha256 == result["beforeSha256"] and current.stage == "exp002-rebuild-before"
                 and current.report["format"] == cp.FORMAT and current.report["referenceSha256"] == f7.sha256
                 and result["target"] == current.target and current.replies == observation.replies
                 and result["preflightComparison"] == cp.compare_checkpoints(f7, current),
                 "Stopped preflight differs from stage E or from the recorded F7 comparison")
    trace = (stopped / "before" / "trace.jsonl").read_bytes()
    base.require([json.loads(row) for row in trace.splitlines()] == current.report["trace"],
                 "Stopped preflight trace differs from its signed capture")
    times = [cp._timestamp(t) for t in (f7.report["endedAt"], result["startedAt"], current.report["startedAt"],
             *(row["timestamp"] for row in current.report["trace"]), current.report["endedAt"], result["endedAt"])]
    base.require(times == sorted(times), "Stopped rebuild is out of sequence")

    plan = dict(format="mg-dsp.exp002.reselect-after-rebuild-stop.v1", selection=str(selection), stopped=str(stopped),
                rebuildPlanSha256=rebuild_sha, stoppedResultSha256=result_sha,
                stoppedClaimSha256=hashlib.sha256(claim).hexdigest(), stoppedTraceSha256=hashlib.sha256(trace).hexdigest(),
                referenceSha256=current.sha256, factorySha256=factory.sha256, neutralSha256=neutral.sha256,
                observationSha256=observation.sha256, reportId=base.REPORT_ID, payloadHex=select_once._SELECT_7[1:].hex(),
                selectionWrites=1, bandWrites=0, gainWrites=0, applyWrites=0, flashWrites=0)
    return current, {"N": neutral.replies, "F7": factory.replies}, plan


def _unused(ticket):
    base.require(not any((ticket / name).exists() for name in ("claimed", "before", "attempt.json", "after", "result.json")),
                 "Reselection ticket already used; do not repeat")


def prepare(*, selection=reselect_after_e.TICKET, stopped=rebuild_neutral.TICKET, ticket=TICKET):
    _, _, plan = _build(selection, stopped)
    try:
        ticket.mkdir(parents=True)
    except FileExistsError:
        base.require(_saved(ticket / "plan.json")[0] == plan, "Reselection ticket bound to different evidence")
    else:
        base.save(ticket / "plan.json", base.encode(plan))
    _unused(ticket)
    return ticket


def preview(plan):
    return ("EXP-002　中立化の直前照会で停止した後の単独選択 0 → 7（1回）\n"
            "再生を止め、イヤホンを外し、公式ツールを閉じてください。\n"
            f"設定送信0件で停止したときの11応答 SHA-256  {plan['referenceSha256']}\n"
            f"Report {plan['reportId']:02X}  選択要求1件  {plan['payloadHex']}\n"
            "8段・両ゲイン・全段適用・Flashへの設定要求は各0件。"
            "選択によって音量や有効な設定が変わり、再接続後も残る可能性があります。\n"
            "前後に11項目を読み戻し、直後の結果を段階Dの中立値と段階Cの初期PEQに照合して終了します。")


def execute(hid, *, selection=reselect_after_e.TICKET, stopped=rebuild_neutral.TICKET, ticket=TICKET,
            confirm=input, sleeper=time.sleep):
    reference, conditions, plan = _build(selection, stopped)
    base.require(_saved(ticket / "plan.json")[0] == plan, "Reselection ticket or evidence changed")
    _unused(ticket)
    lock_root = ticket.parent / "tickets"
    lock_root.mkdir(exist_ok=True)
    prompt = preview(plan) + f"\nこの選択操作を承認するときだけ {CONFIRMATION} を入力してください。\n> "
    with decomposition_once._device_lock(lock_root):
        return select_once._select_seven(hid, ticket, reference, prompt, CONFIRMATION, "exp002-reselect-after-stop",
                                         confirm, sleeper, expected_conditions=conditions)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "run"))
    args = parser.parse_args(argv)
    try:
        if args.action == "prepare":
            print(preview(_saved(prepare() / "plan.json")[0]))
            return 0
        base.require(sys.platform == "win32" and sys.stdin.isatty(), "Use an interactive Windows terminal")
        import hid
        result = execute(hid)
        print(result["status"], result.get("observedCondition"), TICKET / "result.json")
        return 0 if result["status"] == "readback-complete" else 1
    except (OSError, ValueError, ImportError, KeyError, TypeError, KeyboardInterrupt, EOFError) as exc:
        print(f"停止: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
