"""EXP-001 D: operator-triggered Device Neutral PEQ on the observed Marigold."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import time

from . import baseline as base, checkpoint as cp, neutral
from .select_once import _exclusive, _snapshot


RUNS = base.RUNS.parent / "stage-d"
TICKET_NAME = "device-neutral-once"
CONFIRMATION = "NEUTRAL 8"


def _plan(reference, checkpoint, reports):
    return dict(format="mg-dsp.exp001.device-neutral.v1", reference=str(reference),
                referenceSha256=checkpoint.sha256, model=neutral.analyze(checkpoint, reports),
                reports=[dict(order=n, operation=r.name, meaning=r.meaning, reportId=r.report_id,
                              bandIndex=r.band, payloadHex=r.payload.hex(" "))
                         for n, r in enumerate(reports, 1)],
                bandWrites=8, applyWrites=1, selectionWrites=0, gainWrites=0, flashWrites=0)


def _load(ticket):
    path = ticket / "plan.json"
    raw = path.read_bytes()
    base.require(path.with_suffix(".sha256").read_text(encoding="ascii").split()
                 == [hashlib.sha256(raw).hexdigest(), path.name], "Operation ticket checksum differs")
    saved = json.loads(raw)
    reference = Path(saved["reference"]).resolve()
    checkpoint = cp.load_checkpoint(reference)
    reports = neutral.build_plan(checkpoint)
    base.require(saved == _plan(reference, checkpoint, reports), "Stage D plan or reference differs")
    return checkpoint, reports, saved


def prepare(reference, *, root=RUNS):
    """Build the fixed offline ticket. Each workspace has one stage D application."""
    reference = Path(reference).resolve()
    checkpoint = cp.load_checkpoint(reference)
    reports = neutral.build_plan(checkpoint)
    plan = _plan(reference, checkpoint, reports)
    ticket = Path(root).resolve() / TICKET_NAME
    try:
        ticket.mkdir(parents=True)
    except FileExistsError:
        base.require(_load(ticket)[0].sha256 == checkpoint.sha256, "Ticket already bound to another reference")
    else:
        base.save(ticket / "plan.json", base.encode(plan))
    base.require(not (ticket / "claimed").exists(), "This ticket was already used")
    return ticket


def _preview(plan):
    model = plan["model"]
    lines = [
        "EXP-001 D  Device Neutral PEQ  /  MOONDROP Marigold  /  Custom 7",
        f"原本 SHA-256  {plan['referenceSha256']}",
        "各段の周波数・Qを維持してPEQゲインを0 dBへ変更し、全段を適用します。",
        "設定要求は8段と全段適用の9件。選択・両ゲイン・Flashへの要求は0件です。",
        f"96 kHz係数モデルの相対増加は最大約 {model['peakIncreaseDb']:.2f} dB "
        f"（約 {model['peakFrequencyHz']:.0f} Hz）。耳元の音圧は未測定です。",
    ]
    for report in plan["reports"]:
        lines.append(f"  {report['order']:2}  HID {report['reportId']:02X}  {report['meaning']}")
    lines.extend([
        "再生を止め、イヤホンを外し、公式タブを閉じてください。USBは接続したままにします。",
        "Customの内容が変わり、途中の停止では部分変更が残る可能性があります。電源再接続後の保持は未検証です。",
        "同じ接続で直前の11応答を基準に照合し、設定後に11項目を再読します。再試行・自動復元は0回です。",
        "読戻し確認後の試聴はHost Originalで低音量から。元プロファイルのHost Flatを重ねないでください。",
    ])
    return "\n".join(lines)


def _expected_replies(reference, reports):
    """Only the coefficients and band gain can differ from the 693 source bytes."""
    expected = list(reference.replies)
    for idx, report in enumerate(reports[:8], 1):
        payload = bytearray(expected[idx])
        payload[7:27] = report.payload[7:27]
        payload[31:33] = report.payload[31:33]
        expected[idx] = bytes(payload)
    return tuple(expected)


def _check_after(reference, after, reports):
    expected = _expected_replies(reference, reports)
    differences = []
    for (name, index), wanted, actual in zip(cp.QUERIES, expected, after.replies, strict=True):
        offsets = [i for i, (a, b) in enumerate(zip(wanted, actual, strict=True)) if a != b]
        if offsets:
            differences.append(dict(command=name, bandIndex=index, offsets=offsets))
    return differences


def describe_readback_differences(differences):
    """Describe saved zero-based payload offsets using the eleven known reply layouts."""
    for row in differences:
        offsets = set(row["offsets"])
        fields = []
        if row["command"] == "band":
            name = f"第{row['bandIndex'] + 1}段"
            word_count = len({(i - 7) // 4 for i in offsets if 7 <= i < 27})
            if word_count:
                fields.append(f"係数{word_count}語")
            offsets.difference_update(range(7, 27))
            layout = [(27, 29, "周波数"), (29, 31, "Q"), (31, 33, "バンドゲイン"), (33, 34, "型")]
        else:
            name, end = {"slot": ("選択番号", 4), "preamp": ("全体ゲイン03", 5),
                         "preGain23": ("プレゲイン23", 5)}[row["command"]]
            layout = [(3, end, "読値")]
        for start, end, field in layout:
            if offsets.intersection(range(start, end)):
                fields.append(field)
                offsets.difference_update(range(start, end))
        if offsets:
            fields.append("その他の応答バイト（位置" + ", ".join(map(str, sorted(offsets))) + "）")
        yield f"期待値との差　{name}　" + "、".join(fields)


def _apply(handle, ticket, reference, reports, result, sleeper, *, first_band_only=False):
    """Validate the full neutral design before selecting either fixed operation sequence."""
    neutral.validate_reports(reference, reports)
    if first_band_only:
        reports = (reports[0], reports[-1])
    with (ticket / "settings.jsonl").open("x", encoding="utf-8") as log:
        def record(phase, n, **fields):
            row = dict(timestamp=base.now(), phase=phase, order=n, **fields)
            log.write(json.dumps(row) + "\n")
            log.flush()
            os.fsync(log.fileno())

        for n, report in enumerate(reports, 1):
            packet = bytes((report.report_id,)) + report.payload
            record("attempt", n, name=report.name, reportId=report.report_id, payloadHex=report.payload.hex())
            result.update(attemptedSettingWrites=n, uncertainSetting=n)
            count = handle.write(packet)
            record("returned", n, byteCount=count)
            base.require(count == 64, f"Short submission at operation {n}; outcome unknown")
            result.update(completedSubmissions=n, uncertainSetting=None)
            if n < len(reports):
                # B2 completion to next band/apply was 25.6-26.9 ms.
                sleeper(0.030)
                unexpected = bytes(handle.read(64, 1))
                if unexpected:
                    record("unsolicited", n, reportHex=unexpected.hex())
                    raise ValueError(f"Unsolicited input after operation {n}; stopped")
            else:
                # B2 completion of apply to the next command was 50.9 ms.
                sleeper(0.060)


def execute(hid, ticket, *, confirm=input, sleeper=time.sleep):
    ticket = Path(ticket).resolve()
    reference, reports, plan = _load(ticket)
    return _execute_checked(hid, ticket, reference, reference, reports, _preview(plan), CONFIRMATION,
                            first_band_only=False, confirm=confirm, sleeper=sleeper)


def _execute_checked(hid, ticket, reference, source, reports, preview, confirmation, *,
                     first_band_only, confirm, sleeper, provenance=None):
    """Compare the live baseline, apply one named plan, and verify every byte against the goal."""
    base.require(not (ticket / "claimed").exists(), "Ticket already used; do not repeat")
    prompt = preview + f"\n実行するときだけ {confirmation} と入力して Enter を押してください。\n> "
    base.require(confirm(prompt) == confirmation, "Cancelled before device access")
    started = base.now()
    _exclusive(ticket / "claimed", base.encode(dict(confirmation=confirmation, timestamp=started)))
    schema = "first-band-result" if first_band_only else "device-neutral-result"
    stage = "d-first-band" if first_band_only else "d-neutral"
    result = dict(format=f"mg-dsp.exp001.{schema}.v1", status="stopped", startedAt=started,
                  referenceSha256=reference.sha256, attemptedSettingWrites=0, completedSubmissions=0,
                  uncertainSetting=None)
    if first_band_only:
        result["sourceSha256"] = source.sha256
    if provenance is not None:
        result["provenance"] = provenance
    try:
        with cp.bound_handle(hid, reference, result) as (handle, target):
            before = _snapshot(handle, ticket / "before", stage + "-before", reference, target)
            result["beforeSha256"] = before.sha256
            result["preflightComparison"] = cp.compare_checkpoints(reference, before)
            base.require(result["preflightComparison"]["equalPayloadBytes"] == 693,
                         "Before readback differs from the experiment baseline; no settings submitted")
            _apply(handle, ticket, source, reports, result, sleeper, first_band_only=first_band_only)
            after = _snapshot(handle, ticket / "after", stage + "-after", reference, target)
            result["afterSha256"] = after.sha256
            result["comparison"] = cp.compare_checkpoints(before, after)
            result["expectedReadbackDifferences"] = _check_after(source, after, reports)
            result["matchesExpectedState"] = after.state == neutral.expected_state(source)
            result["status"] = ("readback-complete" if result["matchesExpectedState"]
                                and not result["expectedReadbackDifferences"] else "readback-mismatch")
    except BaseException as exc:
        result["error"] = str(exc)
        raise
    finally:
        result["endedAt"] = base.now()
        journal = ticket / "settings.jsonl"
        if journal.is_file():
            result["settingsJournalSha256"] = hashlib.sha256(journal.read_bytes()).hexdigest()
        base.save(ticket / "result.json", base.encode(result))
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    prep = sub.add_parser("prepare", help="Preview the nine reports and create the fixed offline ticket")
    prep.add_argument("--reference", type=Path, required=True)
    run = sub.add_parser("run", help="Human-triggered application in an interactive Windows terminal")
    run.add_argument("--ticket", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.action == "prepare":
            ticket = prepare(args.reference)
            print(_preview(_load(ticket)[2]))
            print(ticket)
            return 0
        base.require(sys.platform == "win32" and sys.stdin.isatty(), "Use an interactive Windows terminal")
        ticket = args.ticket.resolve()
        base.require(ticket == (RUNS / TICKET_NAME).resolve(), "Use the fixed ticket in this workspace")
        import hid
        result = execute(hid, ticket)
        print("実機の読戻し", result["status"], ticket / "result.json")
        for line in describe_readback_differences(result["expectedReadbackDifferences"]):
            print(line)
        return 0 if result["status"] == "readback-complete" else 1
    except (OSError, ValueError, TypeError, KeyError, ImportError, EOFError, KeyboardInterrupt) as exc:
        print(f"停止: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
