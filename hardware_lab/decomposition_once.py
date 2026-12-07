"""EXP-002. One manually confirmed N ↔ single-band transition on the observed Marigold."""

import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from . import baseline as base, checkpoint as cp, decomposition
from .first_band_once import _saved
from .neutral_once import describe_readback_differences
from .select_once import _exclusive, _snapshot


RUNS = base.RUNS.parent.parent / "exp-002" / "tickets"
SINGLES = tuple(f"S{i}" for i in range(1, 9))
APPLY = bytes((1, 10, 4, 0, 0, 255, 255)).ljust(63, b"\0")


def _reports(start, end, before, after):
    """Construct the two allowed payloads directly from the verified model and measured bytes."""
    base.require((start == "N" and end in SINGLES) or (end == "N" and start in SINGLES),
                 "Choose N to one Si or that Si to N")
    index = int((end if start == "N" else start)[1:]) - 1
    row = index + 1
    base.require(before[:row] + before[row+1:] == after[:row] + after[row+1:],
                 "The proposed profile changes a second reply")
    old, new = before[row], after[row]
    base.require(old[:7] == new[:7] and old[34:] == new[34:] and old[35] == 7 and
                 old[27:31] == new[27:31] and old[33] == new[33] == 2 and old[7:27] != new[7:27],
                 "Expected the measured PK section with unchanged frequency, Q, type and envelope")
    band = bytes((1, 9, 33, 0, index, 0, 0)) + new[7:34] + bytes((0, 7)) + bytes(27)
    return index, (band, APPLY)


def validate_device_and_time(reference, observation):
    base.require(base.identity(reference.target, observation.target) == "matching-os-interface",
                 "The measured checkpoints bind different devices")
    base.require(reference.sha256 == observation.sha256 or
                 cp._timestamp(reference.report["startedAt"]) >= cp._timestamp(observation.report["endedAt"]),
                 "The experiment start must follow the smartphone observation")


def validate_observation(observation, neutral):
    base.require(observation.stage == "e-after-smartphone" and observation.report["format"] == cp.FORMAT and
                 observation.report["referenceSha256"] == neutral.sha256,
                 "Use the stage E read of the stage D endpoint")
    validate_device_and_time(observation, neutral)


def _verify_recheck(ref, condition, observation, factory, neutral, root):
    start_sha = ref.report["referenceSha256"]
    failed = Path(root) / f"{condition}-to-N-{start_sha}"
    saved, _ = _saved(failed / "plan.json")
    base.require(cp.load_checkpoint(saved["paths"]["reference"]).sha256 == start_sha,
                 "The failed ticket's starting checkpoint changed")
    plan, start, _, _, plan_sha = _load(failed)
    result, result_sha = _saved(failed / "result.json")
    partial, _ = _saved(failed / "before" / "capture.json")
    trace = [json.loads(line) for line in (failed / "before" / "trace.jsonl").read_bytes().splitlines()]
    base.require(partial["trace"] == trace and
                 all(row["reportId"] == base.REPORT_ID and bytes(row["bytes"]) == cp._request(cp.QUERIES[i])
                     for i, row in enumerate(row for row in trace if row["direction"] == "tx")),
                 "The interrupted trace must contain only the original read requests")
    claim = (failed / "claimed").read_bytes()
    base.require(claim == _reference_claim(failed, plan).read_bytes() and
                 json.loads(claim) == dict(confirmation=f"APPLY {condition} TO N",
                                           timestamp=result["startedAt"], planSha256=plan_sha),
                 "The previous return was not claimed by an operator")
    base.require(result["format"] == "mg-dsp.exp002.result.v1" and result["status"] == "stopped"
                 and result["from"] == condition and result["to"] == "N"
                 and result["planSha256"] == plan_sha and result["referenceSha256"] == start_sha
                 and result["observationSha256"] == observation.sha256 and result["factorySha256"] == factory.sha256
                 and result["neutralSha256"] == neutral.sha256 and result["attemptedSettingWrites"] == 0
                 and result["completedSubmissions"] == 0 and result["uncertainSetting"] is None
                 and not (failed / "settings.jsonl").exists() and not (failed / "after").exists(),
                 "Return was not stopped before all setting submissions")
    base.require(partial["format"] == cp.FORMAT and partial["stage"] == f"exp002-{condition}-before"
                 and partial["status"] == "incomplete" and partial["referenceSha256"] == start.sha256
                 and partial["error"] == result["error"] and partial["target"] == result["target"]
                 and base.identity(partial["target"], ref.target) == "matching-os-interface"
                 and start.replies == ref.replies and start.sha256 == start_sha,
                 "Fresh read differs from the measured start or the incomplete preflight")
    times = [cp._timestamp(t) for t in (start.report["endedAt"], result["startedAt"], partial["startedAt"],
                                         partial["endedAt"], result["endedAt"], ref.report["startedAt"])]
    base.require(times == sorted(times), "Independent full read must follow the failed preflight")
    return dict(failedPlanSha256=plan_sha, failedResultSha256=result_sha, failedTicket=failed.name)


def validate_measured_condition(path, ref, observation, factory, neutral, condition, replies, *, ticket_root=RUNS):
    """Check the provenance as well as all eleven replies before using a measured condition."""
    path = Path(path).resolve()
    validate_observation(observation, neutral)
    validate_device_and_time(ref, observation)
    base.require(ref.report["format"] == cp.FORMAT and ref.replies == replies,
                 "All 693 bytes of the measured start must match the selected condition")
    separate_n_read = ref.stage == "exp002-baseline" and ref.report["referenceSha256"] == observation.sha256
    if condition == "N" and (ref.sha256 == observation.sha256 or separate_n_read):
        return
    if condition in SINGLES and ref.stage == "exp002-recheck":
        return _verify_recheck(ref, condition, observation, factory, neutral, ticket_root)
    base.require(path.name == "capture.json" and path.parent.name == "after",
                 "Use a measured control or a successful previous trial")
    result, _ = _saved(path.parent.parent / "result.json")
    base.require(result["status"] == "readback-complete" and result["afterSha256"] == ref.sha256,
                 "Operation did not finish with this measured capture")
    if ref.stage == "exp002-select-after" and condition in ("N", "F7"):
        plan, _ = _saved(path.parent.parent / "plan.json")
        measured_goal = neutral.replies if condition == "N" else factory.replies
        base.require(plan["format"] == "mg-dsp.exp002.reselect-after-e.v1"
                     and plan["factorySha256"] == factory.sha256 and plan["neutralSha256"] == neutral.sha256
                     and plan["observationSha256"] == ref.report["referenceSha256"] == observation.sha256
                     and result["referenceSha256"] == observation.sha256 and result["observedCondition"] == condition
                     and ref.replies == measured_goal
                     and result["attemptedSettingWrites"] == 1 and result["selectionSubmission"] == "submitted",
                     "Reselection did not establish the named condition")
        return
    base.require(ref.stage == f"exp002-{condition}-after" and result["format"] == "mg-dsp.exp002.result.v1"
                 and result["to"] == condition
                 and result["expectedEqualPayloadBytes"] == 693
                 and result["observationSha256"] == observation.sha256 and result["factorySha256"] == factory.sha256
                 and result["neutralSha256"] == neutral.sha256, "Previous trial is not a matching verified start")


def _build(factory, neutral, observation, start, end, reference=None, *, ticket_root=RUNS):
    paths = dict(factory=str(Path(factory).resolve()), neutral=str(Path(neutral).resolve()),
                 observation=str(Path(observation).resolve()))
    original, unity = decomposition.load_sources(paths["factory"], paths["neutral"])
    obs = cp.load_checkpoint(paths["observation"])
    validate_observation(obs, unity)
    before = decomposition.profile_replies(original, unity, start)
    after = decomposition.profile_replies(original, unity, end)
    index, frames = _reports(start, end, before, after)
    ref = None
    recovery = None
    if reference is not None:
        path = Path(reference).resolve()
        ref = cp.load_checkpoint(path)
        recovery = validate_measured_condition(path, ref, obs, original, unity, start, before, ticket_root=ticket_root)
        paths["reference"] = str(path)
    model = decomposition.condition_model(after if start == "N" else before)
    limit = model["forwardMaxDb" if start == "N" else "inverseMaxDb"]
    reports = [dict(reportId=base.REPORT_ID, operation=name, payloadHex=data.hex(" "))
               for name, data in zip(("write-band", "write-enable-bands"), frames, strict=True)]
    plan = dict(format="mg-dsp.exp002.plan.v1", paths=paths, factorySha256=original.sha256,
                neutralSha256=unity.sha256, observationSha256=obs.sha256,
                referenceSha256=ref.sha256 if ref else None, bandIndex=index, bandNumber=index+1,
                frequencyHz=int.from_bytes(after[index+1][27:29], "little"),
                q=int.from_bytes(after[index+1][29:31], "little", signed=True) / 256,
                fromGainDb=int.from_bytes(before[index+1][31:33], "little", signed=True) / 256,
                toGainDb=int.from_bytes(after[index+1][31:33], "little", signed=True) / 256,
                transitionIncreaseDb=max(0., limit), reports=reports, bandWrites=1, applyWrites=1,
                gainWrites=0, selectionWrites=0, flashWrites=0)
    plan.update({"from": start, "to": end})
    if recovery:
        plan["manualRecovery"] = recovery
    return plan, ref, before, after


def _name(plan):
    return f"{plan['from']}-to-{plan['to']}-{plan['referenceSha256']}"


def _reference_claim(ticket, plan):
    # The same visible baseline can survive a partially staged write. Reusing it
    # for another band might apply both bands even if the next preflight matches.
    return ticket.parent / ("used-reference-" + plan["referenceSha256"])


def prepare(factory, neutral, observation, start, end, reference, *, root=RUNS):
    base.require(reference is not None, "A measured start is required")
    plan, _, _, _ = _build(factory, neutral, observation, start, end, reference, ticket_root=root)
    ticket = Path(root).resolve() / _name(plan)
    base.require(not _reference_claim(ticket, plan).exists(), "Start checkpoint already used for a trial")
    if "manualRecovery" in plan:
        base.require(not (ticket.parent / plan["manualRecovery"]["failedTicket"] / "recovery-claimed").exists(),
                     "The failed trial already has a claimed successor")
    try:
        ticket.mkdir(parents=True)
    except FileExistsError:
        base.require(_saved(ticket / "plan.json")[0] == plan, "Existing ticket differs")
    else:
        base.save(ticket / "plan.json", base.encode(plan))
    base.require(not (ticket / "claimed").exists(), "Ticket already used; take a new independent read first")
    return ticket


def _load(ticket):
    stored, digest = _saved(ticket / "plan.json")
    built = _build(**stored["paths"], start=stored["from"], end=stored["to"], ticket_root=ticket.parent)
    base.require(stored == built[0] and built[1] is not None and ticket.name == _name(stored),
                 "Ticket or its bound evidence differs")
    return (*built, digest)


def _implementation():
    source = Path(__file__).resolve()
    files = (source, Path(decomposition.__file__), Path(cp.__file__))
    hashes = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in files}
    try:
        commit = subprocess.run(["git", "rev-parse", "--verify", "HEAD"], cwd=source.parent,
                                capture_output=True, text=True, check=True, timeout=3).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        commit = None
    return dict(commit=commit, moduleSha256=hashes)


def preview(plan):
    lines = [f"EXP-002  Marigold Custom 7  {plan['from']} → {plan['to']}",
             f"第{plan['bandNumber']}段 {plan['frequencyHz']} Hz（PK、Q {plan['q']}）を "
             f"{plan['fromGainDb']} → {plan['toGainDb']} dBへ戻します。設定1件と全段適用1件。",
             "残り7段・選択・両ゲイン・Flashへの設定要求は0件。全段適用で保留値が反映される可能性があります。",
             f"96 kHzモデルで直前に対する最大増加は {plan['transitionIncreaseDb']:.2f} dB。耳元の音圧は未測定です。",
             "中断時には部分変更が残る可能性があります。自動再送・自動復元は行いません。",
             "再生を止め、イヤホンを外し、他の設定ツールを閉じてください。"]
    if plan["referenceSha256"]:
        lines.append(f"直前の照合原本SHA-256  {plan['referenceSha256']}")
    else:
        lines.append("オフライン予告。実行用の操作票の発行には最新の開始条件の実測が必要です。")
    if "manualRecovery" in plan:
        lines.append("直前照会で止まった試行の設定送信は0件。独立して再読したSiからの新しい手動操作です。")
    for report in plan["reports"]:
        lines.append(f"Report {report['reportId']:02X}  {report['operation']}  {report['payloadHex']}")
    return "\n".join(lines)


@contextmanager
def _device_lock(root):
    # Held from preflight through the last read. The OS releases the lock on process exit.
    with (root / "device.lock").open("a+b") as lock:
        if sys.platform == "win32":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def _submit(handle, ticket, plan, result, sleeper):
    # Derive both frames again from pinned evidence at the transport boundary.
    # No payload, coefficients, band index or apply mask from the caller is sent.
    factory, neutral = decomposition.load_sources(plan["paths"]["factory"], plan["paths"]["neutral"])
    base.require((factory.sha256, neutral.sha256) == (plan["factorySha256"], plan["neutralSha256"]),
                 "The bound profile sources changed before submission")
    start, end = plan["from"], plan["to"]
    _, frames = _reports(start, end, decomposition.profile_replies(factory, neutral, start),
                         decomposition.profile_replies(factory, neutral, end))
    base.require(len(plan["reports"]) == 2 and all(
        row["reportId"] == base.REPORT_ID and row["payloadHex"] == frame.hex(" ")
        for row, frame in zip(plan["reports"], frames, strict=True)), "Unexpected HID settings in ticket")
    with (ticket / "settings.jsonl").open("x", encoding="utf8") as log:
        def record(phase, order, **fields):
            log.write(json.dumps(dict(timestamp=base.now(), phase=phase, order=order, **fields)) + "\n")
            log.flush()
            os.fsync(log.fileno())

        for order, frame in enumerate(frames, 1):
            record("attempt", order, reportId=base.REPORT_ID, payloadHex=frame.hex())
            result.update(attemptedSettingWrites=order, uncertainSetting=order)
            count = handle.write(bytes([base.REPORT_ID]) + frame)
            record("returned", order, byteCount=count)
            base.require(count == 64, f"Short submission at operation {order}; outcome unknown")
            result.update(completedSubmissions=order, uncertainSetting=None)
            if order == 1:
                sleeper(0.030)
                pending = bytes(handle.read(64, 1))
                if pending:
                    record("unsolicited", order, reportHex=pending.hex())
                    raise ValueError("Unexpected input before all-band apply")
            else:
                sleeper(0.060)


def execute(hid, ticket, *, confirm=input, sleeper=time.sleep):
    ticket = Path(ticket).resolve()
    plan, ref, expected_before, expected_after, digest = _load(ticket)
    start, end = plan["from"], plan["to"]
    confirmation = f"APPLY {start} TO {end}"
    base.require(not (ticket / "claimed").exists(), "Ticket already used")
    prompt = preview(plan) + f"\n実行する場合だけ {confirmation} と入力してください。\n> "
    base.require(confirm(prompt) == confirmation, "Cancelled before device access")
    with _device_lock(ticket.parent):
        started = base.now()
        claim = base.encode(dict(confirmation=confirmation, timestamp=started, planSha256=digest))
        if "manualRecovery" in plan:
            _exclusive(ticket.parent / plan["manualRecovery"]["failedTicket"] / "recovery-claimed", claim)
        _exclusive(_reference_claim(ticket, plan), claim)
        _exclusive(ticket / "claimed", claim)
        result = {k: plan[k] for k in ("from", "to", "factorySha256", "neutralSha256",
                                        "observationSha256", "referenceSha256")}
        result.update(format="mg-dsp.exp002.result.v1", planSha256=digest, status="stopped",
                      startedAt=started, attemptedSettingWrites=0, completedSubmissions=0, uncertainSetting=None)
        try:
            result["implementation"] = _implementation()
            result["connection"] = "single-open-handle-before-through-after"
            with cp.bound_handle(hid, ref, result) as (handle, target):
                before = _snapshot(handle, ticket / "before", f"exp002-{start}-before", ref, target)
                result["beforeSha256"] = before.sha256
                result["preflightComparison"] = cp.compare_checkpoints(ref, before)
                base.require(before.replies == expected_before == ref.replies, "Live start differs; no settings submitted")
                _submit(handle, ticket, plan, result, sleeper)
                after = _snapshot(handle, ticket / "after", f"exp002-{end}-after", ref, target)
                result["afterSha256"] = after.sha256
                result["comparison"] = cp.compare_checkpoints(before, after)
                differences = []
                for (command, index), wanted, actual in zip(cp.QUERIES, expected_after, after.replies, strict=True):
                    offsets = [i for i, (a, b) in enumerate(zip(wanted, actual, strict=True)) if a != b]
                    if offsets:
                        differences.append(dict(command=command, bandIndex=index, offsets=offsets))
                result["expectedReadbackDifferences"] = differences
                result["expectedEqualPayloadBytes"] = 693 - sum(len(row["offsets"]) for row in differences)
                result["status"] = "readback-mismatch" if differences else "readback-complete"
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
    actions = parser.add_subparsers(dest="action", required=True)
    for action in ("preview", "prepare"):
        p = actions.add_parser(action)
        for name in ("factory", "neutral", "observation"):
            p.add_argument("--" + name, type=Path, required=True)
        p.add_argument("--from", dest="start", required=True, choices=("N", *SINGLES))
        p.add_argument("--to", dest="end", required=True, choices=("N", *SINGLES))
        if action == "prepare":
            p.add_argument("--reference", type=Path, required=True)
    actions.add_parser("run").add_argument("--ticket", required=True, type=Path)
    args = vars(parser.parse_args(argv))
    action = args.pop("action")
    try:
        if action == "preview":
            print(preview(_build(**args)[0]))
        elif action == "prepare":
            ticket = prepare(**args)
            print(preview(_saved(ticket / "plan.json")[0]), ticket, sep="\n")
        else:
            ticket = args["ticket"].resolve()
            base.require(sys.platform == "win32" and sys.stdin.isatty() and ticket.parent == RUNS.resolve(),
                         "Use the prepared ticket in an interactive Windows terminal")
            import hid
            result = execute(hid, ticket)
            print(result["status"], ticket / "result.json")
            for line in describe_readback_differences(result["expectedReadbackDifferences"]):
                print(line)
            return 0 if result["status"] == "readback-complete" else 1
        return 0
    except (OSError, ValueError, KeyError, TypeError, ImportError, KeyboardInterrupt, EOFError) as exc:
        print(f"停止: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
