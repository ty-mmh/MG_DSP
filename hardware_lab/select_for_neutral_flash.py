"""One manually confirmed selection of Custom 7 before the neutral retention experiment."""

import argparse
from pathlib import Path
import sys
import time

from . import baseline as base, checkpoint as cp, decomposition, decomposition_once, select_once
from .first_band_once import _saved
from .reselect_after_rebuild_stop import _unused


TICKET = base.RUNS.parent.parent / "exp-002" / "neutral-flash-select"
CONFIRMATION = "SELECT 7 FOR NEUTRAL FLASH"


def _inputs(reference, factory, neutral):
    reference, factory, neutral = (Path(p).resolve() for p in (reference, factory, neutral))
    start = cp.load_checkpoint(reference)
    f7, n = decomposition.load_sources(factory, neutral)
    base.require(start.stage == "exp002-neutral-flash-baseline" and start.report["format"] == cp.FORMAT
                 and base.identity(start.target, f7.target) == "matching-os-interface"
                 and cp._timestamp(start.report["startedAt"]) >= cp._timestamp(n.report["endedAt"]),
                 "Require this experiment's measured baseline on the same interface")
    expected = [bytearray(payload) for payload in f7.replies]
    expected[0][3] = 0
    for band in expected[1:9]:
        band[35] = 0
    base.require(start.replies == tuple(map(bytes, expected)), "Require selection 0 and the complete initial PEQ")
    plan = dict(format="mg-dsp.exp002.neutral-flash-selection.v1",
                reference=str(reference), referenceSha256=start.sha256, factory=str(factory), factorySha256=f7.sha256,
                neutral=str(neutral), neutralSha256=n.sha256, reportId=base.REPORT_ID,
                payloadHex=select_once._SELECT_7[1:].hex(), selectionWrites=1, bandWrites=0,
                gainWrites=0, applyWrites=0, flashWrites=0)
    return start, f7, n, plan


def prepare(reference, factory, neutral, *, ticket=TICKET):
    _, _, _, plan = _inputs(reference, factory, neutral)
    try:
        ticket.mkdir(parents=True)
    except FileExistsError:
        base.require(_saved(ticket / "plan.json")[0] == plan, "Ticket already bound to different evidence")
    else:
        base.save(ticket / "plan.json", base.encode(plan))
    _unused(ticket)
    return ticket


def execute(hid, *, ticket=TICKET, confirm=input, sleeper=time.sleep):
    saved, _ = _saved(ticket / "plan.json")
    start, f7, n, plan = _inputs(saved["reference"], saved["factory"], saved["neutral"])
    base.require(plan == saved, "Selection ticket or measurements differ")
    _unused(ticket)
    prompt = ("中立設定の保存実験　1. 選択0 → Custom 7を1回\n"
              "再生を止めてイヤホンを外し、公式ツールを閉じてください。\n"
              "直前11応答が原本と一致すると選択を1件送信します。選択で音量や有効な設定が変わり得ます。\n"
              "この操作のバンド・両ゲイン・全段適用・Flash保存要求は各0件です。直後に11項目を照会します。\n"
              f"実行する場合は {CONFIRMATION} を入力して Enter を押してください。\n> ")
    lock_root = ticket.parent / "tickets"
    lock_root.mkdir(exist_ok=True)
    with decomposition_once._device_lock(lock_root):
        return select_once._select_seven(hid, ticket, start, prompt, CONFIRMATION, "exp002-neutral-flash-select",
                                         confirm, sleeper, expected_conditions={"F7": f7.replies, "N": n.replies})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    prep = sub.add_parser("prepare", help="Bind the offline preview to measured checkpoints")
    for name in ("reference", "factory", "neutral"):
        prep.add_argument("--" + name, type=Path, required=True)
    sub.add_parser("run", help="Manually select 7 once in an interactive Windows terminal")
    args = parser.parse_args(argv)
    try:
        if args.action == "prepare":
            print(prepare(args.reference, args.factory, args.neutral) / "plan.json")
            return 0
        base.require(sys.platform == "win32" and sys.stdin.isatty(), "Use an interactive Windows terminal")
        import hid
        result = execute(hid)
        print(result["status"], result.get("observedCondition"), TICKET / "result.json")
        return 0 if result["status"] == "readback-complete" else 1
    except (OSError, ValueError, KeyError, TypeError, ImportError, KeyboardInterrupt, EOFError) as exc:
        print(f"停止: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
