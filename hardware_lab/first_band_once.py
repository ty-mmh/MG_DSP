"""EXP-001: one operator-triggered 60 Hz band write followed by the observed all-band apply."""

import argparse
import hashlib
import json
from pathlib import Path
import sys
import time

from . import baseline as base, checkpoint as cp, neutral, neutral_once


RUNS = neutral_once.RUNS
TICKET_NAME = "first-band-once"
FOLLOWUP_TICKET_NAME = "first-band-after-precheck"
CONFIRMATION = "APPLY 60 HZ"


def _build(reference_path, source_path):
    reference = cp.load_checkpoint(reference_path)
    source = cp.load_checkpoint(source_path)
    base.require(reference.stage == "d-neutral-delayed" and reference.report["format"] == cp.FORMAT,
                 "Use the delayed eleven-read checkpoint after the incomplete neutral trial")
    base.require(base.identity(reference.target, source.target) == "matching-os-interface",
                 "The delayed and stage C checkpoints must refer to the same device and binding")
    reports = neutral.build_plan(source)
    neutral.validate_reports(source, reports)
    expected = list(neutral_once._expected_replies(source, reports))
    expected[1] = source.replies[1]
    base.require(reference.replies == tuple(expected),
                 "Expected the original first band and seven neutral bands in all 693 response bytes")
    band = reference.state["bands"][0]
    base.require((band["frequencyHz"], band["q"], band["gainDb"], band["typeCode"]) ==
                 (60, 26 / 256, -1306 / 256, 2), "The first band must be the observed 60 Hz PK stage")
    frequency, increase = neutral._peak_increase(reference.state["bands"])
    subset = (reports[0], reports[-1])
    plan = dict(format="mg-dsp.exp001.first-band.v1", reference=str(reference_path), source=str(source_path),
                referenceSha256=reference.sha256, sourceSha256=source.sha256,
                reports=[dict(order=i, operation=r.name, meaning=r.meaning, bandIndex=r.band,
                              reportId=r.report_id, payloadHex=r.payload.hex(" "))
                         for i, r in enumerate(subset, 1)],
                bandWrites=1, applyWrites=1, selectionWrites=0, gainWrites=0, flashWrites=0,
                peakIncreaseDb=increase, peakFrequencyHz=frequency)
    return reference, source, reports, plan


def _saved(path):
    raw = path.read_bytes()
    digest = hashlib.sha256(raw).hexdigest()
    base.require(path.with_suffix(".sha256").read_text(encoding="ascii").split()
                 == [digest, path.name], "Experiment evidence checksum differs")
    return json.loads(raw), digest


def _load(ticket):
    plan, _ = _saved(ticket / "plan.json")
    if ticket.name == FOLLOWUP_TICKET_NAME:
        reference, source, reports, regenerated = _followup(ticket.parent, Path(plan["communication"]).resolve())
    else:
        base.require(ticket.name == TICKET_NAME, "Unknown first-band trial")
        reference, source, reports, regenerated = _build(Path(plan["reference"]).resolve(),
                                                         Path(plan["source"]).resolve())
    base.require(plan == regenerated, "First-band ticket or bound inputs differ")
    return reference, source, reports, plan


def _store(ticket, plan):
    try:
        ticket.mkdir(parents=True)
    except FileExistsError:
        base.require(_load(ticket)[3] == plan, "First-band ticket already bound to another experiment")
    else:
        base.save(ticket / "plan.json", base.encode(plan))
    base.require(not (ticket / "claimed").exists(), "First-band ticket already used")
    return ticket


def prepare(reference, source, *, root=RUNS):
    """Bind a fixed single-use local ticket to the two verified checkpoints, offline."""
    _, _, _, plan = _build(Path(reference).resolve(), Path(source).resolve())
    return _store(Path(root).resolve() / TICKET_NAME, plan)


def _followup(root, communication_path):
    # This second, single-use ticket is solely for the observed sixth-band timeout.
    previous = root / TICKET_NAME
    ref, source, reports, original_plan = _load(previous)
    result, result_digest = _saved(previous / "result.json")
    before, before_digest = _saved(previous / "before" / "capture.json")
    claim_raw = (previous / "claimed").read_bytes()
    base.require(json.loads(claim_raw) == dict(confirmation=CONFIRMATION, timestamp=result["startedAt"]),
                 "Missing or inconsistent original operator claim")
    base.require(result["format"] == "mg-dsp.exp001.first-band-result.v1" and result["status"] == "stopped"
                 and result["referenceSha256"] == ref.sha256 and result["sourceSha256"] == source.sha256
                 and type(result["attemptedSettingWrites"]) is int and result["attemptedSettingWrites"] == 0
                 and type(result["completedSubmissions"]) is int and result["completedSubmissions"] == 0
                 and result["uncertainSetting"] is None and result["error"] == "Missing or unexpected HID response",
                 "Initial trial is not a verified zero-setting preflight failure")
    base.require(not any((previous / name).exists() for name in ("settings.jsonl", "after", "attempt.json"))
                 and not any(k in result for k in ("settingsJournalSha256", "beforeSha256", "afterSha256")),
                 "The initial trial contains evidence of later operations")
    base.require(before["format"] == cp.FORMAT and before["stage"] == "d-first-band-before"
                 and before["status"] == "incomplete" and before["referenceSha256"] == ref.sha256
                 and before["target"] == result["target"] and before["target"] == ref.target
                 and before["error"] == result["error"], "Unexpected incomplete preflight evidence")
    trace = before["trace"]
    journal = [json.loads(line) for line in (previous / "before" / "trace.jsonl").read_bytes().splitlines()]
    base.require(trace == journal and len(trace) == 14, "Expected six replies followed by a band-index-5 timeout")
    previous_time = cp._timestamp(before["startedAt"])
    for i, (row, known) in enumerate(zip(trace, ref.report["trace"][:14], strict=True)):
        expected = {k: known[k] for k in ("sequence", "direction", "command", "bandIndex", "reportId", "bytes")}
        if i == 13:
            expected.update(reportId=None, bytes=[])
        actual = {k: row[k] for k in expected}
        base.require(json.dumps(actual) == json.dumps(expected), "Incomplete read trace differs from allowed prefix")
        timestamp = cp._timestamp(row["timestamp"])
        base.require(previous_time <= timestamp, "Unordered preflight trace")
        previous_time = timestamp

    comm = cp.load_checkpoint(communication_path)
    base.require(comm.stage == "d-first-band-communication" and comm.report["format"] == cp.FORMAT
                 and comm.report["referenceSha256"] == ref.sha256 and comm.target == ref.target
                 and comm.replies == ref.replies, "Communication check differs from the original 693-byte baseline")
    base.require(cp._timestamp(result["startedAt"]) <= cp._timestamp(before["startedAt"]) and
                 previous_time <= cp._timestamp(before["endedAt"]) <= cp._timestamp(result["endedAt"])
                 <= cp._timestamp(comm.report["startedAt"]), "Communication check must follow the initial failure")
    times = [cp._timestamp(t) for t in (comm.report["startedAt"], *(r["timestamp"] for r in comm.report["trace"]),
                                         comm.report["endedAt"])]
    base.require(times == sorted(times), "Communication trace falls outside its acquisition interval")
    plan = dict(original_plan, format="mg-dsp.exp001.first-band-followup.v1", communication=str(communication_path),
                provenance=dict(initialPlanSha256=_saved(previous / "plan.json")[1],
                                initialResultSha256=result_digest, initialBeforeSha256=before_digest,
                                initialClaimSha256=hashlib.sha256(claim_raw).hexdigest(), communicationSha256=comm.sha256))
    return ref, source, reports, plan


def prepare_followup(communication, *, root=RUNS):
    """Prepare the separate manual trial after the zero-write interruption and complete communication check."""
    root = Path(root).resolve()
    _, _, _, plan = _followup(root, Path(communication).resolve())
    return _store(root / FOLLOWUP_TICKET_NAME, plan)


def _preview(plan):
    lines = [
        "EXP-001  60 Hz 第1段の単独書き込み  /  MOONDROP Marigold  /  Custom 7",
        f"適用前の11応答原本 SHA-256  {plan['referenceSha256']}",
        "1  Report 4B  第1段（60 Hz、Q 0.1015625、PK）のゲインを −5.1015625 → 0 dB に変更",
        "2  Report 4B  公式ログで観測した全段適用マスクを1回送信",
        "第2～8段への書き込み・両ゲイン・選択・Flashへの設定要求は0件です。",
        "公式ログでは8段を書いてから全段を適用しました。この2件だけを送る順序は今回の実験条件です。",
        "適用は8段に及ぶため、未反映の設定があると他段にも影響する可能性があります。",
        f"取得係数モデルの変更前に対する最大増加は約 {plan['peakIncreaseDb']:.2f} dB"
        f"（約 {plan['peakFrequencyHz']:.1f} Hz）。耳元の音圧、電源再接続後の保持は未確認です。",
        "再生を停止し、イヤホンを外し、公式タブを閉じたまま操作してください。",
        "直前の11応答を遅延原本と照合し、適用直後に11項目を読み戻します。異常時は再送せず停止します。",
    ]
    if "provenance" in plan:
        lines.insert(1, "別の手動試行。初回は設定送信0件で停止し、後続の通信確認で11応答が基準と一致しました。")
    return "\n".join(lines)


def execute(hid, ticket, *, confirm=input, sleeper=time.sleep):
    ticket = Path(ticket).resolve()
    reference, source, reports, plan = _load(ticket)
    return neutral_once._execute_checked(hid, ticket, reference, source, reports, _preview(plan), CONFIRMATION,
                                         first_band_only=True, confirm=confirm, sleeper=sleeper,
                                         provenance=plan.get("provenance"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    prep = sub.add_parser("prepare", help="Inspect the two reports and prepare the ticket offline")
    prep.add_argument("--reference", required=True, type=Path, help="Delayed stage D readback")
    prep.add_argument("--source", required=True, type=Path, help="Stage C post-selection readback")
    followup = sub.add_parser("prepare-followup", help="Prepare the separate ticket after a verified preflight timeout")
    followup.add_argument("--communication", required=True, type=Path, help="Successful eleven-read communication check")
    run = sub.add_parser("run", help="Submit the two reports once from an interactive Windows terminal")
    run.add_argument("--ticket", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.action in ("prepare", "prepare-followup"):
            ticket = (prepare(args.reference, args.source) if args.action == "prepare" else
                      prepare_followup(args.communication))
            print(_preview(_load(ticket)[3]))
            print(ticket)
            return 0
        base.require(sys.platform == "win32" and sys.stdin.isatty(), "Use an interactive Windows terminal")
        ticket = args.ticket.resolve()
        base.require(ticket in ((RUNS / TICKET_NAME).resolve(), (RUNS / FOLLOWUP_TICKET_NAME).resolve()),
                     "Use the prepared first-band experiment ticket")
        import hid
        result = execute(hid, ticket)
        print("実機の読戻し", result["status"], ticket / "result.json")
        for line in neutral_once.describe_readback_differences(result["expectedReadbackDifferences"]):
            print(line)
        return 0 if result["status"] == "readback-complete" else 1
    except (OSError, ValueError, TypeError, KeyError, ImportError, EOFError, KeyboardInterrupt) as exc:
        print(f"停止: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
