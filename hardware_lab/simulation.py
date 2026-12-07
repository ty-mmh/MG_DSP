"""EXP-001 A4. An in-memory experiment with synthetic states and no transport."""

import argparse
from dataclasses import dataclass, replace
from enum import Enum
import math


@dataclass(frozen=True)
class Target:
    vid: int = 0x35D8
    pid: int = 0x011C
    report_id: int = 0x4B
    unit: str = "synthetic-unit-1"
    interface: str = "synthetic-eq-1"


TARGET = Target()
CONFIRMATION = "MOCK PK -1"


@dataclass(frozen=True)
class Band:
    hz: int
    q256: int
    gain256: int
    kind: str
    words: tuple[int, ...]


@dataclass(frozen=True)
class State:
    selection: int
    gain03: int
    bands: tuple[Band, ...]

    def fields(self):
        values = {"selection": self.selection, "gain03": self.gain03}
        for index, band in enumerate(self.bands):
            for name in ("hz", "q256", "gain256", "kind"):
                values[f"band[{index}].{name}"] = getattr(band, name)
            for word, value in enumerate(band.words):
                values[f"band[{index}].word[{word}]"] = value
        return values


def synthetic_pk(hz, gain_db):
    """Generate synthetic fixture words only. Never regenerate a device baseline."""
    q = 1.0
    w = 2 * math.pi * hz / 96000
    a = 10 ** (gain_db / 40)
    alpha = math.sin(w) / (2 * q)
    numerators = (1 + alpha*a, -2*math.cos(w), 1 - alpha*a,
                  2*math.cos(w), -(1 - alpha/a))
    words = tuple(round(x * (1 << 30) / (1 + alpha/a)) for x in numerators)
    return Band(hz, int(q * 256), gain_db * 256, "PK", words)


def synthetic_state():
    return State(4, 0, tuple(synthetic_pk(1000 * i, 0) for i in range(1, 9)))


def with_band(state, index, band):
    return replace(state, bands=state.bands[:index] + (band,) + state.bands[index+1:])


@dataclass(frozen=True)
class Preview:
    target: Target
    before: State
    intended: State
    band: int

    def describe(self):
        b = self.before.bands[self.band]
        return (
            f"EXP-001 A4 | 合成データ・メモリ内模擬\n"
            f"対象 {self.target.unit} / {self.target.interface} / "
            f"{self.target.vid:04X}:{self.target.pid:04X} / 既知の読出し Report ID 0x{self.target.report_id:02X}\n"
            f"模擬操作 1回 | band[{self.band}] {b.kind} {b.hz} Hz, Q={b.q256/256:g}, "
            f"gain {b.gain256/256:g} → {self.intended.bands[self.band].gain256/256:g} dB\n"
            "読戻しの比較対象は選択番号・全8バンドのメタデータと40整数・ゲイン03。\n"
            "公式変更時のレポート・順序・適用バンク・暗黙のFlash保存は未観測。"
            "実機では他バンドへの波及やCustom旧値の喪失があり得ます。"
        )


class Scenario(str, Enum):
    NORMAL = "normal"
    REJECTED = "rejected"
    PARTIAL = "partial"
    TIMEOUT_BEFORE = "timeout-before"
    TIMEOUT_AFTER = "timeout-after"
    DISCONNECT = "disconnect"
    UNEXPECTED = "unexpected"


class Match(str, Enum):
    BASELINE = "変更前と一致"
    INTENDED = "目的値と一致"
    PARTIAL = "変更前と目的値が混在（部分適用相当）"
    UNEXPECTED = "予定外の値または予定外の項目に差"
    UNKNOWN = "判別不能"


def classify(preview, target, observed):
    """Only classify what can be independently read from the intended mock unit."""
    if target != preview.target or observed is None:
        return Match.UNKNOWN
    before = preview.before.fields()
    intended = preview.intended.fields()
    actual = observed.fields()
    if before.keys() != actual.keys() or actual.keys() != intended.keys():
        return Match.UNKNOWN
    if actual == before:
        return Match.BASELINE
    if actual == intended:
        return Match.INTENDED
    if all(actual[key] in (before[key], intended[key]) for key in actual):
        return Match.PARTIAL
    return Match.UNEXPECTED


class MockTrial:
    """One explicitly previewed attempt. Subsequent operations are reads only."""

    def __init__(self, targets=(TARGET,)):
        self.targets = targets
        self.state = synthetic_state()
        self.connected = True
        self.attempts = 0
        self.pending = None

    def preview(self, band=0):
        self.pending = None
        if self.attempts or not self.connected or self.targets != (TARGET,) or self.state is None:
            raise ValueError("対象、接続、または試行回数が条件外です。")
        if type(band) is not int or not 0 <= band < 8:
            raise ValueError("対象バンドが範囲外です。")
        before = self.state.bands[band]
        if before != synthetic_pk(1000 * (band + 1), 0):
            raise ValueError("合成試験で定義した既存PKだけを指定できます。")
        intended = with_band(self.state, band, synthetic_pk(before.hz, -1))
        self.pending = Preview(TARGET, self.state, intended, band)
        return self.pending

    def simulate_once(self, preview, confirmation, scenario):
        if (self.attempts or preview is None or preview is not self.pending
                or not self.connected or self.targets != (preview.target,)
                or self.state != preview.before or confirmation != CONFIRMATION):
            self.pending = None
            raise ValueError("模擬試行を拒否しました。")
        scenario = Scenario(scenario)
        self.pending = None
        self.attempts += 1
        if scenario == Scenario.REJECTED:
            return "変更拒否"
        if scenario == Scenario.TIMEOUT_BEFORE:
            return "応答なし"
        if scenario == Scenario.PARTIAL:
            # A synthetic counterexample: metadata changes, filter words don't.
            band = self.state.bands[preview.band]
            self.state = with_band(self.state, preview.band, replace(band, gain256=-256))
            return "応答あり"
        self.state = preview.intended
        if scenario == Scenario.TIMEOUT_AFTER:
            return "応答なし"
        if scenario == Scenario.DISCONNECT:
            self.connected = False
            return "通信中に切断"
        if scenario == Scenario.UNEXPECTED:
            self.state = replace(self.state, gain03=self.state.gain03 + 1)
        return "応答あり"

    def readback(self, preview):
        target = self.targets[0] if self.connected and len(self.targets) == 1 else None
        return classify(preview, target, self.state)

    def reconnect(self, target, independently_observed_state):
        # State supplied by the fixture on reconnection, never a recovery write.
        self.pending = None
        self.targets = (target,)
        self.state = independently_observed_state
        self.connected = True


def main(argv=None):
    p = argparse.ArgumentParser(description="EXP-001 A4 模擬端末。既定はプレビュー。")
    p.add_argument("--simulate", choices=[s.value for s in Scenario],
                   help="選んだシナリオを確認入力後にメモリ内で1回試行")
    p.add_argument("--band", type=int, choices=range(8), default=0,
                   help="合成モデルのバンド番号（0〜7）")
    p.add_argument("--reconnect", choices=("baseline", "retained", "other-device"),
                   help="再接続先で独立に読み取れたと仮定する合成状態")
    args = p.parse_args(argv)
    if args.reconnect and not args.simulate:
        p.error("--reconnect は --simulate の試行後に使用します。")
    trial = MockTrial()
    preview = trial.preview(args.band)
    print(preview.describe(), flush=True)
    if args.simulate is None:
        print("dry-run 終了。模擬変更は0回。")
        return 0
    try:
        phrase = input(f"模擬 {args.simulate} を1回実行するには {CONFIRMATION} と入力 > ")
    except EOFError:
        phrase = ""
    if phrase != CONFIRMATION:
        print("中止。模擬変更は0回。")
        return 1
    reply = trial.simulate_once(preview, phrase, args.simulate)
    print(f"模擬通信結果 {reply} | 直後の再読 {trial.readback(preview).value}")
    if args.reconnect:
        target = replace(TARGET, unit="synthetic-unit-2") if args.reconnect == "other-device" else TARGET
        state = preview.before if args.reconnect == "baseline" else trial.state
        trial.reconnect(target, state)
        print(f"模擬再接続後の再読 {trial.readback(preview).value}")
    print(f"模擬操作の試行 {trial.attempts} 回。再生への反映・未取得領域は未観測。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
