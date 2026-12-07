"""Versioned local listening observations and transport state."""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from uuid import UUID, uuid4

from .analyzer import validate_preferences


FORMAT = "audio-laboratory-session"
VERSION = 1
DEFAULTS = {
    "track": None, "profile": None, "device": None, "device_id": None,
    "track_sha256": None, "profile_sha256": None,
    "position": 0.0, "start": 0.0, "end": 0.0, "volume_db": -24.0,
    "mode": "Original", "loop": False, "analysis_visible": False,
}


def _seconds(value):
    if type(value) not in (int, float) or not 0 <= value <= sys.float_info.max:
        raise ValueError("時刻は0以上の有限な秒数で指定してください。")
    return value


def _interval(start, end, *, point_allowed):
    _seconds(start)
    if end is None and point_allowed:
        return
    _seconds(end)
    if end < start or (end == start and not point_allowed):
        raise ValueError("区間の終了時刻は開始時刻より後に設定してください。")


def _state(value):
    if not isinstance(value, dict) or value.keys() - DEFAULTS.keys() - {"analysis_settings", "exp002"}:
        raise ValueError("保存された再生条件に未対応の項目があります。")
    state = {**DEFAULTS, **value}
    if "analysis_settings" in state:
        state["analysis_settings"] = validate_preferences(state["analysis_settings"])
    for key in ("track", "profile", "device", "device_id"):
        if state[key] is not None and not isinstance(state[key], str):
            raise ValueError(f"{key} は文字列で保存してください。")
    for key in ("track_sha256", "profile_sha256"):
        digest = state[key]
        if digest is not None and (not isinstance(digest, str) or not re.fullmatch("[0-9a-fA-F]{64}", digest)):
            raise ValueError(f"{key} は SHA-256 の16進表記で保存してください。")
    _seconds(state["position"])
    _interval(state["start"], state["end"], point_allowed=True)
    if state["end"] is None or (state["loop"] and state["start"] == state["end"]):
        raise ValueError("保存された区間を確認してください。")
    volume = state["volume_db"]
    if type(volume) not in (float, int) or not -80 <= volume <= 0:
        raise ValueError("再生音量は −80〜0 dB で指定してください。")
    if state["mode"] not in ("Original", "Flat"):
        raise ValueError("再生モードを確認してください。")
    if "exp002" in state:
        trial = state["exp002"]
        if (not isinstance(trial, dict) or state["mode"] != "Original"
                or trial.get("volume_db") != volume or not -80 <= volume <= -24
                or type(trial.get("common_db")) not in (int, float) or not -100 <= trial["common_db"] <= 0
                or trial.get("condition") not in ("N", "F7", *(f"S{i}" for i in range(1, 9)))
                or any(not isinstance(trial.get(k), str) or not trial[k] for k in
                       ("factory", "neutral", "observation", "endpoint_id"))
                or any(not isinstance(trial.get(k), str) or not re.fullmatch(r"[0-9a-f]{64}", trial[k])
                       for k in ("factory_sha256", "neutral_sha256", "observation_sha256"))
                or not state["track_sha256"] or not state["profile_sha256"]):
            raise ValueError("EXP-002 の固定試聴条件を検証できません。")
    if any(type(state[key]) is not bool for key in ("loop", "analysis_visible")):
        raise ValueError("ループ状態と分析表示状態には真偽値を指定してください。")
    return state


def _copy_record(value):
    if not isinstance(value, dict):
        raise ValueError("比較条件はJSONオブジェクトで指定してください。")
    return json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))


def _timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _check_entry(kind, entry):
    if not isinstance(entry, dict) or not isinstance(entry.get("conditions"), dict):
        raise ValueError("記録の比較条件を読み取れません。")
    stamp = entry.get("timestamp")
    if not isinstance(stamp, str) or datetime.fromisoformat(stamp).utcoffset() is None:
        raise ValueError("記録日時にはタイムゾーンが必要です。")
    if kind == "events":
        _seconds(entry.get("position"))
        if not isinstance(entry.get("action"), str) or not entry["action"].strip():
            raise ValueError("操作名がありません。")
        return
    if "end" not in entry:
        raise ValueError("終了時刻がありません。")
    _interval(entry.get("start"), entry["end"], point_allowed=kind == "notes")
    if kind == "notes" and (not isinstance(entry.get("text"), str) or not entry["text"].strip()):
        raise ValueError("聴感メモの本文を入力してください。")


def _bad_constant(token):
    raise ValueError(f"有限数以外の値が含まれています ({token})。")


class Session:
    def __init__(self):
        self.notes = []
        self.regions = []
        self.events = []
        self.id = str(uuid4())
        self._path = None
        self._digest = None

    def _add(self, kind, **fields):
        entry = _copy_record({"timestamp": _timestamp(), **fields})
        _check_entry(kind, entry)
        getattr(self, kind).append(entry)
        return entry

    def note(self, text, start, end, conditions, analysis=None):
        return self._add("notes", text=text, start=start, end=end, conditions=conditions, analysis=analysis)

    def region(self, start, end, conditions):
        return self._add("regions", start=start, end=end, conditions=conditions)

    def event(self, action, position, conditions):
        return self._add("events", action=action, position=position, conditions=conditions)

    def save(self, path, state):
        state = _state(state)
        path = Path(path).absolute()
        if path.suffix.lower() != ".json" or path.is_symlink():
            raise ValueError("セッション用の .json ファイルを指定してください。")
        for key in ("track", "profile"):
            if state[key] and Path(state[key]).resolve() == path.resolve():
                raise ValueError("音源と診断原本には上書きできません。")
        record = {
            "format": FORMAT, "version": VERSION, "id": self.id, "state": state,
            "notes": self.notes, "regions": self.regions, "events": self.events,
        }
        for field in ("notes", "regions", "events"):
            for entry in record[field]:
                _check_entry(field, entry)
        data = (json.dumps(record, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode("utf-8")
        # All writers to this path use the same exclusive staging name. Its rename
        # commits a complete file and releases the claim in one filesystem action.
        staged = path.with_name(path.name + ".saving")
        try:
            stream = staged.open("xb")
        except FileExistsError as error:
            raise ValueError("同じ保存先で書き込み中、または前回の一時ファイルが残っています。") from error
        committed = False
        try:
            with stream:
                if path.exists():
                    if self._path != path.resolve() or self._digest != hashlib.sha256(path.read_bytes()).digest():
                        raise ValueError("別のファイルまたは他で更新された記録です。新しい名前を指定してください。")
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(staged, path)
            committed = True
            self._path = path.resolve()
            self._digest = hashlib.sha256(data).digest()
        finally:
            if not committed:
                staged.unlink(missing_ok=True)

    @classmethod
    def load(cls, path):
        path = Path(path)
        data = path.read_bytes()
        record = json.loads(data, parse_constant=_bad_constant)
        if (not isinstance(record, dict) or record.get("format") != FORMAT or
                type(record.get("version")) is not int or record["version"] != VERSION):
            raise ValueError("対応する Audio Laboratory Player セッションを選んでください。")
        state = _state(record.get("state"))
        session = cls()
        if not isinstance(record.get("id"), str):
            raise ValueError("セッション識別子がありません。")
        session.id = str(UUID(record["id"]))
        for field in ("notes", "regions", "events"):
            entries = record.get(field)
            if not isinstance(entries, list):
                raise ValueError(f"{field} を一覧として読み取れません。")
            # Also checks nested experiment data for numbers such as 1e99999.
            for entry in entries:
                _check_entry(field, entry)
                getattr(session, field).append(_copy_record(entry))
        session._path = path.resolve()
        session._digest = hashlib.sha256(data).digest()
        return session, state
