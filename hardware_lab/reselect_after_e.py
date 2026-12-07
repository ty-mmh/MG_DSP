"""EXP-002 preparation: inspect Custom 7 once after a verified stage-E default readback."""

import argparse
from pathlib import Path
import sys
import time

from . import baseline as base, checkpoint as cp, decomposition, select_once
from .first_band_once import _saved


TICKET = base.RUNS.parent.parent / "exp-002" / "reselect-after-e"
CONFIRMATION = "INSPECT CUSTOM 7"


def _inputs(observation, factory, neutral):
    factory_sample, neutral_sample = decomposition.load_sources(factory, neutral)
    current = cp.load_checkpoint(observation)
    base.require(current.report["format"] == cp.FORMAT and current.stage == "e-after-smartphone"
                 and current.report["referenceSha256"] == neutral_sample.sha256
                 and cp._timestamp(current.report["startedAt"]) >= cp._timestamp(neutral_sample.report["endedAt"])
                 and base.identity(current.target, factory_sample.target) == "matching-os-interface",
                 "Require stage E on the same binding after the verified stage D capture")
    # Stage C observed only these nine bytes changing when switching 0 to 7.
    expected = [bytearray(payload) for payload in factory_sample.replies]
    expected[0][3] = 0
    for band in expected[1:9]:
        band[35] = 0
    base.require(current.replies == tuple(map(bytes, expected)),
                 "Stage E must match the observed initial state in all 693 bytes")
    plan = dict(format="mg-dsp.exp002.reselect-after-e.v1", observation=str(observation),
                factory=str(factory), neutral=str(neutral), observationSha256=current.sha256,
                factorySha256=factory_sample.sha256, neutralSha256=neutral_sample.sha256,
                reportId=base.REPORT_ID, payloadHex=select_once._SELECT_7[1:].hex(),
                selectionWrites=1, bandWrites=0, gainWrites=0, applyWrites=0, flashWrites=0)
    return current, {"N": neutral_sample.replies, "F7": factory_sample.replies}, plan


def prepare(observation, factory, neutral, *, ticket=TICKET):
    _, _, plan = _inputs(*(Path(p).resolve() for p in (observation, factory, neutral)))
    try:
        ticket.mkdir(parents=True)
    except FileExistsError:
        base.require(_saved(ticket / "plan.json")[0] == plan, "Ticket bound to different evidence")
    else:
        base.save(ticket / "plan.json", base.encode(plan))
    base.require(not (ticket / "claimed").exists(), "Ticket already used")
    return ticket


def execute(hid, *, ticket=TICKET, confirm=input, sleeper=time.sleep):
    saved, _ = _saved(ticket / "plan.json")
    reference, conditions, plan = _inputs(*(Path(saved[k]).resolve() for k in ("observation", "factory", "neutral")))
    base.require(saved == plan, "Ticket or source changed")
    prompt = (
        "EXP-002 準備　選択0 → Custom 7を1回だけ選び、直後の状態を調べます。\n"
        "再生を停止し、イヤホンを外し、公式ツールを閉じてください。\n"
        "選択によって音量や設定が変わり、再接続後も残る可能性があります。\n"
        "バンド・両ゲイン・全段適用・Flashの設定要求は0件。前後に既知の11項目を照会します。\n"
        "操作後はN、初期PEQのF7、その他のどれに一致するかを記録して終了します。\n"
        f"この選択操作を承認するときだけ {CONFIRMATION} を入力してください。\n> "
    )
    return select_once._select_seven(hid, ticket, reference, prompt, CONFIRMATION, "exp002-select",
                                     confirm, sleeper, expected_conditions=conditions)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    prep = sub.add_parser("prepare", help="Create a local preview without device access")
    for name in ("observation", "factory", "neutral"):
        prep.add_argument("--" + name, required=True, type=Path)
    sub.add_parser("run", help="Select once, with confirmation in an interactive Windows terminal")
    args = parser.parse_args(argv)
    try:
        if args.action == "prepare":
            print(prepare(args.observation, args.factory, args.neutral) / "plan.json")
            return 0
        base.require(sys.platform == "win32" and sys.stdin.isatty(), "Use an interactive Windows terminal")
        import hid
        result = execute(hid)
        print(result["status"], result.get("observedCondition"), TICKET / "result.json")
        return 0 if result["status"] == "readback-complete" else 1
    except (ValueError, OSError, KeyError, TypeError, ImportError, EOFError, KeyboardInterrupt) as exc:
        print(f"停止: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
