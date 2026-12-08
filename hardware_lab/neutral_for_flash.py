"""Manually neutralize Custom 7 and retain the measured evidence for a separate Flash operation."""

import argparse
from pathlib import Path
import sys
import time

from . import baseline as base, rebuild_neutral as rebuild, select_for_neutral_flash as select
from .first_band_once import _saved
from .reselect_after_rebuild_stop import _unused


TICKET = rebuild.TICKET.parent / "neutral-flash-neutral"
CONFIRMATION = "NEUTRAL BEFORE FLASH"
STAGE = "exp002-neutral-flash-neutral"


def _build(selection, reference, factory, neutral):
    selection, reference, factory, neutral = (Path(p).resolve() for p in (selection, reference, factory, neutral))
    start, f7, n, selection_plan = select._inputs(reference, factory, neutral)
    saved, selection_sha = _saved(selection / "plan.json")
    base.require(saved == selection_plan, "The selection ticket does not match the measured sources")
    fresh, result_sha = rebuild._selected_f7(selection, start, f7, "exp002-neutral-flash-select", select.CONFIRMATION)
    plan, _, _, _, reports = rebuild._plan(selection, start.sha256, f7, n, fresh, selection_sha, result_sha)
    plan.update(format="mg-dsp.exp002.neutral-before-flash.v1", source=str(reference), factory=str(factory),
                neutral=str(neutral))
    return plan, f7, n, fresh, reports


def prepare(*, selection, reference, factory, neutral, ticket=TICKET):
    plan, *_ = _build(selection, reference, factory, neutral)
    _unused(ticket)
    return rebuild._store(plan, ticket)


def _load(ticket):
    """Revalidate the saved plan and selection provenance, including for later offline auditing."""
    saved, _ = _saved(ticket / "plan.json")
    evidence = _build(saved["selection"], saved["source"], saved["factory"], saved["neutral"])
    base.require(evidence[0] == saved, "Neutralization ticket or source evidence differs")
    return evidence


def execute(hid, *, ticket=TICKET, confirm=input, sleeper=time.sleep):
    _unused(ticket)
    return rebuild._execute(hid, ticket, _load(ticket), CONFIRMATION, STAGE, confirm, sleeper)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    prep = sub.add_parser("prepare", help="Verify the completed selection and preview the eight bands and one apply")
    for name in ("selection", "reference", "factory", "neutral"):
        prep.add_argument("--" + name, required=True, type=Path)
    sub.add_parser("run", help="Use the fixed one-use neutralization ticket in an interactive Windows terminal")
    args = parser.parse_args(argv)
    try:
        if args.action == "prepare":
            ticket = prepare(selection=args.selection, reference=args.reference, factory=args.factory, neutral=args.neutral)
            print(rebuild.preview(_saved(ticket / "plan.json")[0]))
            return 0
        base.require(sys.platform == "win32" and sys.stdin.isatty(), "Use an interactive Windows terminal")
        import hid
        result = execute(hid)
        print(result["status"], TICKET / "result.json")
        return 0 if result["status"] == "readback-complete" else 1
    except (OSError, ValueError, ImportError, KeyError, TypeError, EOFError, KeyboardInterrupt) as exc:
        print(f"停止: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
