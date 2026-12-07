"""EXP-002: one manual N reconstruction after post-E selection reads exactly F7."""

import argparse
import hashlib
import json
from pathlib import Path
import sys
import time

from . import baseline as base, checkpoint as cp, decomposition_once, neutral, neutral_once, reselect_after_e
from .first_band_once import _saved
from .select_once import _SELECT_7, _exclusive, _snapshot


TICKET = reselect_after_e.TICKET.parent / "rebuild-after-reselect"
CONFIRMATION = "REBUILD N FROM F7"
RESELECTION = TICKET.parent / "reselect-after-rebuild-stop"
FOLLOWUP_TICKET = TICKET.parent / "rebuild-after-stop-reselection"
FOLLOWUP_CONFIRMATION = "REBUILD N AFTER RESELECT"


def _build(selection):
    selection = Path(selection).resolve()
    original_plan, plan_sha = _saved(selection / "plan.json")
    evidence_paths = [Path(original_plan[k]).resolve() for k in ("observation", "factory", "neutral")]
    observation, _, verified_plan = reselect_after_e._inputs(*evidence_paths)
    base.require(original_plan == verified_plan, "The selection plan or its bound sources changed")
    factory, unity = (cp.load_checkpoint(p) for p in evidence_paths[1:])
    base.require(factory.sha256 == verified_plan["factorySha256"] and unity.sha256 == verified_plan["neutralSha256"],
                 "Source evidence changed during validation")
    after, result_sha = _selected_f7(selection, observation, factory, "exp002-select", reselect_after_e.CONFIRMATION)
    return _plan(selection, observation.sha256, factory, unity, after, plan_sha, result_sha)


def _selected_f7(selection, observation, factory, stage, confirmation):
    result, result_sha = _saved(selection / "result.json")
    before = cp.load_checkpoint(selection / "before" / "capture.json")
    after = cp.load_checkpoint(selection / "after" / "capture.json")
    base.require(result["status"] == "readback-complete" and result.get("observedCondition") == "F7"
                 and result["format"] == "mg-dsp.exp001.select-once-result.v1"
                 and result["selectionSubmission"] == "submitted" and result["attemptedSettingWrites"] == 1
                 and result["hidWriteCount"] == 64,
                 "Rebuild requires a completed post-E selection classified as F7")
    base.require(result["referenceSha256"] == observation.sha256 and result["beforeSha256"] == before.sha256
                 and result["afterSha256"] == after.sha256 and before.stage == stage + "-before"
                 and after.stage == stage + "-after"
                 and all(c.report["format"] == cp.FORMAT and c.report["referenceSha256"] == observation.sha256
                         and base.identity(observation.target, c.target) == "matching-os-interface"
                         for c in (before, after)), "Selection source, stages or device binding differ")
    base.require(before.replies == observation.replies and after.replies == factory.replies
                 and result["preflightComparison"] == cp.compare_checkpoints(observation, before)
                 and result["comparison"] == cp.compare_checkpoints(observation, after),
                 "The observed pre-selection and all 693 F7 bytes must match")
    for directory, capture in (("before", before), ("after", after)):
        trace = (selection / directory / "trace.jsonl").read_bytes()
        base.require([json.loads(row) for row in trace.splitlines()] == capture.report["trace"],
                     "Selection journal differs from the verified capture")
    claim = json.loads((selection / "claimed").read_bytes())
    attempt = json.loads((selection / "attempt.json").read_bytes())
    base.require(claim == dict(operatorConfirmation=confirmation, timestamp=result["startedAt"])
                 and attempt["reportId"] == base.REPORT_ID and attempt["payloadHex"] == _SELECT_7[1:].hex(),
                 "Missing operator claim or wrong selection attempt")
    times = [cp._timestamp(t) for t in (observation.report["endedAt"], result["startedAt"],
             before.report["startedAt"], before.report["endedAt"], attempt["timestamp"], result["sentAt"], result["submittedAt"],
             after.report["startedAt"], after.report["endedAt"], result["endedAt"])]
    base.require(times == sorted(times), "Selection evidence is out of sequence")
    return after, result_sha


def _plan(selection, observation_sha, factory, unity, after, plan_sha, result_sha):
    reports = neutral.build_plan(factory)
    expected = neutral_once._expected_replies(factory, reports)
    base.require(expected == unity.replies, "D evidence differs from the reconstructed N plan")
    model = neutral.analyze(factory, reports)
    plan = dict(format="mg-dsp.exp002.rebuild-neutral.v1", selection=str(selection),
                observationSha256=observation_sha, factorySha256=factory.sha256, neutralSha256=unity.sha256,
                selectionPlanSha256=plan_sha, selectionResultSha256=result_sha, referenceSha256=after.sha256,
                reports=[dict(reportId=r.report_id, operation=r.name, bandIndex=r.band, payloadHex=r.payload.hex())
                         for r in reports], bandWrites=8, applyWrites=1, gainWrites=0, selectionWrites=0,
                flashWrites=0, peakIncreaseDb=model["peakIncreaseDb"], peakFrequencyHz=model["peakFrequencyHz"])
    return plan, factory, unity, after, reports


def _build_followup(selection, stopped, reselection):
    from . import reselect_after_rebuild_stop

    selection, stopped, reselection = (Path(p).resolve() for p in (selection, stopped, reselection))
    start, _, verified = reselect_after_rebuild_stop._build(selection, stopped)
    stored, plan_sha = _saved(reselection / "plan.json")
    base.require(stored == verified, "Reselection plan or stopped attempt differs")
    original_plan, _ = _saved(selection / "plan.json")
    factory, unity = (cp.load_checkpoint(original_plan[k]) for k in ("factory", "neutral"))
    base.require(factory.sha256 == stored["factorySha256"] and unity.sha256 == stored["neutralSha256"],
                 "Reselection source evidence changed")
    after, result_sha = _selected_f7(reselection, start, factory, "exp002-reselect-after-stop",
                                     reselect_after_rebuild_stop.CONFIRMATION)
    stopped_result, stopped_sha = _saved(stopped / "result.json")
    selection_result, read_sha = _saved(reselection / "result.json")
    base.require(stopped_sha == stored["stoppedResultSha256"] and read_sha == result_sha
                 and cp._timestamp(stopped_result["endedAt"]) <= cp._timestamp(selection_result["startedAt"]),
                 "Reselection must follow the recorded zero-write stop")
    plan, _, _, _, reports = _plan(reselection, stored["observationSha256"], factory, unity, after, plan_sha, result_sha)
    plan.update(format="mg-dsp.exp002.rebuild-after-stop-reselection.v1", stopped=str(stopped),
                stoppedResultSha256=stopped_sha, stoppedBeforeSha256=start.sha256)
    return plan, factory, unity, after, reports


def _store(plan, ticket):
    try:
        ticket.mkdir(parents=True)
    except FileExistsError:
        base.require(_saved(ticket / "plan.json")[0] == plan, "Rebuild ticket already bound to another start")
    else:
        base.save(ticket / "plan.json", base.encode(plan))
    base.require(not (ticket / "claimed").exists(), "Rebuild ticket already used")
    return ticket


def prepare(*, selection=reselect_after_e.TICKET, ticket=TICKET):
    return _store(_build(selection)[0], ticket)


def prepare_followup(*, selection=reselect_after_e.TICKET, stopped=TICKET, reselection=RESELECTION, ticket=FOLLOWUP_TICKET):
    return _store(_build_followup(selection, stopped, reselection)[0], ticket)


def preview(plan):
    return "\n".join([
        ("EXP-002  停止後に再選択したF7から全8段を中立化する別の単回操作"
         if "stoppedResultSha256" in plan else "EXP-002  再選択後のF7から全8段中立（N）を再構築する単回操作"),
        "再生を止め、イヤホンを外し、他の設定ツールを閉じてください。",
        f"実測F7の原本SHA-256  {plan['referenceSha256']}",
        "Custom 7の8段すべてを0 dBに設定し、全段適用を1回送ります。両ゲイン・選択・Flashへの設定は0件です。",
        f"モデル上の最大増加は {plan['peakFrequencyHz']:.0f} Hz付近で {plan['peakIncreaseDb']:.2f} dBです。",
        "段階Dの同じ一括手順では60 Hz段だけ元値が残りました。中断時は部分変更が残り得ます。",
        "直後に11応答を照合し、差があれば停止します。再接続保持と耳元の音圧は未確認です。",
        *(f"4B  {r['operation']}  {r['payloadHex']}" for r in plan["reports"]),
    ])


def execute(hid, *, ticket=TICKET, selection=reselect_after_e.TICKET, confirm=input, sleeper=time.sleep):
    return _execute(hid, ticket, _build(selection), CONFIRMATION, "exp002-rebuild", confirm, sleeper)


def execute_followup(hid, *, selection=reselect_after_e.TICKET, stopped=TICKET, reselection=RESELECTION,
                     ticket=FOLLOWUP_TICKET, confirm=input, sleeper=time.sleep):
    return _execute(hid, ticket, _build_followup(selection, stopped, reselection), FOLLOWUP_CONFIRMATION,
                    "exp002-rebuild-followup", confirm, sleeper)


def _execute(hid, ticket, evidence, confirmation, stage, confirm, sleeper):
    stored, plan_sha = _saved(ticket / "plan.json")
    plan, factory, unity, reference, reports = evidence
    base.require(stored == plan and not (ticket / "claimed").exists(), "Rebuild ticket changed or was already used")
    base.require(confirm(preview(plan) + f"\n今回の操作を承認するときだけ {confirmation} と入力してください。\n> ")
                 == confirmation, "Cancelled before device access")
    lock_root = ticket.parent / "tickets"
    lock_root.mkdir(exist_ok=True)
    with decomposition_once._device_lock(lock_root):
        started = base.now()
        _exclusive(ticket / "claimed", base.encode(dict(confirmation=confirmation, timestamp=started)))
        result = dict(format="mg-dsp.exp002.rebuild-neutral-result.v1", status="stopped", startedAt=started,
                      planSha256=plan_sha, observationSha256=plan["observationSha256"], referenceSha256=reference.sha256,
                      factorySha256=factory.sha256, neutralSha256=unity.sha256, attemptedSettingWrites=0,
                      completedSubmissions=0, uncertainSetting=None)
        try:
            result["implementation"] = decomposition_once._implementation()
            result["implementation"]["moduleSha256"]["rebuild_neutral.py"] = hashlib.sha256(
                Path(__file__).read_bytes()).hexdigest()
            with cp.bound_handle(hid, reference, result) as (handle, target):
                before = _snapshot(handle, ticket / "before", stage + "-before", reference, target)
                result["beforeSha256"] = before.sha256
                result["preflightComparison"] = cp.compare_checkpoints(reference, before)
                base.require(before.replies == reference.replies, "Current state differs from verified F7; stopped")
                neutral_once._apply(handle, ticket, factory, reports, result, sleeper)
                after = _snapshot(handle, ticket / "after", stage + "-after", reference, target)
                result["afterSha256"] = after.sha256
                result["comparison"] = cp.compare_checkpoints(before, after)
                result["comparisonToNeutral"] = cp.compare_checkpoints(unity, after)
                result["status"] = "readback-complete" if after.replies == unity.replies else "readback-mismatch"
        except BaseException as exc:
            result["error"] = str(exc)
            raise
        finally:
            result["endedAt"] = base.now()
            journal = ticket / "settings.jsonl"
            if journal.exists():
                result["settingsJournalSha256"] = hashlib.sha256(journal.read_bytes()).hexdigest()
            base.save(ticket / "result.json", base.encode(result))
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "run", "prepare-followup", "run-followup"))
    args = parser.parse_args(argv)
    try:
        if args.action in ("prepare", "prepare-followup"):
            ticket = prepare() if args.action == "prepare" else prepare_followup()
            print(preview(_saved(ticket / "plan.json")[0]))
            return 0
        base.require(sys.platform == "win32" and sys.stdin.isatty(), "Use an interactive Windows terminal")
        import hid
        result = execute(hid) if args.action == "run" else execute_followup(hid)
        ticket = TICKET if args.action == "run" else FOLLOWUP_TICKET
        print(result["status"], ticket / "result.json")
        if result["status"] == "readback-complete":
            print("Nの読戻しを確認しました。次の対照は段階Eを参照元とする独立したexp002-baselineの11応答で確認してください。")
            return 0
        print("Nとの不一致をローカル保存しました。再送せず、別の読取りと判断に進んでください。")
        return 1
    except (OSError, ValueError, ImportError, KeyError, TypeError, EOFError, KeyboardInterrupt) as exc:
        print(f"停止: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
