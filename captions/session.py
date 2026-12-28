"""Bounded in-memory capture and one worker-owned Moonshine stream per run."""

from collections import deque
from dataclasses import dataclass
from pathlib import Path
from threading import Condition
from time import perf_counter_ns

import numpy as np

from .wasapi import CaptureError, open_capture
from .stabilizer import LineView, Observation, Settings, Stabilizer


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
    blocks: int = 0
    wait_total_ms: float = 0
    wait_max_ms: float = 0


@dataclass(frozen=True)
class TextUpdate:
    """Line changes for Qt. Timing identifies the producing pass or timer."""

    confirmed: tuple[str, ...]
    provisional: str
    arrived_ns: int | None
    event_ns: int
    audio_end_s: float
    lines: tuple[LineView, ...] = ()
    removed: tuple[int, ...] = ()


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
    """Collect SDK callbacks by pass and publish the shared transcript projection."""

    def __init__(self, model, publish, settings=Settings(final_only=True)):
        self.stream = model.create_stream()
        self.publish = publish
        self.state = Stabilizer(settings)
        self.observations = []
        self.arrived = None
        self.audio_end_s = 0.0
        self.error = None
        self.stream.add_listener(self.event)

    def event(self, event):
        if hasattr(event, 'error'):
            self.error = event.error
        else:
            line = event.line
            self.observations.append(Observation(line.line_id, line.start_time, line.text, bool(line.is_complete)))

    def _publish(self, lines, now, removed=()):
        if lines or removed:
            confirmed = tuple(line.top for line in lines if line.final and line.top)
            provisional = ' '.join(line.tail for line in self.state.lines if line.tail)
            self.publish(TextUpdate(confirmed, provisional, self.arrived, now, self.audio_end_s, lines, removed))

    def tick(self, now):
        self._publish(self.state.tick(now), now)

    def discard(self):
        self._publish((), perf_counter_ns(), self.state.discard_active())

    def feed(self, samples, rate, arrived, *, show_previews=True):
        self.arrived = arrived
        self.audio_end_s += len(samples) / rate
        self.stream.add_audio(samples.tolist(), rate)
        if self.error:
            raise RuntimeError(self.error)
        now = perf_counter_ns()
        observations = self.observations if show_previews else [item for item in self.observations if item.final]
        self._publish(self.state.observe(observations, self.audio_end_s, now), now)
        self.observations.clear()

    def finish(self, *, commit=True):
        self.arrived = None  # Stop-triggered events are measured from the stop request.
        result = self.stream.stop()
        if result is None or self.error:
            raise RuntimeError(self.error or 'Moonshine не вернула итоговый текст.')
        if commit:
            now = perf_counter_ns()
            final = [Observation(line.line_id, line.start_time, line.text, True) for line in result.lines]
            returned = {line.line_id for line in final}
            final.extend(item for item in self.observations if item.final and item.line_id not in returned)
            self._publish(self.state.observe(final, self.audio_end_s, now), now)
        self.observations.clear()
        self.discard()


def mono_pcm(data, channels):
    """Convert signed 16-bit interleaved PCM to normalized mono float32."""
    frames = np.frombuffer(data, dtype='<i2').reshape(-1, channels)
    return frames.mean(axis=1, dtype=np.float32) / np.float32(32768)


def run_session(output, weights, stop, status, publish, *, source=open_capture, observe_block=None,
                record_pcm=None, settings=Settings()):
    """Open a local model and capture on the calling worker until stopped.

    status and publish must support worker calls. The source context closes before
    draining the previously accepted queue. The optional test observer receives
    each processed mono block in memory, with monotonic arrival and dequeue times.
    record_pcm receives accepted raw blocks on the capture callback before downmix.
    It must be nonblocking and must not raise.
    """
    from moonshine_voice import Transcriber
    from moonshine_voice.moonshine_api import ModelArch

    if not weights.is_dir():
        raise FileNotFoundError(f'Папка модели недоступна: {weights}')
    queue = _Buffer(stop)
    latest_signal = 0
    previous_status = None
    last_notice = 0
    blocks = 0
    wait_total_ms = wait_max_ms = 0.0

    def submit(pcm, arrived):
        accepted = queue.offer(pcm, arrived)
        if accepted and record_pcm is not None:
            record_pcm(pcm, arrived)
        return accepted

    def notice(phase):
        pending, age = queue.backlog()
        status(Status(phase, queue.failure, pending, age, bool(queue.failure),
                      blocks, wait_total_ms, wait_max_ms))

    def consume(block):
        nonlocal latest_signal, blocks, wait_total_ms, wait_max_ms
        pcm, arrived = block
        taken = perf_counter_ns()
        wait = max(0, taken - arrived) / 1_000_000
        blocks += 1
        wait_total_ms += wait
        wait_max_ms = max(wait_max_ms, wait)
        samples = mono_pcm(pcm, output.channels)
        if np.max(np.abs(samples), initial=0) >= SIGNAL_THRESHOLD:
            latest_signal = arrived
        if observe_block is not None:
            observe_block(samples, arrived, taken)
        engine.feed(samples, output.rate, arrived, show_previews=not queue.failure)

    status(Status('loading'))
    model = Transcriber(weights, ModelArch.MEDIUM_STREAMING, update_interval=0.25,
                        options={'ort_providers': 'CPU', 'return_audio_data': 'false'})
    try:
        if stop.is_set():
            status(Status('stopped'))
            return
        engine = _Moonshine(model, publish, settings)
        try:
            engine.stream.start()
            try:
                with source(output, submit, queue.fail) as capture:
                    status(Status('waiting'))
                    while not stop.is_set() and not queue.failure:
                        if not capture.is_active():
                            if not stop.is_set() and not queue.failure:
                                queue.fail('Поток выбранного выхода прерван Windows.')
                            break
                        deadline = engine.state.deadline_ns
                        wait = 0.10 if deadline is None else min(0.10, max(0, deadline - perf_counter_ns()) / NANOSECONDS)
                        block = queue.take(wait=wait)
                        if not stop.is_set() and not queue.failure:
                            engine.tick(perf_counter_ns())
                        if block is not None:
                            consume(block)
                        now = perf_counter_ns()
                        phase = 'listening' if now - latest_signal < SIGNAL_HOLD_NS else 'waiting'
                        if phase != previous_status or now - last_notice >= 250_000_000:
                            notice(phase)
                            previous_status, last_notice = phase, now
            except (CaptureError, OSError) as error:
                queue.fail(str(error))
            notice('finishing')
            if queue.failure:
                engine.discard()
            while (block := queue.take()) is not None:
                consume(block)
            engine.finish(commit=not queue.failure)
        except Exception:
            engine.discard()
            notice('error')
            raise
        finally:
            engine.stream.close()
    finally:
        model.close()
    notice('lost' if queue.failure else 'stopped')
