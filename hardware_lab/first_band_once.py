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


def _load(ticket):
    path = ticket / "plan.json"
    raw = path.read_bytes()
    base.require(path.with_suffix(".sha256").read_text(encoding="ascii").split()
                 == [hashlib.sha256(raw).hexdigest(), path.name], "First-band ticket checksum differs")
    plan = json.loads(raw)
    reference, source, reports, regenerated = _build(Path(plan["reference"]).resolve(),
                                                     Path(plan["source"]).resolve())
    base.require(plan == regenerated, "First-band ticket or bound inputs differ")
    return reference, source, reports, plan


def prepare(reference, source, *, root=RUNS):
    """Bind a fixed single-use local ticket to the two verified checkpoints, offline."""
    _, _, _, plan = _build(Path(reference).resolve(), Path(source).resolve())
    ticket = Path(root).resolve() / TICKET_NAME
    try:
        ticket.mkdir(parents=True)
    except FileExistsError:
        base.require(_load(ticket)[3] == plan, "First-band ticket already bound to another experiment")
    else:
        base.save(ticket / "plan.json", base.encode(plan))
    base.require(not (ticket / "claimed").exists(), "First-band ticket already used")
    return ticket


def _preview(plan):
    return "\n".join([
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
    ])


def execute(hid, ticket, *, confirm=input, sleeper=time.sleep):
    ticket = Path(ticket).resolve()
    reference, source, reports, plan = _load(ticket)
    return neutral_once._execute_checked(hid, ticket, reference, source, reports, _preview(plan), CONFIRMATION,
                                         first_band_only=True, confirm=confirm, sleeper=sleeper)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    prep = sub.add_parser("prepare", help="Inspect the two reports and prepare the ticket offline")
    prep.add_argument("--reference", required=True, type=Path, help="Delayed stage D readback")
    prep.add_argument("--source", required=True, type=Path, help="Stage C post-selection readback")
    run = sub.add_parser("run", help="Submit the two reports once from an interactive Windows terminal")
    run.add_argument("--ticket", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.action == "prepare":
            ticket = prepare(args.reference, args.source)
            print(_preview(_load(ticket)[3]))
            print(ticket)
            return 0
        base.require(sys.platform == "win32" and sys.stdin.isatty(), "Use an interactive Windows terminal")
        ticket = args.ticket.resolve()
        base.require(ticket == (RUNS / TICKET_NAME).resolve(), "Use the fixed first-band ticket")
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
