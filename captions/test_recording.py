"""Focused regression checks for PCM delivery and MP3 publication."""

import math
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from queue import Queue
from threading import Event
from unittest.mock import patch

from captions import recording
from captions.recording import Recording


class RecordingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "звук сеанса.mp3"
        self.previous = b"previous recording"
        self.path.write_bytes(self.previous)
        self.outcomes = Queue()

    def assert_failed_safely(self, message):
        self.assertIn(message, self.outcomes.get(timeout=10))
        self.assertEqual(self.path.read_bytes(), self.previous)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
        self.assertTrue(self.outcomes.empty())

    def test_stop_drains_original_stereo_pcm_then_replaces_destination(self):
        preferred = Path("C:/ffmpeg/bin/ffmpeg.exe")
        ffmpeg = str(preferred) if preferred.is_file() else shutil.which("ffmpeg")
        if ffmpeg is None:
            self.skipTest("FFmpeg is not installed")
        rate = 48000
        block = b"".join(
            struct.pack("<hh", int(12000 * math.sin(2 * math.pi * 500 * i / rate)), 0)
            for i in range(rate // 10)
        )
        sink = Recording(self.path, rate, 2, self.outcomes.put, ffmpeg=ffmpeg)
        sink.start()
        for _ in range(5):
            sink.offer(block)
        self.assertEqual(self.path.read_bytes(), self.previous)
        sink.stop()
        for _ in range(5):
            sink.offer(block)
        self.assertEqual(self.outcomes.get(timeout=10), "")
        sink.stop()
        self.assertTrue(self.outcomes.empty())
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

        decoded = subprocess.run(
            [ffmpeg, "-v", "error", "-i", str(self.path), "-f", "s16le", "pipe:1"],
            capture_output=True, timeout=10, check=True,
        ).stdout
        self.assertEqual(len(decoded), rate // 2 * 2 * 2)
        left_peak, right_peak = map(
            max, zip(*((abs(left), abs(right)) for left, right in struct.iter_unpack("<hh", decoded)))
        )
        self.assertGreater(left_peak, 8000)
        self.assertLess(right_peak, 100)

    def test_missing_encoder_preserves_destination(self):
        sink = Recording(self.path, 48000, 2, self.outcomes.put, ffmpeg=self.path.parent / "missing.exe")
        sink.start()
        sink.stop()
        self.assert_failed_safely("FFmpeg не найден")

    def test_successful_exit_with_invalid_output_preserves_destination(self):
        def invalid_encoder(path):
            return self._child(
                "import pathlib, sys; sys.stdin.buffer.read(); pathlib.Path(sys.argv[1]).write_bytes(b'invalid')",
                str(path),
            )

        with patch.object(Recording, "_start_encoder", side_effect=invalid_encoder):
            sink = Recording(self.path, 48000, 2, self.outcomes.put)
            sink.start()
            sink.offer(b"\0" * 4096)
            sink.stop()
            self.assert_failed_safely("не создал MP3")

    def test_queue_overflow_aborts_only_recording(self):
        release_encoder = Event()

        def slow_encoder(_):
            release_encoder.wait(timeout=2)
            return self._child("import time; time.sleep(30)")

        with patch.object(recording, "_QUEUE_BLOCKS", 2), patch.object(
            Recording, "_start_encoder", side_effect=slow_encoder
        ):
            sink = Recording(self.path, 48000, 2, self.outcomes.put)
            sink.start()
            for _ in range(3):
                sink.offer(b"\0" * 4096)
            release_encoder.set()
            self.assert_failed_safely("Очередь записи переполнена")

    def test_stalled_pipe_aborts_without_waiting_for_stop(self):
        with patch.object(recording, "_ENCODER_TIMEOUT", 0.2), patch.object(
            Recording, "_start_encoder", side_effect=lambda _: self._child("import time; time.sleep(30)")
        ):
            sink = Recording(self.path, 48000, 2, self.outcomes.put)
            sink.start()
            # Exceeds pipe capacity, and this encoder never reads from it.
            sink.offer(b"\0" * 1024 * 1024)
            self.assert_failed_safely("FFmpeg не отвечает")

    @staticmethod
    def _child(script, *args):
        return subprocess.Popen(
            [sys.executable, "-I", "-B", "-c", script, *args],
            stdin=subprocess.PIPE,
            bufsize=0,
        )


if __name__ == "__main__":
    unittest.main()
