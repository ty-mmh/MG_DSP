"""Explicitly selected Windows WASAPI shared output; no default-device fallback."""

from collections import deque
import ctypes
from dataclasses import dataclass
from functools import lru_cache
import os
import struct
import time

import sounddevice as sd


@dataclass(frozen=True)
class Device:
    index: int
    name: str
    default_rate: float
    channels: int
    endpoint_id: str | None = None
    mix_format: str | None = None


# The application's control thread owns all streams and all enumeration.
_open_outputs = set()


@lru_cache(maxsize=1)
def _wasapi_library():
    if os.name != "nt":
        return None
    try:
        return ctypes.CDLL(sd._libname)
    except (AttributeError, OSError):
        return None


def _wave_format(index=None, stream=None):
    library = _wasapi_library()
    if library is None:
        return None
    raw = ctypes.create_string_buffer(40)  # sizeof(WAVEFORMATEXTENSIBLE)
    try:
        if stream is not None:
            address = int(sd._ffi.cast("uintptr_t", stream._ptr))
            size = library.PaWasapi_GetDeviceCurrentFormat(ctypes.c_void_p(address), raw, len(raw), 1)
        else:
            size = library.PaWasapi_GetDeviceMixFormat(raw, len(raw), index)
    except (AttributeError, OSError):
        return None
    if size < 16:
        return None
    tag, channels, rate, _, _, bits = struct.unpack_from("<HHIIHH", raw)
    valid = bits
    if tag == 0xfffe and size >= 40:
        tag = struct.unpack_from("<I", raw, 24)[0]
        valid = struct.unpack_from("<H", raw, 18)[0] or bits
    kind = {1: "PCM", 3: "float"}.get(tag, f"tag 0x{tag:x}")
    detail = f" ({valid} valid)" if valid != bits else ""
    return f"{rate} Hz / {kind}{bits}{detail} / {channels} ch"


def _endpoint_pointer(index):
    library = _wasapi_library()
    if library is None:
        return None
    device = ctypes.c_void_p()
    try:
        if library.PaWasapi_GetIMMDevice(index, ctypes.byref(device)) < 0 or not device.value:
            return None
    except (AttributeError, OSError):
        return None
    return device


def _endpoint_id(index):
    device = _endpoint_pointer(index)
    if device is None:
        return None
    # PortAudio retains ownership of IMMDevice. GetId is slot 5 after
    # IUnknown (3), Activate and OpenPropertyStore. Only free the GetId string.
    vtable = ctypes.cast(device, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    get_id = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(vtable[5])
    result = ctypes.c_void_p()
    if get_id(device, ctypes.byref(result)) < 0 or not result.value:
        return None
    try:
        return ctypes.wstring_at(result)
    finally:
        ctypes.windll.ole32.CoTaskMemFree(result)


def _endpoint_active(index):
    device = _endpoint_pointer(index)
    if device is None:
        return None
    vtable = ctypes.cast(device, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    get_state = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32))(vtable[6])
    state = ctypes.c_uint32()
    return get_state(device, ctypes.byref(state)) >= 0 and state.value == 1  # DEVICE_STATE_ACTIVE


def _enumerated_outputs():
    hostapis = sd.query_hostapis()
    return [Device(i, d["name"], d["default_samplerate"], d["max_output_channels"], _endpoint_id(i), _wave_format(i))
            for i, d in enumerate(sd.query_devices())
            if d["max_output_channels"] and "WASAPI" in hostapis[d["hostapi"]]["name"]]


def devices():
    """Re-enumerate after hotplug. The UI closes its stream before refresh."""
    if _open_outputs:
        raise RuntimeError("出力デバイスの更新前に再生を停止してください。")
    # Most desktop PortAudio builds do not enable its dynamic WASAPI list.
    # Its documented fallback is to reinitialize PortAudio on the same thread.
    if sd._initialized:
        sd._terminate()
    sd._initialize()
    return _enumerated_outputs()


class Output:
    def __init__(self, transport, device):
        self.transport = transport
        self.device = device
        self.stream = None
        self.error = None
        self.eof = False
        self.started_at = time.monotonic()
        self.last_callback = self.started_at
        self.timeline = deque(maxlen=128)
        self.start_frame = transport.frame
        self.current_format = None
        self._last_position = self.start_frame / transport.rate
        self._endpoint_check = 0.0

    def start(self):
        t = self.transport
        if self.stream is not None:
            raise RuntimeError("出力ストリームはすでに開いています。")
        if self.device not in _enumerated_outputs():
            raise ValueError("選択したWASAPI出力を確認できません。デバイス一覧を更新してください。")
        if _endpoint_active(self.device.index) is False:
            raise ValueError("選択したWASAPI出力が切断されています。")
        settings = sd.WasapiSettings(exclusive=False, auto_convert=True)
        sd.check_output_settings(device=self.device.index, samplerate=t.rate, channels=t.track.channels,
                                 dtype="float32", extra_settings=settings)
        self.stream = sd.OutputStream(device=self.device.index, samplerate=t.rate, channels=t.track.channels,
                                      dtype="float32", blocksize=960, latency="high", extra_settings=settings,
                                      callback=self._callback, clip_off=True, dither_off=True)
        try:
            _open_outputs.add(self)
            self.current_format = _wave_format(stream=self.stream)
            self.last_callback = time.monotonic()
            self.stream.start()
        except Exception:
            self.close()
            raise

    def _callback(self, out, frames, timing, status):
        try:
            if status.output_underflow and self.timeline:
                self.error = "出力アンダーランが発生したため試聴を停止しました。"
            if self.error:
                raise ValueError(self.error)
            spans = self.transport.render(out)
            self.last_callback = time.monotonic()
            rate = self.transport.rate
            for offset, start, count in spans:
                self.timeline.append((timing.outputBufferDacTime + offset / rate, start, count))
            reached_end = sum(count for _, _, count in spans) < frames or (
                self.transport.loop is None and self.transport.frame >= self.transport.track.frames)
        except Exception as exc:
            self.error = str(exc)
            out.fill(0)
            raise sd.CallbackAbort from exc
        if reached_end:
            self.eof = True
            raise sd.CallbackStop

    def position(self):
        rate = self.transport.rate
        if self.stream is not None:
            try:
                now = self.stream.time
            except sd.PortAudioError as exc:
                self.error = f"出力クロックを取得できません。{exc}"
                return self._last_position
            for dac, frame, count in reversed(self.timeline.copy()):
                if now >= dac:
                    self._last_position = (frame + min(count, int((now - dac) * rate))) / rate
                    break
        return self._last_position

    def finished(self):
        if self.error or self.stream is None:
            return True
        try:
            active = self.stream.active
            latency = self.stream.latency
        except sd.PortAudioError as exc:
            self.error = f"出力先への接続を確認できません。{exc}"
            return True
        if not active:
            if not self.eof:
                self.error = "出力ストリームが中断されました。デバイスを確認してください。"
            else:
                self._last_position = self.transport.track.frames / self.transport.rate
                self.timeline.clear()
            return True
        now = time.monotonic()
        if now >= self._endpoint_check:
            self._endpoint_check = now + 0.25
            if _endpoint_active(self.device.index) is False:
                self.error = "選択したWASAPI出力が切断されました。"
                return True
        if now - self.last_callback > max(2.0, latency * 4):
            self.error = "出力応答が途絶えました。デバイスを確認してください。"
            return True
        return False

    def close(self):
        if self.stream is not None:
            try:
                self.stream.abort(ignore_errors=True)
            finally:
                try:
                    self.stream.close(ignore_errors=True)
                finally:
                    self.stream = None
                    _open_outputs.discard(self)
