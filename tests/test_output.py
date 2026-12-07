from types import SimpleNamespace
import unittest
from unittest.mock import Mock, PropertyMock, patch

import numpy as np
import sounddevice as sd

from lab import output
from lab.transport import Transport


class OutputTests(unittest.TestCase):
    def setUp(self):
        self.device = output.Device(7, "Marigold", 48000, 2, "test-id", "48000 Hz / float32 / 2 ch")
        signal = np.full((1920, 2), 0.125, dtype="float32")
        self.track = SimpleNamespace(frames=1920, rate=96000, channels=2,
                                     audio={"original": signal, "flat": signal})
        self.sink = output.Output(Transport(self.track), self.device)
        self.addCleanup(self.sink.close)
        self.stream = Mock(active=True, time=1.0, latency=0.02)
        self.enterContext(patch("lab.output._enumerated_outputs", return_value=[self.device]))
        self.active = self.enterContext(patch("lab.output._endpoint_active", return_value=True))
        self.enterContext(patch("lab.output._wave_format", return_value="96000 Hz / float32 / 2 ch"))
        self.check = self.enterContext(patch("lab.output.sd.check_output_settings"))
        self.open = self.enterContext(patch("lab.output.sd.OutputStream", return_value=self.stream))
        self.update = self.enterContext(patch("lab.output.sd._terminate"))
        self.initialize = self.enterContext(patch("lab.output.sd._initialize"))
        self.time = SimpleNamespace(outputBufferDacTime=1.1)
        self.status = SimpleNamespace(output_underflow=False)

    def test_explicit_wasapi_selection_and_stale_identity(self):
        with patch("lab.output._enumerated_outputs", return_value=[output.Device(7, "Marigold", 48000, 2, "other-id")]):
            with self.assertRaises(ValueError):
                self.sink.start()
        self.open.assert_not_called()
        self.sink.start()
        self.assertEqual(self.open.call_args.kwargs["device"], 7)
        self.assertEqual(self.open.call_args.kwargs["samplerate"], 96000)
        self.assertEqual(self.open.call_args.kwargs["dtype"], "float32")
        self.assertEqual(self.sink.current_format, "96000 Hz / float32 / 2 ch")
        with self.assertRaises(RuntimeError):
            output.devices()
        self.update.assert_not_called()
        self.sink.close()
        self.assertEqual(output.devices(), [self.device])
        self.update.assert_called_once()
        self.initialize.assert_called_once()

    def test_dac_time_and_safe_eof_without_replay(self):
        self.sink.start()
        block = np.empty((960, 2), dtype=np.float32)
        self.sink._callback(block, len(block), self.time, self.status)
        self.assertEqual(self.sink.position(), 0.0)
        self.stream.time = 1.105
        self.assertAlmostEqual(self.sink.position(), 0.005, delta=1/96000)
        self.time.outputBufferDacTime = 1.11
        with self.assertRaises(sd.CallbackStop):
            self.sink._callback(block, len(block), self.time, self.status)
        self.assertTrue(self.sink.eof)
        self.assertTrue(np.all(block[-1] == 0))
        self.stream.active = False
        self.assertTrue(self.sink.finished())
        self.assertIsNone(self.sink.error)
        self.assertEqual(self.sink.position(), 1920 / 96000)

    def test_partial_last_block_zero_filled(self):
        self.sink.transport.seek(1500 / 96000)
        out = np.ones((960, 2), dtype=np.float32)
        with self.assertRaises(sd.CallbackStop):
            self.sink._callback(out, len(out), self.time, self.status)
        self.assertTrue(np.all(out[420:] == 0))

    def test_render_failure_and_underflow_always_mute_the_block(self):
        out = np.ones((960, 2), dtype=np.float32)
        self.sink._callback(out, len(out), self.time, self.status)
        with patch.object(self.sink.transport, "render", side_effect=ValueError("数値異常")):
            with self.assertRaises(sd.CallbackAbort):
                self.sink._callback(out, len(out), self.time, self.status)
        self.assertTrue(np.all(out == 0))
        self.assertEqual(self.sink.error, "数値異常")
        self.status.output_underflow = True
        out.fill(1)
        with self.assertRaises(sd.CallbackAbort):
            self.sink._callback(out, len(out), self.time, self.status)
        self.assertTrue(np.all(out == 0))
        self.assertIn("アンダーラン", self.sink.error)

    def test_invalidation_stall_and_stream_query_error(self):
        self.sink.start()
        self.active.return_value = False
        self.assertTrue(self.sink.finished())
        self.assertIn("切断", self.sink.error)
        self.sink.error = None
        self.active.return_value = True
        self.sink.last_callback -= 10
        self.assertTrue(self.sink.finished())
        self.assertIn("応答", self.sink.error)
        self.sink.error = None
        type(self.stream).active = PropertyMock(side_effect=sd.PortAudioError("invalidated"))
        self.assertTrue(self.sink.finished())
        self.assertIn("invalidated", self.sink.error)

    def test_inactive_before_end_and_start_failure(self):
        self.stream.start.side_effect = sd.PortAudioError("device unavailable")
        with self.assertRaises(sd.PortAudioError):
            self.sink.start()
        self.assertIsNone(self.sink.stream)
        self.assertNotIn(self.sink, output._open_outputs)
        self.stream.start.side_effect = None
        self.sink.start()
        self.stream.active = False
        self.assertTrue(self.sink.finished())
        self.assertIn("中断", self.sink.error)


class TimingProbeTests(unittest.TestCase):
    def test_native_buffer_stays_silent_when_renderer_raises(self):
        from tools.check_playback_timing import muted_stream

        rows = []
        native = np.ones((64, 2), dtype=np.float32)
        state = SimpleNamespace(transport=SimpleNamespace(frame=0))
        capture = Mock()
        guarded = muted_stream(capture, SimpleNamespace(index=7), state, rows, None)

        def failure(scratch, frames, timing, status):
            self.assertFalse(np.shares_memory(native, scratch))
            scratch.fill(.5)
            raise sd.CallbackAbort

        options = dict(device=7, channels=2, blocksize=64, callback=failure)
        with self.assertRaises(ValueError):
            guarded(**{**options, "device": 12})
        capture.assert_not_called()
        guarded(**options)
        with self.assertRaises(sd.CallbackAbort):
            capture.call_args.kwargs["callback"](native, len(native), SimpleNamespace(
                outputBufferDacTime=1.01, currentTime=1.0), SimpleNamespace(output_underflow=False))
        self.assertFalse(native.any())
        self.assertFalse(rows[0][6])
        self.assertEqual(rows[0][7], .5)
