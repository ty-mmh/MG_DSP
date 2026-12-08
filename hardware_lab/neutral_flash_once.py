"""Request EQ Flash once after a measured, operator-confirmed neutralization of Custom 7."""

import argparse
import hashlib
import json
from pathlib import Path
import sys
import time

from . import baseline as base, candidate, checkpoint as cp, decomposition_once, neutral_for_flash
from .first_band_once import _saved
from .reselect_after_rebuild_stop import _unused
from .select_once import _exclusive, _snapshot


TICKET = neutral_for_flash.TICKET.with_name("neutral-flash-save-once")
CONFIRMATION = "SAVE NEUTRAL TO FLASH"


def _flash_packet():
    report = candidate._report("write-eq-flash", "EQ Flash", b"")
    packet = bytes((report.report_id,)) + report.payload
    # B2 and B3 fulfilled this same 63-byte EQ Flash request on Report 4B.
    base.require(packet == bytes((0x4B, 1, 1, 0)).ljust(64, b"\0"), "Unexpected EQ Flash frame")
    return packet


def _inputs(source):
    plan, factory, neutral, start, reports = neutral_for_flash._load(source)
    stored, plan_sha = _saved(source / "plan.json")
    result, result_sha = _saved(source / "result.json")
    before, after = (cp.load_checkpoint(source / name / "capture.json") for name in ("before", "after"))
    base.require(stored == plan and result["format"] == "mg-dsp.exp002.rebuild-neutral-result.v1"
                 and result["status"] == "readback-complete" and result["completedSubmissions"] == 9
                 and result["attemptedSettingWrites"] == 9 and result["uncertainSetting"] is None
                 and result["planSha256"] == plan_sha and result["neutralSha256"] == neutral.sha256
                 and result["factorySha256"] == factory.sha256 and result["referenceSha256"] == start.sha256,
                 "Require a completed neutralization with all nine submissions")
    base.require(before.stage == neutral_for_flash.STAGE + "-before" and after.stage == neutral_for_flash.STAGE + "-after"
                 and before.sha256 == result["beforeSha256"] and after.sha256 == result["afterSha256"]
                 and before.replies == start.replies and after.replies == neutral.replies
                 and all(c.report["format"] == cp.FORMAT and c.report["referenceSha256"] == start.sha256
                         and c.target == result["target"] for c in (before, after))
                 and result["preflightComparison"] == cp.compare_checkpoints(start, before)
                 and result["comparison"] == cp.compare_checkpoints(before, after)
                 and result["comparisonToNeutral"] == cp.compare_checkpoints(neutral, after),
                 "Fresh neutralization must reproduce all eleven measured neutral responses")
    claim = json.loads((source / "claimed").read_bytes())
    base.require(claim == dict(confirmation=neutral_for_flash.CONFIRMATION, timestamp=result["startedAt"]),
                 "Missing neutralization confirmation")
    journal = (source / "settings.jsonl").read_bytes()
    base.require(hashlib.sha256(journal).hexdigest() == result["settingsJournalSha256"],
                 "Neutralization journal checksum differs")
    rows = [json.loads(row) for row in journal.splitlines()]
    base.require(len(rows) == 18, "Incomplete neutralization journal")
    times = [start.report["endedAt"], result["startedAt"], before.report["startedAt"], before.report["endedAt"]]
    for i, (report, sent, returned) in enumerate(zip(reports, rows[::2], rows[1::2], strict=True), 1):
        base.require(sent == dict(timestamp=sent["timestamp"], phase="attempt", order=i, name=report.name,
                                  reportId=report.report_id, payloadHex=report.payload.hex())
                     and returned == dict(timestamp=returned["timestamp"], phase="returned", order=i, byteCount=64),
                     "Neutralization journal differs from the verified eight-band plan and apply")
        times.extend((sent["timestamp"], returned["timestamp"]))
    times.extend((after.report["startedAt"], after.report["endedAt"], result["endedAt"]))
    stamps = [cp._timestamp(t) for t in times]
    base.require(stamps == sorted(stamps), "Out-of-sequence neutralization")
    packet = _flash_packet()
    flash_plan = dict(format="mg-dsp.exp002.neutral-flash-save.v1", source=str(source.resolve()),
                      sourcePlanSha256=plan_sha, sourceResultSha256=result_sha, referenceSha256=after.sha256,
                      historicNeutralSha256=neutral.sha256, reportId=packet[0], payloadHex=packet[1:].hex(),
                      flashWrites=1, bandWrites=0, selectionWrites=0, gainWrites=0, applyWrites=0)
    return after, flash_plan


def prepare(*, source=neutral_for_flash.TICKET, ticket=TICKET):
    _, plan = _inputs(source)
    _unused(ticket)
    try:
        ticket.mkdir(parents=True)
    except FileExistsError:
        base.require(_saved(ticket / "plan.json")[0] == plan, "Flash ticket bound to other evidence")
    else:
        base.save(ticket / "plan.json", base.encode(plan))
    return ticket


def preview(plan):
    return ("Custom 7　8段中立をFlashに保存する要求を1回送信\n"
            "再生を止め、イヤホンを外し、公式ツールを閉じ、読戻し終了までUSBを接続してください。\n"
            "選択7、8段のゲイン0 dB・段階Dと同じ40係数、両ゲイン0 dBを直前に11項目で照合します。\n"
            f"保存予定の読戻し原本 SHA-256  {plan['referenceSha256']}\n"
            f"設定要求1件  Report {plan['reportId']:02X}  {plan['payloadHex']}\n"
            "選択・バンド・全段適用・両ゲインへの設定要求は0件です。\n"
            "Customや起動時の設定が上書きされる可能性があります。保存範囲・完全な復元は未確定です。\n"
            "通信や電源が途切れると保存結果は不明です。直後の11項目は現在値の確認で、永続性は未確認です。")


def execute(hid, *, source=neutral_for_flash.TICKET, ticket=TICKET, confirm=input, sleeper=time.sleep):
    ref, plan = _inputs(source)
    stored, plan_sha = _saved(ticket / "plan.json")
    base.require(stored == plan, "Flash ticket or its bound evidence changed")
    _unused(ticket)
    base.require(confirm(preview(plan) + f"\n今回の保存を承認するときだけ {CONFIRMATION} と入力してください。\n> ")
                 == CONFIRMATION, "Cancelled before device access")
    lock_root = ticket.parent / "tickets"
    lock_root.mkdir(exist_ok=True)
    with decomposition_once._device_lock(lock_root):
        started = base.now()
        _exclusive(ticket / "claimed", base.encode(dict(confirmation=CONFIRMATION, timestamp=started)))
        result = dict(format="mg-dsp.exp002.neutral-flash-save-result.v1", status="stopped", startedAt=started,
                      referenceSha256=ref.sha256, planSha256=plan_sha, attemptedSettingWrites=0,
                      flashSubmission="not-attempted", reconnectRetention="unmeasured")
        try:
            with cp.bound_handle(hid, ref, result) as (handle, target):
                before = _snapshot(handle, ticket / "before", "exp002-neutral-flash-save-before", ref, target)
                result["beforeSha256"] = before.sha256
                result["preflightComparison"] = cp.compare_checkpoints(ref, before)
                base.require(before.replies == ref.replies, "Live preflight differs from N; stopped before Flash")
                packet = _flash_packet()
                _exclusive(ticket / "attempt.json", base.encode(dict(timestamp=base.now(), reportId=packet[0],
                                                                      payloadHex=packet[1:].hex())))
                result.update(attemptedSettingWrites=1, flashSubmission="uncertain", sentAt=base.now())
                count = handle.write(packet)
                returned = base.now()
                _exclusive(ticket / "returned.json", base.encode(dict(timestamp=returned, byteCount=count)))
                result["hidWriteCount"] = count
                base.require(count == 64, "Short Flash submission; outcome unknown; do not repeat")
                result.update(flashSubmission="submitted", submittedAt=returned)
                # B2 and B3 observed 507.0 and 505.9 ms from send completion to the next query.
                sleeper(0.510)
                after = _snapshot(handle, ticket / "after", "exp002-neutral-flash-save-after", ref, target)
                result["afterSha256"] = after.sha256
                result["comparison"] = cp.compare_checkpoints(before, after)
                result["status"] = "readback-complete" if after.replies == ref.replies else "readback-mismatch"
        except BaseException as exc:
            result["error"] = str(exc)
            raise
        finally:
            result["endedAt"] = base.now()
            base.save(ticket / "result.json", base.encode(result))
    return result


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
        print(result["status"], result["flashSubmission"], TICKET / "result.json")
        return 0 if result["status"] == "readback-complete" else 1
    except (OSError, ValueError, TypeError, KeyError, ImportError, KeyboardInterrupt, EOFError) as exc:
        print(f"停止: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
