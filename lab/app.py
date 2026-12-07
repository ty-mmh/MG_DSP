"""Windows desktop entry point. Only the explicit Play action opens a stream."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from threading import Event
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import engine
from .analysis_panel import AnalysisPanel
from .output import Output, devices
from .session import Session
from .transport import Transport


ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "marigold-original-hardware.json"
BASELINE_SHA = "0657faee6de8ca3bfa17f8c44e5c2ce69eff2ba5b318b66d22ab7a207cd59946"
DATA = ROOT / ".lab-data"
WORK = ROOT / "Marigold-DSP-Experiment-Windows-v1.1.0"


def clock_text(seconds):
    minutes, seconds = divmod(max(0, seconds), 60)
    return f"{int(minutes):02d}:{seconds:05.2f}"


def prepare(path, profile, expected_sha, cancel, fixed_common_db=None):
    before = path.stat()
    with path.open("rb") as source:
        digest = hashlib.sha256()
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            if cancel.is_set():
                raise InterruptedError("準備を取り消しました。")
            digest.update(chunk)
        digest = digest.hexdigest()
    if expected_sha and digest != expected_sha.lower():
        raise ValueError("音源の SHA-256 がセッションの記録と異なります。")
    track = engine.prepare_track(path, profile, cancel, fixed_common_db=fixed_common_db)
    try:
        if fixed_common_db is not None:
            track.metadata["host_original_sha256"] = hashlib.sha256(track.audio["original"]).hexdigest()
        after = path.stat()
        if (before.st_size, before.st_mtime_ns, before.st_ino) != (after.st_size, after.st_mtime_ns, after.st_ino):
            raise ValueError("準備中に音源が変更されました。もう一度開いてください。")
    except (OSError, ValueError):
        track.close()
        raise
    return track, digest


def read_profile(path, *, historical_baseline=False):
    profile = engine.load_profile(path, DATA / "profiles")
    if historical_baseline and profile.sha256 != BASELINE_SHA:
        raise ValueError("初回取得の SHA-256 がプロトコル資料と一致しません。")
    if path.parent.resolve() == (DATA / "profiles").resolve() and path.stem != profile.sha256:
        raise ValueError("保存済み診断の SHA-256 がファイル名と一致しません。")
    return profile


def startup_profile_path():
    selection = DATA / "active-profile.sha256"
    if selection.is_file():
        digest = selection.read_text(encoding="ascii").strip()
        if not re.fullmatch("[a-f0-9]{64}", digest):
            raise ValueError("前回選択した診断の識別子が破損しています。")
        return DATA / "profiles" / (digest + ".json")
    return BASELINE if BASELINE.is_file() else None


def remember_profile(profile):
    # load_profile already archived the original bytes under this digest.
    with tempfile.NamedTemporaryFile(dir=DATA, delete=False) as temp:
        name = Path(temp.name)
    try:
        name.write_text(profile.sha256, encoding="ascii")
        os.replace(name, DATA / "active-profile.sha256")
    finally:
        name.unlink(missing_ok=True)


class Player:
    def __init__(self, root):
        self.root = root
        self.track = self.transport = self.output = self.profile = None
        self.track_path = self.track_sha = None
        self.profile_path = None
        self.diag_process = None
        self.executor = ThreadPoolExecutor(max_workers=1)
        self.pending = self.restore_state = None
        self.cancel = Event()
        self.session = Session()
        self.session_path = None
        self.dirty = False
        self.exp002 = None
        self.dragging = False
        self.device_map = {}
        self.modes = {"original": "A   Original", "flat": "B   Flat"}
        self.mode = tk.StringVar(value="original")
        self.volume = tk.DoubleVar(value=-24)
        self.volume_label = tk.StringVar(value="−24.0 dB")
        self.status = tk.StringVar(value="ローカルの FLAC または WAV を開いてください。")
        self.track_label = tk.StringVar(value="音源を選択")
        self.format_label = tk.StringVar(value="処理 96,000 Hz  ·  WASAPI 共有")
        self.time_label = tk.StringVar(value="00:00.00  /  00:00.00")
        self.device_name = tk.StringVar()
        self.start_s = tk.StringVar(value="0.000")
        self.end_s = tk.StringVar(value="0.000")
        self.loop = tk.BooleanVar(value=False)
        self.note_scope = tk.StringVar(value="区間")
        self.attach_analysis = tk.BooleanVar(value=False)
        self.profile_label = tk.StringVar()
        self._build()
        self.initial_prefs = self.analysis.snapshot_preferences()
        self.refresh_devices()
        try:
            path = startup_profile_path()
            if path is not None:
                self.profile = read_profile(path, historical_baseline=(path == BASELINE))
                self.profile_path = DATA / "profiles" / (self.profile.sha256 + ".json")
                self._draw_profile()
            else:
                self.status.set("「診断 JSON を取り込む」で手元の単体診断を選択してください。")
        except (OSError, ValueError) as exc:
            self.status.set(f"診断を開けません。別の単体診断を選択してください。 {exc}")
        if self.profile is None:
            self.profile_label.set("プロファイル未選択")
            self.book.select(2)
        self.root.protocol("WM_DELETE_WINDOW", self.close)
        self.tick_id = self.root.after(75, self.tick)

    def _build(self):
        root = self.root
        root.title("Audio Laboratory Player")
        root.geometry("1170x820")
        root.minsize(860, 660)
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure(".", font=("Yu Gothic UI", 10))
        style.configure("Title.TLabel", font=("Segoe UI Semibold", 20))
        style.configure("Track.TLabel", font=("Yu Gothic UI", 13, "bold"))
        style.configure("Play.TButton", foreground="#ffffff", background="#216652")
        style.map("Play.TButton", background=[("active", "#327f69")])
        style.configure("TNotebook.Tab", padding=(13, 5))
        bar = tk.Menu(root)
        file_menu = tk.Menu(bar, tearoff=False)
        for name, command in (("音源を開く…", self.open_audio), ("診断 JSON を取り込む…", self.open_profile),
                              ("セッションを開く…", self.open_session), ("セッションを保存…", self.save_session)):
            file_menu.add_command(label=name, command=command)
        bar.add_cascade(label="ファイル", menu=file_menu)
        diag = tk.Menu(bar, tearoff=False)
        diag.add_command(label="Work 読み取り専用診断を開く", command=self.open_diagnostics)
        bar.add_cascade(label="診断", menu=diag)
        root.config(menu=bar)

        shell = ttk.Frame(root, padding=(16, 9))
        shell.pack(fill="both", expand=True)
        head = ttk.Frame(shell)
        head.pack(fill="x")
        ttk.Label(head, text="Audio Laboratory Player", style="Title.TLabel").pack(side="left")
        for label, cmd in (("セッションを保存", self.save_session), ("音源を開く", self.open_audio)):
            ttk.Button(head, text=label, command=cmd).pack(side="right", padx=3)
        ttk.Separator(shell).pack(fill="x", pady=6)
        ttk.Label(shell, textvariable=self.track_label, style="Track.TLabel").pack(anchor="w")
        ttk.Label(shell, textvariable=self.format_label, wraplength=1060).pack(anchor="w")
        row = ttk.Frame(shell)
        row.pack(fill="x", pady=3)
        ttk.Label(row, text="出力先").pack(side="left")
        self.sinks = ttk.Combobox(row, textvariable=self.device_name, state="readonly", width=49)
        self.sinks.pack(side="left", padx=7)
        self.sinks.bind("<<ComboboxSelected>>", self.change_device)
        ttk.Button(row, text="再検索", command=self.refresh_devices).pack(side="left")
        ttk.Label(row, textvariable=self.time_label, font=("Consolas", 12)).pack(side="right")
        self.seekbar = ttk.Scale(shell, from_=0, to=1)
        self.seekbar.pack(fill="x", pady=3)
        self.seekbar.bind("<ButtonPress-1>", lambda e: setattr(self, "dragging", True))
        self.seekbar.bind("<ButtonRelease-1>", self.seek_release)
        self.seekbar.bind("<KeyRelease>", self.seek_release)
        row = ttk.Frame(shell)
        row.pack(fill="x")
        for label, cmd, button_style in (("再生", self.play, "Play.TButton"), ("一時停止", self.pause, "TButton"),
                                         ("停止", self.stop, "TButton")):
            ttk.Button(row, text=label, width=8, command=cmd, style=button_style).pack(side="left", padx=(0, 4))
        self.mode_buttons = []
        for mode, label in self.modes.items():
            button = ttk.Radiobutton(row, text=label, value=mode, variable=self.mode, command=self.set_mode)
            button.pack(side="left", padx=5)
            self.mode_buttons.append(button)
        ttk.Label(row, textvariable=self.volume_label, width=9).pack(side="right")
        gain = ttk.Scale(row, from_=-80, to=0, variable=self.volume, length=120, command=self.change_volume)
        gain.pack(side="right", padx=5)
        gain.bind("<ButtonRelease-1>", lambda e: self.log("volume"))
        gain.bind("<KeyRelease>", lambda e: self.log("volume"))
        self.volume_slider = gain
        ttk.Label(row, text="試聴音量").pack(side="right")
        ttk.Label(shell, text="Flat はホストの逆補正です。採取した8段が実機で有効な場合に、その応答を理論上相殺します。").pack(anchor="w", pady=(4, 0))

        row = ttk.Frame(shell)
        row.pack(fill="x", pady=5)
        for label, field in (("開始", self.start_s), ("終了", self.end_s)):
            ttk.Label(row, text=label + " 秒").pack(side="left", padx=(0, 3))
            entry = ttk.Entry(row, textvariable=field, width=11)
            entry.pack(side="left")
            entry.bind("<Return>", lambda e: self.update_loop())
            entry.bind("<FocusOut>", lambda e: self.update_loop() if self.loop.get() else None)
            ttk.Button(row, text="現在位置", width=8, command=lambda v=field: self.mark(v)).pack(side="left", padx=(1, 8))
        ttk.Checkbutton(row, text="区間ループ", variable=self.loop, command=self.update_loop).pack(side="left")
        ttk.Button(row, text="区間を記録", command=self.add_region).pack(side="left", padx=7)

        self.book = ttk.Notebook(shell)
        self.book.pack(fill="both", expand=True)
        listening = ttk.Frame(self.book, padding=10)
        self.book.add(listening, text="聴感ノート")
        row = ttk.Frame(listening)
        row.pack(fill="x")
        ttk.Label(row, text="聴感メモ", style="Track.TLabel").pack(side="left")
        ttk.Checkbutton(row, text="直近の分析条件を添付", variable=self.attach_analysis).pack(side="left", padx=10)
        for label in ("区間", "再生位置"):
            ttk.Radiobutton(row, text=label, variable=self.note_scope, value=label).pack(side="right")
        self.note_text = tk.Text(listening, height=3, wrap="word", font=("Yu Gothic UI", 11), padx=8, pady=6)
        self.note_text.pack(fill="x", pady=4)
        ttk.Button(listening, text="現在の条件でメモを記録", command=self.add_note).pack(anchor="e")
        self.entries = ttk.Treeview(listening, columns=("kind", "time", "mode", "text"), show="headings", height=5)
        for key, label, width in (("kind", "種類", 65), ("time", "位置 / 区間", 160), ("mode", "比較", 95), ("text", "記録", 500)):
            self.entries.heading(key, text=label)
            self.entries.column(key, width=width, stretch=(key == "text"))
        self.entries.pack(fill="both", expand=True, pady=(8, 2))
        self.entries.bind("<Double-1>", self.recall_entry)
        ttk.Label(listening, text="記録をダブルクリックすると内容と収録条件を確認し、同じ音源の位置・区間を呼び出せます。").pack(anchor="w")
        self.analysis = AnalysisPanel(self.book, lambda: self.track, self.position, self.region, self.set_region,
                                      lambda: self.transport.volume_db if self.transport else self.volume.get())
        self.book.add(self.analysis, text="信号分析")
        profile_tab = ttk.Frame(self.book, padding=10)
        self.book.add(profile_tab, text="DSP プロファイル")
        row = ttk.Frame(profile_tab)
        row.pack(fill="x")
        ttk.Button(row, text="診断 JSON を取り込む", command=self.open_profile).pack(side="left")
        ttk.Button(row, text="応答を表示", command=self.show_response).pack(side="left", padx=5)
        ttk.Label(row, textvariable=self.profile_label).pack(side="left", padx=5)
        self.profile_text = tk.Text(profile_tab, wrap="none", font=("Consolas", 10))
        self.profile_text.pack(fill="both", expand=True, pady=6)
        ttk.Label(shell, textvariable=self.status, wraplength=1050).pack(anchor="w", pady=(5, 0))

    def refresh_devices(self):
        self.pause()
        try:
            found = devices()
            previous = self.device_map.get(self.device_name.get())
            self.device_map = {f"{d.index}  ·  {d.name}": d for d in found}
            self.sinks.configure(values=list(self.device_map))
            if previous is None:
                selected = next((name for name in self.device_map if "marigold" in name.lower()), "")
            else:
                selected = next((name for name, dev in self.device_map.items()
                                 if (previous.endpoint_id and previous.endpoint_id == dev.endpoint_id)
                                 or dev == previous), "")
            self.device_name.set(selected)
            self.show_format()
            if not found:
                self.status.set("WASAPI 出力先がありません。音源の解析は利用できます。")
        except Exception as exc:
            self.device_map.clear()
            self.sinks.configure(values=[])
            self.device_name.set("")
            self.status.set(str(exc))

    def change_device(self, event=None):
        self.pause()
        self.log("device")
        self.show_format()

    def region(self):
        start, end = float(self.start_s.get()), float(self.end_s.get())
        if self.track is None or not 0 <= start < end <= self.track.duration + 1e-8:
            raise ValueError("開始・終了を音源の範囲内で指定してください。")
        return start, end

    def set_region(self, start, end):
        self.start_s.set(f"{start:.9f}".rstrip("0").rstrip(".") or "0")
        self.end_s.set(f"{end:.9f}".rstrip("0").rstrip(".") or "0")
        if self.loop.get():
            self.update_loop()

    def mark(self, field):
        field.set(f"{self.position():.6f}")
        if self.loop.get():
            self.update_loop()

    def update_loop(self):
        if self.transport:
            try:
                self.transport.set_loop(self.region() if self.loop.get() else None, playing=self.output is not None)
                self.log("loop")
            except ValueError as exc:
                self.transport.set_loop(None)
                self.loop.set(False)
                self.status.set(str(exc))

    def position(self):
        if self.output:
            try:
                return self.output.position()
            except Exception:
                pass
        return self.transport.frame / self.track.rate if self.transport else 0.0

    def seek_release(self, event=None):
        self.dragging = False
        if self.transport:
            self.seek(self.seekbar.get())

    def seek(self, seconds):
        playing = self.output is not None
        self.pause(log=False)
        self.transport.seek(seconds)
        self.log("seek")
        if playing:
            self.play()

    def set_mode(self):
        if self.transport:
            self.transport.set_mode(self.mode.get())
            self.log("switch")

    def change_volume(self, value):
        db = round(float(value), 1)
        self.volume_label.set(f"{db:.1f} dB")
        if self.transport:
            self.transport.set_volume(db)

    def play(self):
        if self.output or not self.transport or self.pending:
            return
        device = self.device_map.get(self.device_name.get())
        if self.exp002 and (not device or device.endpoint_id != self.exp002["endpoint_id"]
                            or self.mode.get() != "original" or self.transport.volume_db != self.exp002["volume_db"]):
            self.status.set("EXP-002 に記録した出力先・Host Original・音量を確認してください。")
            return
        if device is None:
            self.status.set("再生する WASAPI 出力先を選択してください。")
            return
        if self.transport.frame >= self.track.frames:
            self.transport.seek(0)
        self.transport.attack = 0
        self.transport.mix = float(self.mode.get() == "flat")
        self.transport.level = 10 ** (self.transport.volume_db / 20)
        sink = Output(self.transport, device)
        try:
            sink.start()
            self.output = sink
            self.show_format()
            self.log("play")
            self.status.set("再生中")
        except Exception as exc:
            sink.close()
            self.status.set(f"出力を開始できません。{exc}")

    def pause(self, log=True):
        if not self.output:
            return
        pos = self.position()
        if log:
            self.session.event("pause", pos, self.conditions())
            self.dirty = True
        self.output.close()
        self.output = None
        self.transport.seek(pos)
        self.show_format()
        self.status.set("一時停止")

    def stop(self):
        self.pause(log=False)
        if self.transport:
            self.transport.seek(0)
            self.log("stop")
            self.status.set("停止")

    def open_audio(self):
        if self.exp002:
            self.status.set("別の音源は「セッションを開く」から切り替えてください。")
            return
        if self.pending:
            return
        if self.profile is None:
            self.open_profile()
            if self.profile is None:
                return
        name = filedialog.askopenfilename(title="ローカル音源", filetypes=[("Audio", "*.flac *.wav *.m4a"), ("All", "*.*")])
        if name:
            self.begin_load(Path(name), self.profile_path)

    def open_profile(self):
        if self.exp002:
            self.status.set("この試聴条件には読戻し原本が紐付いています。別の条件はセッションから開いてください。")
            return
        if self.pending:
            return
        name = filedialog.askopenfilename(title="Marigold 単体診断", filetypes=[("Diagnostic JSON", "*.json")])
        if name:
            self.begin_load(self.track_path, Path(name))

    def begin_load(self, path, profile_path, state=None, journal=None):
        self.pause()
        if profile_path is None:
            self.status.set("先に手元の単体診断 JSON を取り込んでください。")
            return
        try:
            trial = (state or {}).get("exp002")
            if trial:
                from .study_profile import load_profile
                profile = load_profile(profile_path, trial, state["profile_sha256"])
            else:
                profile = read_profile(profile_path)
            if state and state.get("profile_sha256") and profile.sha256 != state["profile_sha256"].lower():
                raise ValueError("診断の SHA-256 がセッションと異なります。")
        except Exception as exc:
            self.status.set(f"診断を開けません。{exc}")
            return
        if not path:
            try:
                remember_profile(profile)
            except OSError as exc:
                self.status.set(f"プロファイル選択を保存できません。 {exc}")
                return
            self.profile = profile
            self.profile_path = DATA / "profiles" / (profile.sha256 + ".json")
            self._draw_profile()
            self.status.set("診断を取り込みました。「音源を開く」から楽曲を選択してください。")
            self.book.select(0)
            return
        self.restore_state = (state, journal, path, profile, profile_path)
        self.cancel.clear()
        self.pending = self.executor.submit(prepare, path, profile, state.get("track_sha256") if state else None,
                                            self.cancel, trial["common_db"] if trial else None)
        self.status.set("音源と A/B の全サンプルを準備・検査しています…")

    def finish_load(self):
        future, self.pending = self.pending, None
        state, journal, path, profile, profile_path = self.restore_state
        self.restore_state = None
        try:
            track, digest = future.result()
        except Exception as exc:
            self.status.set(f"準備できません。{exc}")
            return
        if state and (state["end"] > track.duration + 1e-8 or state["position"] > track.duration + 1e-8):
            track.close()
            self.status.set("セッションの復元位置が音源の長さを超えています。")
            return
        if state and state["loop"] and round(state["end"] * track.rate) - round(state["start"] * track.rate) < 2 * round(.005 * track.rate):
            track.close()
            self.status.set("セッションのループが 10 ms より短いため復元できません。")
            return
        trial = (state or {}).get("exp002")
        if trial:
            from .study_profile import verify_prepared
            try:
                verify_prepared(journal[0], state, track)
            except ValueError as exc:
                track.close()
                self.status.set(str(exc))
                return
        if not trial and (self.profile is None or profile.sha256 != self.profile.sha256):
            try:
                remember_profile(profile)
            except OSError as exc:
                track.close()
                self.status.set(f"プロファイル選択を保存できません。 {exc}")
                return
        self.analysis.release_track()
        if self.track:
            self.track.close()
        self.track, self.profile = track, profile
        self.exp002 = trial
        for control in [*self.mode_buttons, self.volume_slider]:
            control.state(["disabled" if trial else "!disabled"])
        self.profile_path = profile_path if trial else DATA / "profiles" / (profile.sha256 + ".json")
        self.track_path, self.track_sha = path, digest
        self.transport = Transport(track)
        self.loop.set(False)
        self.mode.set(state["mode"].lower() if state else "original")
        self.volume.set(state["volume_db"] if state else -24)
        self.transport.set_mode(self.mode.get())
        self.change_volume(self.volume.get())
        self.transport.level = 10 ** (self.transport.volume_db / 20)
        self.seekbar.configure(to=track.duration)
        if journal:
            self.session, self.session_path = journal
            self.dirty = False
        if state:
            self.set_region(state["start"], state["end"])
            if state.get("device_id"):
                selected = next((key for key,d in self.device_map.items() if d.endpoint_id == state["device_id"]), "")
            else:
                matches = [key for key,d in self.device_map.items() if d.name == state["device"]]
                selected = matches[0] if len(matches) == 1 else ""
            self.device_name.set(selected)
            self.loop.set(state["loop"])
            if state["loop"]:
                self.transport.set_loop(self.region())
            self.transport.seek(state["position"])
            self.analysis.restore_preferences(state.get("analysis_settings", self.initial_prefs))
            self.book.select(1 if state["analysis_visible"] else 0)
        else:
            self.set_region(0, min(10, track.duration))
        self.track_label.set(f"{path.name}   ·   EXP-002 {trial['condition']} / Host Original"
                             f"   ·   読戻し時点 {profile.report['capturedAt']}" if trial else path.name)
        self.show_format()
        self._draw_profile()
        self.refresh_entries()
        self.analysis.refresh()
        if trial:
            self.status.set(f"EXP-002 {trial['condition']}  ·  Host Original・共通ゲインと音量を固定  ·  停止中")
        else:
            self.status.set("準備完了  ·  再生は停止中")

    def show_format(self):
        if self.track:
            t = self.track
            device = self.device_map.get(self.device_name.get())
            target = ("共有ミックス " + device.mix_format if device and device.mix_format else
                      f"出力先既定 {device.default_rate:g} Hz" if device else "出力先未選択")
            api = ("WASAPI " + (self.output.current_format or f"{self.output.stream.samplerate:g} Hz / float32")
                   if self.output else "WASAPI 要求 96000 Hz / float32")
            self.format_label.set(f"音源 {t.source_rate:,} Hz / {t.metadata.get('bit_depth') or '不明'} bit / "
                                  f"{t.channels} ch   →   DSP 96,000 Hz   →   {api}   ·   "
                                  f"{target}   ·   共通 {t.common_db:.2f} dB")

    def conditions(self):
        device = self.output.device if self.output else self.device_map.get(self.device_name.get())
        return {"track": str(self.track_path), "track_sha256": self.track_sha, "profile_sha256": self.profile.sha256,
                "mode": self.mode.get().capitalize(), "device": asdict(device) if device else None,
                "api": "WASAPI shared, auto_convert", "source_rate": self.track.source_rate,
                "processing_rate": self.track.rate, "stream_rate": self.output.stream.samplerate if self.output else None,
                "wasapi_current_format": self.output.current_format if self.output else None,
                "stream_dtype": "float32", "channels": self.track.channels, "common_db": self.track.common_db,
                "volume_db": self.transport.volume_db, "individual_gain_db": {"Original": 0, "Flat": 0},
                "resampler": self.track.metadata["resampler"], "source_bits": self.track.metadata["bit_depth"],
                "loop_seconds": ([f / self.track.rate for f in self.transport.loop] if self.transport.loop else None),
                "crossfade_ms": 25, "loop_edge_ms": 5, "playing": self.output is not None,
                **({"exp002": self.exp002, "host_original_sha256": self.track.metadata["host_original_sha256"]}
                   if self.exp002 else {})}

    def log(self, action):
        if self.track:
            self.session.event(action, self.position(), self.conditions())
            self.dirty = True

    def add_note(self):
        if not self.track:
            self.status.set("先に音源を開いてください。")
            return
        try:
            text = self.note_text.get("1.0", "end-1c")
            start, end = self.region() if self.note_scope.get() == "区間" else (self.position(), None)
            analysis = self.analysis.selection_reference() if self.attach_analysis.get() else None
            self.session.note(text, start, end, self.conditions(), analysis=analysis)
            self.note_text.delete("1.0", "end")
            self.dirty = True
            self.refresh_entries()
            self.status.set("聴感メモを記録しました。")
        except ValueError as exc:
            self.status.set(str(exc))

    def add_region(self):
        if self.track:
            try:
                self.session.region(*self.region(), self.conditions())
                self.dirty = True
                self.refresh_entries()
                self.status.set("区間を記録しました。")
            except ValueError as exc:
                self.status.set(str(exc))

    def refresh_entries(self):
        self.entries.delete(*self.entries.get_children())
        for kind, items, label in (("r", self.session.regions, "区間"), ("n", self.session.notes, "メモ")):
            for i, item in enumerate(items):
                bounds = clock_text(item["start"])
                if item.get("end") is not None:
                    bounds += " – " + clock_text(item["end"])
                self.entries.insert("", "end", iid=f"{kind}{i}", values=(label, bounds, item["conditions"].get("mode"), item.get("text", "")))

    def recall_entry(self, event=None):
        row = self.entries.focus()
        if not row:
            return
        item = (self.session.regions if row[0] == "r" else self.session.notes)[int(row[1:])]
        if self.track and item["conditions"].get("track_sha256") == self.track_sha:
            self.pause()
            if item.get("end") is not None and item["end"] > item["start"]:
                self.set_region(item["start"], item["end"])
            elif self.loop.get() and not self.region()[0] <= item["start"] < self.region()[1]:
                self.loop.set(False)
                self.update_loop()
            self.seek(item["start"])
        messagebox.showinfo("観測記録", json.dumps(item, indent=2, ensure_ascii=False))

    def state(self):
        start, end = self.region()
        device = self.device_map.get(self.device_name.get())
        return {"track": str(self.track_path), "track_sha256": self.track_sha, "profile": str(self.profile_path),
                "profile_sha256": self.profile.sha256, "device": device.name if device else None,
                "device_id": self.exp002["endpoint_id"] if self.exp002 else (device.endpoint_id if device else None),
                "position": self.position(), "start": start, "end": end, "volume_db": self.transport.volume_db,
                "mode": self.mode.get().capitalize(), "loop": self.loop.get(), "analysis_visible": self.book.index("current") == 1,
                "analysis_settings": self.analysis.snapshot_preferences(),
                **({"exp002": self.exp002} if self.exp002 else {})}

    def save_session(self):
        if not self.track or self.pending:
            return False
        DATA.mkdir(exist_ok=True)
        target = filedialog.asksaveasfilename(defaultextension=".json", initialdir=self.session_path.parent if self.session_path else DATA,
                                              initialfile=self.session_path.name if self.session_path else "listening-session.json",
                                              filetypes=[("Experiment JSON", "*.json")])
        if not target:
            return False
        try:
            self.session.save(target, self.state())
            self.session_path = Path(target)
            self.dirty = False
            self.status.set(f"セッションを保存しました。 {target}")
            return True
        except (OSError, ValueError) as exc:
            self.status.set(str(exc))
            return False

    def permit_replace(self):
        if not self.dirty:
            return True
        result = messagebox.askyesnocancel("実験セッション", "現在のセッションへの変更を保存しますか？")
        return self.save_session() if result else result is False

    def open_session(self):
        if self.pending:
            return
        name = filedialog.askopenfilename(title="実験セッションを開く", filetypes=[("Experiment JSON", "*.json")])
        if not name or not self.permit_replace():
            return
        try:
            journal, state = Session.load(name)
            path, profile = Path(state["track"]), Path(state["profile"])
            archived = DATA / "profiles" / f"{(state.get('profile_sha256') or '').lower()}.json"
            if not state.get("exp002") and archived.is_file():
                profile = archived
            elif not profile.is_file():
                located = filedialog.askopenfilename(title="記録した診断 JSON を指定", filetypes=[("Diagnostic JSON", "*.json")])
                if not located:
                    return
                profile = Path(located)
            if not path.is_file():
                located = filedialog.askopenfilename(title=f"記録した音源を指定 · {path.name}")
                if not located:
                    return
                path = Path(located)
            self.begin_load(path, profile, state, (journal, Path(name)))
        except (OSError, ValueError, TypeError) as exc:
            self.status.set(f"セッションを開けません。{exc}")

    def open_diagnostics(self):
        if self.diag_process and self.diag_process.poll() is None:
            self.status.set("Work 診断は起動中です。ブラウザーで 127.0.0.1:8767 を開いてください。")
            return
        self.diag_process = subprocess.Popen([sys.executable, str(WORK / "serve.py")], cwd=WORK,
                                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.status.set("Work 診断を起動しました。取得した単体診断 JSON を DSP タブから取り込めます。")

    def _draw_profile(self):
        p = self.profile
        report, inspection = p.report, p.inspection
        self.profile_label.set(f"Marigold  ·  {report['capturedAt']}  ·  Q2.30 × 40")
        rows = [
            f"VID 35D8  PID 011C  Report 4B    選択番号 {report['eq']['slot']}    03 読み値 {report['eq']['preampDb']:g} dB",
            f"SHA-256   {p.sha256}", "",
            "Band     Hz       Q    Gain dB        b0          b1          b2          -a1         -a2",
        ]
        for i, (b, words) in enumerate(zip(report["eq"]["bands"], p.words), 1):
            rows.append(f"{i:>3}  {b['frequencyHz']:>6} {b['q']:>7.3f} {b['gainDb']:>8.3f}   " +
                        " ".join(f"{w:>11}" for w in words))
        rows.extend(["", f"最大極半径 {inspection['max_pole_radius']:.9f}     最大零点半径 {inspection['max_zero_radius']:.9f}",
                     f"最大利得  正方向 {inspection['forward_max_db']:+.3f} dB   逆方向 {inspection['inverse_max_db']:+.3f} dB",
                     f"正逆の合成誤差  周波数領域 {inspection['max_complex_composite_error']:.2e}   インパルス {inspection['max_impulse_composite_error']:.2e}",
                     "モデルは採取した8段のみ。03 の読み値は記録し、演算に加算しません。"])
        if self.track:
            rows.append("減衰前サンプルピーク  " + "   ".join(f"{k} {v:.5f}" for k, v in self.track.metadata["unattenuated_peaks"].items()))
        self.profile_text.configure(state="normal")
        self.profile_text.delete("1.0", "end")
        self.profile_text.insert("1.0", "\n".join(rows))
        self.profile_text.configure(state="disabled")

    def show_response(self):
        if not self.profile:
            return
        from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk
        from matplotlib.figure import Figure
        import numpy as np
        r = self.profile.inspection
        window = tk.Toplevel(self.root)
        window.title("Marigold · 96 kHz filter response")
        fig = Figure(figsize=(9, 6), layout="constrained")
        amplitude, phase, impulse, roots = fig.subplots(2, 2).flat
        for key, label in (("forward", "Forward"), ("inverse", "Inverse")):
            for ax, suffix in ((amplitude, "_db"), (phase, "_phase_rad")):
                ax.semilogx(r["response_hz"][1:], r[key + suffix][1:], label=label)
            impulse.plot(np.arange(256) * 1000 / engine.RATE, r["impulse_first_256"][key], label=label)
        amplitude.set(xlabel="Frequency (Hz)", ylabel="Gain (dB)")
        phase.set(xlabel="Frequency (Hz)", ylabel="Phase (rad)")
        impulse.set(xlabel="Time (ms)", ylabel="Impulse response")
        angle = np.linspace(0, 2*np.pi, 200)
        roots.plot(np.cos(angle), np.sin(angle), color="0.7")
        for key, marker in (("poles", "x"), ("zeros", "o")):
            z = np.array([v for band in r["roots"] for v in band[key]])
            roots.scatter(z[:, 0], z[:, 1], marker=marker, label=key)
        roots.set(xlabel="Real", ylabel="Imaginary", aspect="equal")
        for ax in (amplitude, phase, impulse, roots):
            ax.grid(alpha=.2)
            ax.legend()
        canvas = FigureCanvasTkAgg(fig, master=window)
        canvas.get_tk_widget().pack(fill="both", expand=True)
        NavigationToolbar2Tk(canvas, window)
        canvas.draw()

    def tick(self):
        if self.pending and self.pending.done():
            self.finish_load()
        if self.output:
            try:
                done = self.output.finished()
            except Exception as exc:
                self.output.error, done = str(exc), True
            if done:
                reason = self.output.error
                self.pause(log=False)
                self.show_format()
                if reason:
                    self.log("output-error: " + reason)
                else:
                    self.transport.seek(self.track.duration)
                self.status.set(reason or "再生終了")
        if self.track:
            pos = self.position()
            self.time_label.set(f"{clock_text(pos)}  /  {clock_text(self.track.duration)}")
            if not self.dragging:
                self.seekbar.set(pos)
        self.tick_id = self.root.after(75, self.tick)

    def close(self):
        self.pause(log=False)
        if not self.permit_replace():
            return
        self.root.after_cancel(self.tick_id)
        self.cancel.set()
        self.analysis.close()
        self.executor.shutdown(wait=True, cancel_futures=True)
        if self.pending and not self.pending.cancelled() and self.pending.exception() is None:
            self.pending.result()[0].close()
        if self.track:
            self.track.close()
        if self.diag_process and self.diag_process.poll() is None:
            self.diag_process.terminate()
        self.root.destroy()


def main():
    root = tk.Tk()
    Player(root)
    root.mainloop()
