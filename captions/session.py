"""Bounded in-memory capture and one worker-owned Moonshine stream per run."""

from collections import deque
from dataclasses import dataclass
from pathlib import Path
from threading import Condition
from time import perf_counter_ns

import numpy as np

from .wasapi import CaptureError, open_capture


MODEL = Path(r'D:\AI\models\Moonshine\download.moonshine.ai\model\medium-streaming-en\quantized_26_11_02')
QUEUE_LIMIT = 20
SIGNAL_THRESHOLD = 0.002
SIGNAL_HOLD_NS = 400_000_000
NANOSECONDS = 1_000_000_000


@dataclass(frozen=True)
class Status:
    """User-visible capture phase and bounded queue diagnostics."""

    phase: str
    detail: str = ''
    pending: int = 0
    oldest_ms: float = 0
    gap: bool = False


@dataclass(frozen=True)
class TextUpdate:
    """Append-only confirmed lines and the full current provisional area."""

    confirmed: tuple[str, ...]
    provisional: str
    arrived_ns: int | None
    event_ns: int
    audio_end_s: float


class _Buffer:
    """One callback producer and one consumer. The first gap seals the queue."""

    def __init__(self, stop):
        self.stop = stop
        self.blocks = deque()
        self.ready = Condition()
        self.failure = ''

    def fail(self, reason):
        with self.ready:
            if not self.failure:
                self.failure = reason
            self.ready.notify()

    def offer(self, data, arrived):
        with self.ready:
            if self.stop.is_set() or self.failure:
                return False
            if len(self.blocks) == QUEUE_LIMIT:
                self.failure = 'Очередь переполнена.'
                self.ready.notify()
                return False
            self.blocks.append((data, arrived))
            self.ready.notify()
            return True

    def take(self, wait=0):
        with self.ready:
            if not self.blocks and not self.failure and not self.stop.is_set() and wait:
                self.ready.wait(wait)
            return self.blocks.popleft() if self.blocks else None

    def backlog(self):
        with self.ready:
            age = (perf_counter_ns() - self.blocks[0][1]) / 1_000_000 if self.blocks else 0
            return len(self.blocks), age


class _Moonshine:
    """Bridge the SDK's line events to a stable confirmed area and a live draft."""

    def __init__(self, model, publish):
        self.stream = model.create_stream()
        self.publish = publish
        self.confirmed = set()
        self.drafts = {}
        self.new_lines = []
        self.provisional = ''
        self.arrived = None
        self.audio_end_s = 0.0
        self.event_ns = 0
        self.error = None
        self.stream.add_listener(self.event)

    def record(self, line, complete=False):
        key = line.line_id
        text = line.text.strip()
        if key in self.confirmed:
            return
        if complete or line.is_complete:
            self.drafts.pop(key, None)
            self.confirmed.add(key)
            if text:
                self.new_lines.append(text)
        else:
            self.drafts[key] = (line.start_time, text)

    def event(self, event):
        if hasattr(event, 'error'):
            self.error = event.error
        else:
            self.record(event.line)
            self.event_ns = perf_counter_ns()

    def _publish(self):
        provisional = ' '.join(text for _, text in sorted(self.drafts.values()) if text)
        if self.new_lines or provisional != self.provisional:
            self.publish(TextUpdate(tuple(self.new_lines), provisional, self.arrived,
                                    self.event_ns or perf_counter_ns(), self.audio_end_s))
            self.provisional = provisional
            self.new_lines.clear()

    def feed(self, samples, rate, arrived):
        self.arrived = arrived
        self.audio_end_s += len(samples) / rate
        self.stream.add_audio(samples.tolist(), rate)
        if self.error:
            raise RuntimeError(self.error)
        self._publish()

    def finish(self):
        self.arrived = None  # Stop-triggered events are measured from the stop request.
        result = self.stream.stop()
        if result is None or self.error:
            raise RuntimeError(self.error or 'Moonshine не вернула итоговый текст.')
        for line in result.lines:
            self.record(line, complete=True)
        self.drafts.clear()
        self.event_ns = perf_counter_ns()
        self._publish()


def mono_pcm(data, channels):
    """Convert signed 16-bit interleaved PCM to normalized mono float32."""
    frames = np.frombuffer(data, dtype='<i2').reshape(-1, channels)
    return frames.mean(axis=1, dtype=np.float32) / np.float32(32768)


def run_session(output, weights, stop, status, publish, *, source=open_capture, observe_block=None):
    """Open a local model and capture on the calling worker until stopped.

    status and publish must support worker calls. The source context closes before
    draining the previously accepted queue. The optional test observer receives
    each processed mono block in memory, with monotonic arrival and dequeue times.
    """
    from moonshine_voice import Transcriber
    from moonshine_voice.moonshine_api import ModelArch

    if not weights.is_dir():
        raise FileNotFoundError(f'Папка модели недоступна: {weights}')
    queue = _Buffer(stop)
    latest_signal = 0
    previous_status = None
    last_notice = 0

    def consume(block):
        nonlocal latest_signal
        pcm, arrived = block
        taken = perf_counter_ns()
        samples = mono_pcm(pcm, output.channels)
        if np.max(np.abs(samples), initial=0) >= SIGNAL_THRESHOLD:
            latest_signal = arrived
        if observe_block is not None:
            observe_block(samples, arrived, taken)
        engine.feed(samples, output.rate, arrived)

    status(Status('loading'))
    model = Transcriber(weights, ModelArch.MEDIUM_STREAMING, update_interval=0.25,
                        options={'ort_providers': 'CPU', 'return_audio_data': 'false'})
    try:
        if stop.is_set():
            status(Status('stopped'))
            return
        engine = _Moonshine(model, publish)
        try:
            engine.stream.start()
            try:
                with source(output, queue.offer, queue.fail) as capture:
                    status(Status('waiting'))
                    while not stop.is_set() and not queue.failure:
                        if not capture.is_active():
                            if not stop.is_set() and not queue.failure:
                                queue.fail('Поток выбранного выхода прерван Windows.')
                            break
                        block = queue.take(wait=0.10)
                        if block is not None:
                            consume(block)
                        now = perf_counter_ns()
                        phase = 'listening' if now - latest_signal < SIGNAL_HOLD_NS else 'waiting'
                        if phase != previous_status or now - last_notice >= 250_000_000:
                            pending, age = queue.backlog()
                            status(Status(phase, pending=pending, oldest_ms=age))
                            previous_status, last_notice = phase, now
            except (CaptureError, OSError) as error:
                queue.fail(str(error))
            status(Status('finishing', queue.failure, *queue.backlog(), gap=bool(queue.failure)))
            while (block := queue.take()) is not None:
                consume(block)
            engine.finish()
        finally:
            engine.stream.close()
    finally:
        model.close()
    status(Status('lost' if queue.failure else 'stopped', queue.failure, gap=bool(queue.failure)))
