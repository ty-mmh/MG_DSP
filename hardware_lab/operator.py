"""Prepare the operator's record of the first official UI change. No HID access."""

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path


def load_checkpoint(path):
    from .baseline import evidence, load_capture

    path = Path(path).resolve(strict=True)
    raw, capture = load_capture(path)
    if path.name != "capture.json" or (capture.get("format"), capture.get("status"), capture.get("stage")) != (
        "exp-001-hid-readback", "complete", "pre-change"
    ):
        raise ValueError("B の直前に --stage pre-change で採取した完了原本を指定してください。")
    state, _ = evidence(capture)
    return hashlib.sha256(raw).hexdigest(), capture["capturedAt"], state


def agrees_at_ui_precision(value, displayed):
    resolution = Decimal(1).scaleb(min(0, displayed.as_tuple().exponent))
    return abs(Decimal(str(value)) - displayed) <= resolution / 2


def make_plan(args, checkpoint):
    digest, captured_at, state = checkpoint
    if not args.profile.strip():
        raise ValueError("--profile に公式画面で確認した現在の編集対象名を記入してください。")
    if args.slot is not None:
        if args.ui_pk or args.ui_slot != state["slot"] or args.slot == state["slot"] or not 1 <= args.slot <= 7:
            raise ValueError("現在と異なる、公式画面で番号を確認できた非ゼロの選択肢を指定してください。")
        change = dict(action="select-only", before=args.ui_slot, after=args.slot)
    else:
        if args.ui_slot is not None or not args.ui_pk or not 1 <= args.pk <= 8:
            raise ValueError("対象PKの番号（1～8）と画面の --ui-pk 周波数 Q ゲイン が必要です。")
        hz, q, gain = args.ui_pk
        if not all(x.is_finite() for x in (hz, q, gain)) or not (10 < hz < 24000 and q > 0 and -5 <= gain <= 6):
            raise ValueError("公式画面のPK値を確認してください。変更後のゲインは −6 dB 以上に限定します。")
        observed = state["bands"][args.pk - 1]
        consistent = (observed["typeCode"] == 2 and observed["frequencyHz"] == hz
                      and agrees_at_ui_precision(observed["q"], q)
                      and agrees_at_ui_precision(observed["gainDb"], gain))
        change = dict(action="attenuate-existing-PK", bandOneBased=args.pk, frequencyHz=str(hz), q=str(q),
                      beforeDb=str(gain), afterDb=str(gain - 1),
                      matchesReadbackAtUiPrecision=consistent,
                      readbackAtSameIndex={k: observed[k] for k in ("frequencyHz", "q", "typeCode", "gainDb")})
    return dict(experiment="EXP-001-B", target="MOONDROP Marigold 35D8:011C", reportIdExpected="4B",
                checkpointSha256=digest, checkpointUtc=captured_at, uiProfile=args.profile,
                uiSaveBehavior=args.flash, intendedChange=change)


def decimal_arg(text):
    try:
        return Decimal(text)
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError("画面上の数値を入力してください。") from exc


def preview(plan):
    change = plan["intendedChange"]
    if change["action"] == "select-only":
        operation = f"選択のみ　番号 {change['before']} → {change['after']}。公式UIに独立した選択がある場合に限ります。"
    else:
        operation = (f"既存PK #{change['bandOneBased']}　{change['frequencyHz']} Hz、Q {change['q']} を維持し、"
                     f"{change['beforeDb']} → {change['afterDb']} dB。"
                     f"同じ番号の読戻し値 {change['readbackAtSameIndex']}。バンク対応は未確認です。")
        if not change["matchesReadbackAtUiPrecision"]:
            operation += "\n画面値と基準の同じ段に差があります。編集先・段番号・型を公式画面で再選定し、その画面を保存してください。"
    return "\n".join([
        f"{plan['target']}　公式UIの編集対象「{plan['uiProfile']}」", operation,
        f"直前基準 {plan['checkpointUtc']}　SHA-256 {plan['checkpointSha256']}",
        f"画面上の保存挙動 {plan['uiSaveBehavior']}。実際のレポート列・書込先・Flashへの反映は観測対象です。",
        "全8バンド、全体ゲイン、選択番号、以前のCustomや永続状態にも影響し、元へ戻せない可能性があります。",
        "再生・通知を停止して耳から外し、対象個体と直前基準を照合し、観測を開始してください。",
        "予定外の通信・差分、応答喪失、切断時は操作を止め、次は既知照会だけで状態を採取します。",
    ])


def record(plan, folder, ask):
    if plan["intendedChange"].get("matchesReadbackAtUiPrecision") is False:
        if ask("編集先と既存PKを再確認し、異なる読戻しと画面を保存して画面値で進める場合 UI-PK と入力 > ") != "UI-PK":
            raise ValueError("画面値と読戻しの差を要確認として中止しました。")
    if plan["uiSaveBehavior"] == "inseparable" and ask("変更と保存が不可分です。旧内容を失う可能性を受け入れる場合 SAVE と入力 > ") != "SAVE":
        raise ValueError("保存を伴う操作への同意を記録しませんでした。")
    if ask("同一個体・直前基準・画面値・無音・耳外し・観測を確認し、自分で1回操作する場合 ONE と入力 > ") != "ONE":
        raise ValueError("操作票の承認を中止しました。")
    # One first operation per immediate baseline, even across concurrent processes.
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (plan["checkpointSha256"] + ".json")
    with path.open("x", encoding="utf-8") as f:
        json.dump(dict(plan, operatorApprovedUtc=datetime.now(timezone.utc).isoformat(),
                       status="approved-before-gesture", observedOutcome=None), f, ensure_ascii=False, indent=2)
    return path


def main():
    parser = argparse.ArgumentParser(description="段階Bの最初の公式UI操作をプレビューします。機器との通信はありません。")
    parser.add_argument("capture", type=Path, help="操作直前の基準 capture.json")
    parser.add_argument("--profile", required=True, help="公式画面で確認した対象名")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--slot", type=int, help="画面で確認した非ゼロ番号への独立した選択")
    action.add_argument("--pk", type=int, help="公式UI上の既存PKの番号（1始まり）")
    parser.add_argument("--ui-slot", type=int, help="--slot の操作前に公式画面に表示された現在番号")
    parser.add_argument("--ui-pk", type=decimal_arg, nargs=3, metavar=("HZ", "Q", "DB"), help="公式画面の変更前の値")
    parser.add_argument("--flash", choices=["unknown", "no-explicit-save", "inseparable"], default="unknown",
                        help="画面の挙動。順に不明、明示保存なし、変更と保存が不可分")
    parser.add_argument("--record", action="store_true", help="プレビュー後に利用者が操作票を対話承認して保存")
    args = parser.parse_args()
    try:
        plan = make_plan(args, load_checkpoint(args.capture))
        print(preview(plan))
        if args.record:
            if not sys.stdin.isatty():
                raise ValueError("操作票は対話端末で確認してください。")
            folder = Path(__file__).resolve().parents[1] / ".lab-data" / "exp-001" / "operator"
            path = record(plan, folder, input)
            print(f"操作前の承認記録 {path}。観測中の公式UIで利用者が1回操作し、直後の読戻しへ進んでください。")
    except (ValueError, OSError, KeyError, EOFError) as exc:
        parser.exit(1, f"中止　{exc}\n")


if __name__ == "__main__":
    main()
