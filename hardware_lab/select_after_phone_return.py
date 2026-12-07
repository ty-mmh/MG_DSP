"""One operator-triggered selection after the second phone trial, with two measured references."""

import argparse
import hashlib
from pathlib import Path
import sys
import time

from . import baseline as base, checkpoint as cp, decomposition_once, neutral as neutral_dsp, select_once
from .first_band_once import _saved
from .reselect_after_rebuild_stop import _unused


TICKET = base.RUNS.parent.parent / "exp-002" / "select-after-phone-return"
CONFIRMATION = "SELECT 7 AFTER PHONE"
FOLLOWUP_TICKET = TICKET.with_name("select-after-phone-return-followup")
FOLLOWUP_CONFIRMATION = "SELECT 7 AFTER CHECK"


def _inputs(returned, neutral, factory):
    paths = {k: Path(v).resolve() for k, v in (("returned", returned), ("neutral", neutral), ("factory", factory))}
    start, n, f7 = (cp.load_checkpoint(paths[k]) for k in ("returned", "neutral", "factory"))
    for sample, stage in ((start, "exp002-after-phone-comparison"), (n, "exp002-baseline"),
                          (f7, "exp002-reselect-after-stop-after")):
        base.require(sample.report["format"] == cp.FORMAT and sample.stage == stage
                     and base.identity(sample.target, start.target) == "matching-os-interface",
                     "Require the three measured checkpoints on the same device binding")
    base.require(start.report["referenceSha256"] == n.sha256
                 and cp._timestamp(f7.report["endedAt"]) <= cp._timestamp(n.report["startedAt"])
                 and cp._timestamp(n.report["endedAt"]) <= cp._timestamp(start.report["startedAt"]),
                 "Phone return must follow and reference the neutral observation")
    receipt, receipt_sha = _saved(paths["factory"].parent.parent / "result.json")
    base.require(receipt["status"] == "readback-complete" and receipt["observedCondition"] == "F7"
                 and receipt["afterSha256"] == f7.sha256 and receipt["referenceSha256"] == f7.report["referenceSha256"]
                 and receipt["attemptedSettingWrites"] == 1 and receipt["selectionSubmission"] == "submitted"
                 and hashlib.sha256(b"".join(f7.replies)).hexdigest() == neutral_dsp._REFERENCE_PAYLOAD_SHA256,
                 "Factory reference must be the completed earlier selection with the initial PEQ")

    diff = cp.compare_checkpoints(f7, n)
    base.require(all(before == after for before, after in diff["readableFields"].values()),
                 "Neutral reference selection or global gains differ")
    for band in n.state["bands"]:
        neutral_dsp._unity(band["words"])
        base.require(band["gainDb"] == 0, "Expected eight neutral gains")
    for i, row in enumerate(diff["raw"]):
        allowed = set(range(7, 27)) | {31, 32} if 1 <= i <= 8 else set()
        base.require(set(row["changedPayloadOffsets"]) <= allowed, "Neutral reference differs outside PEQ words and gain")
    expected = [bytearray(reply) for reply in f7.replies]
    expected[0][3] = 0
    for band in expected[1:9]:
        band[35] = 0
    base.require(start.replies == tuple(map(bytes, expected)), "Return preflight must match the measured initial selection 0")
    plan = dict(format="mg-dsp.exp002.select-after-phone-return.v1", **{k: str(v) for k, v in paths.items()},
                referenceSha256=start.sha256, neutralSha256=n.sha256, factorySha256=f7.sha256, factoryResultSha256=receipt_sha,
                reportId=base.REPORT_ID, payloadHex=select_once._SELECT_7[1:].hex(),
                selectionWrites=1, bandWrites=0, gainWrites=0, applyWrites=0, flashWrites=0)
    return start, n, f7, plan


def prepare(*, returned, neutral, factory, ticket=TICKET):
    _, _, _, plan = _inputs(returned, neutral, factory)
    return _store(ticket, plan)


def prepare_followup(communication, *, stopped=TICKET, ticket=FOLLOWUP_TICKET):
    from .phone_selection_followup import build
    _, _, _, plan = build(stopped, communication)
    return _store(ticket, plan)


def _store(ticket, plan):
    try:
        ticket.mkdir(parents=True)
    except FileExistsError:
        base.require(_saved(ticket / "plan.json")[0] == plan, "Ticket already bound to different evidence")
    else:
        base.save(ticket / "plan.json", base.encode(plan))
    _unused(ticket)
    return ticket


def execute(hid, *, ticket=TICKET, confirm=input, sleeper=time.sleep):
    saved, plan_sha = _saved(ticket / "plan.json")
    inputs = _inputs(saved["returned"], saved["neutral"], saved["factory"])
    return _execute(hid, ticket, saved, plan_sha, inputs, CONFIRMATION, confirm, sleeper)


def execute_followup(hid, *, ticket=FOLLOWUP_TICKET, confirm=input, sleeper=time.sleep):
    from .phone_selection_followup import build
    saved, plan_sha = _saved(ticket / "plan.json")
    inputs = build(saved["stopped"], saved["communication"])
    return _execute(hid, ticket, saved, plan_sha, inputs, FOLLOWUP_CONFIRMATION, confirm, sleeper)


def _execute(hid, ticket, saved, plan_sha, inputs, confirmation, confirm, sleeper):
    start, n, f7, plan = inputs
    base.require(saved == plan, "Ticket or measurements changed")
    _unused(ticket)
    followup = confirmation == FOLLOWUP_CONFIRMATION
    title = "通信確認後の別試行　選択 0 → 7（1回）" if followup else "スマートフォン試聴後の選択 0 → 7（1回）"
    prompt = (f"EXP-002 {title}\n"
              "再生を停止し、イヤホンを外し、公式ツールを閉じてください。\n"
              "直前の11項目が一致した場合だけ選択を1件送ります。バンド・両ゲイン・全段適用・Flash保存要求は各0件です。\n"
              "音量や有効な設定が変わり、再接続後も選択が残る可能性があります。直後に11項目を読み戻します。\n"
              f"実行する場合は {confirmation} と入力して Enter を押してください。\n> ")
    lock_root = ticket.parent / "tickets"
    lock_root.mkdir(exist_ok=True)
    with decomposition_once._device_lock(lock_root):
        stage = "exp002-phone-selection-followup" if followup else "exp002-phone-selection"
        result = select_once._select_seven(hid, ticket, start, prompt, confirmation, stage,
                                           confirm, sleeper, expected_conditions={"N": n.replies, "F7": f7.replies})
    after = cp.load_checkpoint(ticket / "after" / "capture.json")
    receipt, result_sha = _saved(ticket / "result.json")
    base.require(after.sha256 == result["afterSha256"] and receipt == result, "Post-selection evidence differs")
    comparisons = dict(planSha256=plan_sha, resultSha256=result_sha,
                       neutral=cp.compare_checkpoints(n, after), factory=cp.compare_checkpoints(f7, after))
    base.save(ticket / "reference-comparisons.json", base.encode(comparisons))
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    prep = sub.add_parser("prepare", help="Bind three saved measurements without accessing HID")
    for name in ("returned", "neutral", "factory"):
        prep.add_argument("--" + name, required=True, type=Path)
    follow = sub.add_parser("prepare-followup", help="Bind a separate ticket to the verified communication check")
    follow.add_argument("--communication", required=True, type=Path)
    sub.add_parser("run", help="Operator-confirmed single selection in a Windows terminal")
    sub.add_parser("run-followup", help="Use the separate ticket after the zero-write timeout")
    args = parser.parse_args(argv)
    try:
        if args.action == "prepare":
            print(prepare(returned=args.returned, neutral=args.neutral, factory=args.factory) / "plan.json")
            return 0
        if args.action == "prepare-followup":
            print(prepare_followup(args.communication) / "plan.json")
            return 0
        base.require(sys.platform == "win32" and sys.stdin.isatty(), "Use an interactive Windows terminal")
        import hid
        ticket = FOLLOWUP_TICKET if args.action == "run-followup" else TICKET
        result = execute_followup(hid) if args.action == "run-followup" else execute(hid)
        print(result["status"], result.get("observedCondition"), ticket / "result.json")
        return 0 if result["status"] == "readback-complete" else 1
    except (OSError, ValueError, ImportError, KeyError, TypeError, EOFError, KeyboardInterrupt) as exc:
        print(f"停止: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
