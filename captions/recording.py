"""Encode captured PCM to MP3 independently of the recognition stream."""

from __future__ import annotations

import os
import subprocess
import tempfile
from collections import deque
from collections.abc import Callable
from pathlib import Path
from threading import Condition, Event, Thread
from time import monotonic
from typing import BinaryIO


_FFMPEG = Path("C:/ffmpeg/bin/ffmpeg.exe")
_QUEUE_BLOCKS = 20
_ENCODER_TIMEOUT = 5.0
_POLL_INTERVAL = 0.05
_KILL_TIMEOUT = 2.0
_TIMEOUT_ERROR = "Запись остановлена: FFmpeg не отвечает. Проверьте скорость диска и повторите попытку."
_ENCODER_ERROR = "Ошибка FFmpeg. Проверьте наличие libmp3lame и свободное место на диске."


class _RecordingError(Exception):
    """An actionable error to display in the recording UI."""


class Recording:
    """One recording of interleaved, signed little-endian 16-bit PCM.

    Rate is in Hz and channels is the original channel count. Start once, then
    offer immutable capture blocks until stop. The short state lock orders
    offer against stop. The recorder drains accepted blocks on a normal stop.
    The worker calls done once after finalization with an empty string for
    success or an error for display. An explicit ffmpeg overrides discovery.
    """

    def __init__(
        self,
        path: Path,
        rate: int,
        channels: int,
        done: Callable[[str], None],
        *,
        ffmpeg: str | Path | None = None,
    ) -> None:
        self._path = path.absolute()
        self._rate = rate
        self._channels = channels
        self._done = done
        self._ffmpeg = ffmpeg
        self._blocks: deque[bytes] = deque()
        self._state = Condition()
        self._started = False
        self._stop_at: float | None = None
        self._write_at: float | None = None
        self._failure = ""
        self._input_closed = Event()
        self._wrote_audio = False

    def start(self) -> None:
        """Launch the worker once. FFmpeg startup and file I/O happen there."""
        with self._state:
            if self._started:
                return
            self._started = True
        Thread(target=self._run, name="mp3-recorder", daemon=True).start()

    def offer(self, data: bytes) -> None:
        """Submit an immutable PCM block without waiting for queue space or I/O."""
        with self._state:
            if not data or not self._started or self._stop_at is not None or self._failure:
                return
            if len(self._blocks) >= _QUEUE_BLOCKS:
                self._failure = "Очередь записи переполнена. Выберите более быстрый диск и повторите запись."
            else:
                self._blocks.append(data)
            self._state.notify()

    def stop(self) -> None:
        """Seal the queue and request finalization without waiting for the worker."""
        with self._state:
            if self._stop_at is None:
                self._stop_at = monotonic()
                self._state.notify()

    def _start_encoder(self, path: Path) -> subprocess.Popen[bytes]:
        """Feed original PCM parameters and give FFmpeg a private output path."""
        ffmpeg = self._ffmpeg
        if ffmpeg is None:
            ffmpeg = _FFMPEG if _FFMPEG.is_file() else "ffmpeg"
        command = [
            str(ffmpeg), "-hide_banner", "-loglevel", "error", "-nostdin", "-xerror",
            "-f", "s16le", "-ar", str(self._rate), "-ac", str(self._channels),
            "-i", "pipe:0", "-c:a", "libmp3lame", "-q:a", "2", "-f", "mp3", "-y", str(path),
        ]
        try:
            return subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                bufsize=0,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except FileNotFoundError as error:
            raise _RecordingError("FFmpeg не найден. Укажите путь к ffmpeg.exe или добавьте его в PATH.") from error
        except OSError as error:
            raise _RecordingError("Не удалось запустить FFmpeg. Проверьте путь к ffmpeg.exe и права запуска.") from error

    def _write_pcm(self, stream: BinaryIO) -> None:
        """Own the pipe so a blocked write cannot stall the supervising worker."""
        try:
            with stream:
                while True:
                    with self._state:
                        self._state.wait_for(
                            lambda: self._blocks or self._stop_at is not None or self._failure
                        )
                        if self._failure or not self._blocks:
                            break
                        block = self._blocks.popleft()
                        self._write_at = monotonic()

                    remaining = memoryview(block)
                    while remaining:
                        written = stream.write(remaining)
                        if not written:
                            raise OSError("FFmpeg stdin write made no progress")
                        remaining = remaining[written:]
                    self._wrote_audio = True
                    with self._state:
                        self._write_at = None
        except OSError:
            with self._state:
                if not self._failure:
                    self._failure = _ENCODER_ERROR
        finally:
            self._input_closed.set()

    def _wait_for_encoder(self, process: subprocess.Popen[bytes]) -> None:
        """Watch pipe writes and finalization without blocking on either."""
        while True:
            with self._state:
                failure, write_at, stop_at = self._failure, self._write_at, self._stop_at
            if failure:
                raise _RecordingError(failure)
            returncode = process.poll()
            if returncode is not None:
                with self._state:
                    if self._failure:
                        raise _RecordingError(self._failure)
                    if returncode != 0 or self._stop_at is None:
                        raise _RecordingError(_ENCODER_ERROR)
                    if self._input_closed.is_set():
                        return
            now = monotonic()
            write_expired = write_at is not None and now - write_at >= _ENCODER_TIMEOUT
            stop_expired = stop_at is not None and now - stop_at >= _ENCODER_TIMEOUT
            if write_expired or stop_expired:
                raise _RecordingError(_TIMEOUT_ERROR)
            # Once the pipe is closed, the process may still be writing MP3 data.
            if self._input_closed.wait(_POLL_INTERVAL):
                try:
                    process.wait(timeout=_POLL_INTERVAL)
                except subprocess.TimeoutExpired:
                    pass

    def _run(self) -> None:
        """Publish only an encoded, closed MP3 and clean up unpublished output."""
        temp_path = None
        process = None
        writer = None
        error = "Не удалось завершить запись MP3. Повторите попытку и проверьте доступность диска."
        try:
            if self._rate <= 0 or self._channels <= 0:
                raise _RecordingError("Неверная частота или число каналов. Проверьте настройки звукового выхода.")
            fd, name = tempfile.mkstemp(prefix=".captions-", suffix=".mp3", dir=self._path.parent)
            temp_path = Path(name)
            os.close(fd)
            process = self._start_encoder(temp_path)
            assert process.stdin is not None
            pipe_writer = Thread(target=self._write_pcm, args=(process.stdin,), name="mp3-pipe", daemon=True)
            pipe_writer.start()
            writer = pipe_writer
            self._wait_for_encoder(process)
            if not self._wrote_audio:
                raise _RecordingError("В запись не поступил звук. Включите воспроизведение и попробуйте снова.")
            with temp_path.open("rb") as encoded:
                header = encoded.read(3)
                mp3_header = len(header) == 3 and header[0] == 0xFF and header[1] & 0xE0 == 0xE0
                if header != b"ID3" and not mp3_header:
                    raise _RecordingError("FFmpeg не создал MP3. Проверьте наличие libmp3lame и повторите запись.")
            os.replace(temp_path, self._path)
            error = ""
        except _RecordingError as exc:
            error = str(exc)
        except OSError as exc:
            error = "Не удалось сохранить MP3. Проверьте папку, доступ к файлу и свободное место на диске."
            if exc.strerror:
                error += f" ({exc.strerror})"
        finally:
            with self._state:
                if self._stop_at is None:
                    self._stop_at = monotonic()
                self._failure = error
                self._blocks.clear()
                self._state.notify()
            if process is not None:
                try:
                    if process.poll() is None:
                        process.kill()
                        process.wait(timeout=_KILL_TIMEOUT)
                    if writer is None and process.stdin is not None:
                        process.stdin.close()
                except (OSError, subprocess.TimeoutExpired):
                    pass
            if writer is not None:
                writer.join(timeout=_KILL_TIMEOUT)
            if temp_path is not None and error:
                try:
                    temp_path.unlink(missing_ok=True)
                except OSError:
                    pass
            self._done(error)
