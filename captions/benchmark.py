"""Replay a named TASK_002 synthetic fixture, measuring the same caption window.

Only aggregate JSON and an explicitly requested window snapshot leave memory.
"""

import argparse
from bisect import bisect_left
from contextlib import contextmanager
from dataclasses import replace
from functools import partial
import json
from pathlib import Path
from queue import SimpleQueue
from tempfile import TemporaryDirectory
import subprocess
import sys
from threading import Event, Thread
from time import perf_counter_ns, sleep

import numpy as np
import psutil
import pyaudiowpatch as pa
from PySide6.QtCore import QSettings, QTimer
from PySide6.QtWidgets import QApplication

from .session import MODEL, NANOSECONDS
from .quickmt import DEFAULT_MODEL, QuickMT
from .wasapi import BLOCK_SECONDS, Output, available_outputs
from .window import CaptionWindow


ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / 'docs/reports/assets/asr_long_benchmark'
sys.path.insert(0, str(ROOT / 'experiments/asr_long_benchmark'))
from score import score, summarize_seconds
from word_latency import visibility, word_windows


class _DirectStream:
    def is_active(self):
        return True


class _Run:
    """Keep original audio, capture and transcript samples only in this test process."""

    def __init__(self, mode, output, speech, pause):
        self.mode, self.output, self.speech, self.pause = mode, output, speech, pause
        self.recorded = []
        self.blocks = []
        self.events = []
        self.lines = {}
        self.statuses = []
        self.cpu_samples = []
        self.upper_events = []
        self.mt_computed = []
        self.mt_rendered = []
        self.mt_unpainted = {}
        self.mt_errors = []
        self.mt_queue = []
        self.stop_sampler = Event()
        self.done = SimpleQueue()
        self.started_ns = None
        self.stop_ns = None
        self.closed_ns = None
        self.errors = []
        self.submit = None
        self.fail = None

    @contextmanager
    def direct_source(self, _output, submit, fail):
        self.submit, self.fail = submit, fail
        yield _DirectStream()

    def observe_block(self, samples, arrived, taken):
        self.blocks.append((len(samples), arrived, taken))
        if self.mode == 'loopback':
            self.recorded.append(samples)

    def widget(self, update, timestamp):
        for key in update.removed:
            self.lines.pop(key, None)
        for line in update.lines:
            self.lines[line.line_id] = line
        text = ' '.join(part for line in self.ordered_lines() for part in (line.top, line.tail) if part)
        self.events.append((text, update, timestamp))
        top = ' '.join(line.top for line in self.ordered_lines() if line.top)
        if not self.upper_events or self.upper_events[-1][0] != top:
            self.upper_events.append((top, timestamp))

    def translation_computed(self, result):
        if result.error:
            self.mt_errors.append(result.error)
        elif result.request is not None:
            self.mt_computed.append(result)

    def translation_rendered(self, result, now):
        request = result.request
        if request is None or result.error:
            return
        row = dict(key=request.key, english=request.english, russian=result.russian,
                   ready_ns=result.finished_ns, render_ns=now, paint_ns=None)
        self.mt_rendered.append(row)
        self.mt_unpainted[request.key] = row

    def translation_painted(self, window):
        if self.mt_unpainted:
            now = perf_counter_ns()
            current = {block.key: block.russian for block in window.translation.blocks}
            for key, row in self.mt_unpainted.items():
                if current.get(key) == row['russian']:
                    row['paint_ns'] = now
            self.mt_unpainted.clear()

    def translation_summary(self, window):
        blocks = window.translation.blocks if window.translation is not None else ()
        # Qt posts requests while processing a packet, before widget_updated.
        widget_times = [shown for _, _, shown in self.events]
        to_queue = []
        for reply in self.mt_computed:
            packet = bisect_left(widget_times, reply.queued_ns)
            if packet < len(self.events):
                delay = reply.queued_ns - self.events[packet][1].event_ns
                if delay >= 0:
                    to_queue.append(delay / NANOSECONDS)
        return dict(
            computed_replies=len(self.mt_computed), document_replies=len(self.mt_rendered),
            painted_replies=sum(r['paint_ns'] is not None for r in self.mt_rendered),
            event_to_queue_s=summarize_seconds(to_queue),
            compute_s=summarize_seconds([(r.finished_ns - r.started_ns) / NANOSECONDS for r in self.mt_computed]),
            queued_to_start_s=summarize_seconds([(r.started_ns - r.queued_ns) / NANOSECONDS for r in self.mt_computed]),
            reply_to_document_s=summarize_seconds([(r['render_ns'] - r['ready_ns']) / NANOSECONDS for r in self.mt_rendered]),
            document_to_paint_s=summarize_seconds([(r['paint_ns'] - r['render_ns']) / NANOSECONDS
                                                   for r in self.mt_rendered if r['paint_ns'] is not None]),
            max_pending=max((n for n, _, _ in self.mt_queue), default=0),
            max_pending_age_ms=max((age for _, _, age in self.mt_queue), default=0),
            unresolved_blocks=sum(block.state != 'ready' for block in blocks),
            final_blocks=[dict(key=block.key, english=block.english, russian=block.russian) for block in blocks],
            errors=self.mt_errors, rendered=self.mt_rendered,
        )

    def ordered_lines(self):
        return sorted(self.lines.values(), key=lambda line: (line.start_s, line.line_id))

    def observe_status(self, status):
        if not self.statuses or self.statuses[-1] != status.phase:
            self.statuses.append(status.phase)
        if status.gap or status.phase == 'error':
            if status.detail not in self.errors:
                self.errors.append(status.detail)

    def sample(self):
        process = psutil.Process()
        while not self.stop_sampler.is_set():
            cpu = process.cpu_times()
            self.cpu_samples.append((perf_counter_ns(), cpu.user + cpu.system, process.memory_info().rss))
            self.stop_sampler.wait(0.20)

    def replay(self):
        try:
            chunks = round(self.output.rate * BLOCK_SECONDS)
            tail = np.zeros(round(self.output.rate * 0.55), dtype='<i2')
            lead = np.zeros(round(self.output.rate * 0.35), dtype='<i2')
            audio = np.concatenate((lead, self.speech, tail))
            pause_at = round(self.output.rate * 3 / chunks) * chunks
            if self.mode == 'direct':
                origin = perf_counter_ns()
                self.started_ns = origin + round(len(lead) / self.output.rate * NANOSECONDS)
                for start in range(0, len(audio), chunks):
                    end = min(start + chunks, len(audio))
                    delay = (origin - perf_counter_ns()) / NANOSECONDS + end / self.output.rate
                    if delay > 0:
                        sleep(delay)
                    if not self.submit(audio[start:end].tobytes(), perf_counter_ns()):
                        break
            else:
                channels = self.output.playback_channels
                with pa.PyAudio() as pyaudio:
                    stream = pyaudio.open(output=True, output_device_index=self.output.index, format=pa.paInt16,
                                          channels=channels, rate=self.output.rate, frames_per_buffer=chunks)
                    try:
                        self.started_ns = perf_counter_ns() + round(len(lead) / self.output.rate * NANOSECONDS)
                        for start in range(0, len(audio), chunks):
                            if self.pause and start == pause_at:
                                stream.stop_stream()
                                sleep(2.0)
                                stream.start_stream()
                            block = np.repeat(audio[start:start + chunks, None], channels, axis=1)
                            stream.write(block.tobytes())
                        stream.stop_stream()
                    finally:
                        stream.close()
        except Exception as error:
            self.done.put(str(error))
        else:
            self.done.put(None)

    def results(self, reference, voice):
        final = ' '.join(line.top for line in self.ordered_lines() if line.final and line.top)
        word_events = []
        measured = self.cpu_samples
        cpu = None
        if len(measured) > 1:
            start, end = measured[0], measured[-1]
            cpu = 100 * (end[1] - start[1]) / ((end[0] - start[0]) / NANOSECONDS) / psutil.cpu_count()
        first = next((event for event in self.events if event[0]), None)
        alignment = None
        origin = self.started_ns
        if self.mode == 'loopback' and not self.pause:
            alignment = _align_capture(self.speech, self.recorded, self.blocks, self.output.rate)
            if alignment and alignment['validated']:
                origin = alignment['reference_start_ns']

        upper_metrics = None
        if voice in ('nastasia', 'ernesto') and origin and not self.errors and (self.mode == 'direct' or (
                alignment and alignment['validated'])) and self.events:
            raw = json.loads((ASSETS / f'{voice}.elevenlabs_alignment.json').read_text(encoding='utf-8'))
            windows = word_windows(' '.join(reference), raw['alignment'])
            for text, update, display in self.events:
                seconds = (display - origin) / NANOSECONDS
                audio_end = seconds if update.arrived_ns is None else (update.arrived_ns - origin) / NANOSECONDS
                word_events.append({'text': text, 'wall_s': seconds, 'audio_end_s': audio_end})
            word_metrics = visibility(windows, final, word_events)
            word_metrics.pop('matches')
            upper_metrics = visibility(windows, final, [{
                'text': text, 'wall_s': (shown - origin) / NANOSECONDS,
                'audio_end_s': (shown - origin) / NANOSECONDS,
            } for text, shown in self.upper_events])
        else:
            word_metrics = None

        return {'mode': self.mode, 'voice': voice, 'rate_hz': self.output.rate,
                'output_name': self.output.name, 'capture_channels': self.output.channels, 'errors': self.errors,
                'continuous': not self.errors and not self.pause and 'stopped' in self.statuses,
                'statuses': self.statuses, 'source_alignment': alignment,
                'wer': score(reference, final)['overall']['wer'] if not self.pause else None,
                'speech_start_basis': 'waveform alignment' if alignment and alignment['validated'] else
                ('direct PCM schedule' if self.mode == 'direct' else 'playback submission estimate'),
                'capture_to_engine_s': summarize_seconds([(u.event_ns - u.arrived_ns) / NANOSECONDS
                                                         for _, u, _ in self.events if u.arrived_ns is not None]),
                'engine_to_widget_s': summarize_seconds([(shown - u.event_ns) / NANOSECONDS
                                                         for _, u, shown in self.events]),
                'first_widget_s': (first[2] - origin) / NANOSECONDS if first and origin else None,
                'stop_to_final_widget_s': max(0, self.events[-1][2] - self.stop_ns) / NANOSECONDS
                if self.events and self.stop_ns else None,
                'stop_to_closed_s': (self.closed_ns - self.stop_ns) / NANOSECONDS if self.stop_ns else None,
                'queue_wait_s': summarize_seconds([(taken - arrived) / NANOSECONDS
                                                    for _, arrived, taken in self.blocks]),
                'captured_audio_s': sum(size for size, _, _ in self.blocks) / self.output.rate,
                'mean_host_cpu_pct': cpu, 'peak_sampled_rss_mib': max((s[2] for s in measured), default=0) / 2**20,
                'word_widget_latency_s': word_metrics, 'upper_word_latency_s': upper_metrics,
                'audio_origin_ns': origin}


def _align_capture(speech, recorded, blocks, rate):
    """Check three waveform anchors and estimate callback-clock reference onset.

    Frame zero is translated to monotonic time using the median callback end
    time minus cumulative captured duration. This does not time a displayed frame.
    """
    if not recorded or len(speech) < rate * 5:
        return None
    capture = np.concatenate(recorded)
    anchors = []
    for fraction in (0.15, 0.45, 0.8):
        position = int(len(speech) * fraction)
        length = rate
        needle = speech[position:position + length].astype(np.float64)
        needle -= needle.mean()
        left = max(0, position - 2 * rate)
        search = capture[left:position + 3 * rate].astype(np.float64)
        if len(search) < length or not np.any(needle):
            return None
        size = 1 << (len(search) + length - 2).bit_length()
        dot = np.fft.irfft(np.fft.rfft(search, size) * np.fft.rfft(needle[::-1], size), size)
        sums = np.cumsum(np.r_[0, search])
        squares = np.cumsum(np.r_[0, search**2])
        energy = squares[length:] - squares[:-length] - (sums[length:] - sums[:-length])**2 / length
        norm = np.sqrt(np.maximum(energy, 1e-12)) * np.linalg.norm(needle)
        correlation = np.clip(dot[length - 1:len(search)] / norm, -1, 1)
        best = int(np.argmax(correlation))
        anchors.append((position, left + best - position, float(correlation[best])))
    drift, offset = np.polyfit([a[0] for a in anchors], [a[1] for a in anchors], 1)
    residual = max(abs(a[1] - (offset + a[0] * drift)) for a in anchors) / rate
    counts = np.cumsum([b[0] for b in blocks])
    origins = [b[1] - end / rate * NANOSECONDS for b, end in zip(blocks, counts)]
    jitter_s = float(np.percentile(origins, 95) - np.percentile(origins, 5)) / NANOSECONDS
    validated = (min(a[2] for a in anchors) >= 0.65 and residual < 0.010 and abs(drift) < 0.001
                 and jitter_s < 0.080)
    return {'validated': bool(validated), 'reference_start_ns': int(np.median(origins) + offset / rate * NANOSECONDS),
            'min_waveform_correlation': min(a[2] for a in anchors), 'residual_s': residual,
            'drift_ppm': drift * 1e6, 'callback_clock_p95_minus_p05_s': jitter_s}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=('direct', 'loopback'))
    parser.add_argument('voice', choices=('english_us', 'nastasia', 'ernesto'))
    parser.add_argument('--output', help='Unambiguous substring of the WASAPI output name')
    parser.add_argument('--direct-rate', type=int, help='Direct PCM sample rate without enumerating an audio device')
    parser.add_argument('--model-dir', type=Path, default=MODEL)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--snapshot', type=Path)
    parser.add_argument('--demo-modes', action='store_true', help='Show EN, RU and both during the same replay')
    parser.add_argument('--pause', action='store_true', help='Suspend real playback for two seconds')
    parser.add_argument('--limit', type=float, help='Short smoke run; full-reference WER is omitted')
    parser.add_argument('--repeat', type=int, default=1, help='Repeat the same WAV for a sustained test')
    parser.add_argument('--translation', choices=('off', 'final', 'early'), default='off')
    parser.add_argument('--quickmt-model-dir', type=Path, default=DEFAULT_MODEL)
    parser.add_argument('--quickmt-threads', type=int, default=4)
    parser.add_argument('--quickmt-beam-size', type=int, default=2)
    args = parser.parse_args()
    if args.pause and args.mode != 'loopback':
        parser.error('--pause requires loopback')
    if min(args.repeat, args.quickmt_threads, args.quickmt_beam_size) < 1:
        parser.error('repeat, QuickMT threads and beam size must be positive')
    if args.direct_rate is not None:
        if args.mode != 'direct' or args.output or args.direct_rate < 1:
            parser.error('--direct-rate requires direct mode, a positive rate and no --output')
        output = Output('Synthetic PCM', -1, -1, args.direct_rate, 1, 1, True)
    else:
        outputs = available_outputs()
        selected = [item for item in outputs if args.output.casefold() in item.name.casefold()] if args.output else [
            item for item in outputs if item.default]
        if len(selected) != 1:
            parser.error('choose a unique WASAPI output: ' + ', '.join(item.name for item in outputs))
        output = replace(selected[0], channels=1) if args.mode == 'direct' else selected[0]
    duration = ['-t', str(args.limit)] if args.limit else []
    command = ['ffmpeg', '-nostdin', '-v', 'error', '-i', str(ASSETS / f'{args.voice}.wav'), *duration,
               '-ac', '1', '-ar', str(output.rate), '-f', 's16le', '-']
    speech = np.frombuffer(subprocess.run(command, capture_output=True, check=True).stdout, dtype='<i2')
    if not len(speech):
        parser.error('No audio in fixture')
    if args.repeat > 1:
        speech = np.tile(np.concatenate((speech, np.zeros(output.rate, dtype='<i2'))), args.repeat)
    reference = [line.strip() for line in (ASSETS / 'reference.txt').read_text(encoding='utf-8').splitlines()
                 if line.strip()]
    run = _Run(args.mode, output, speech, args.pause)
    app = QApplication(sys.argv[:1])
    args.report.parent.mkdir(parents=True, exist_ok=True)
    settings = TemporaryDirectory(prefix='caption-benchmark-', dir=args.report.parent)
    preferences = QSettings(str(Path(settings.name) / 'preferences.ini'), QSettings.Format.IniFormat)
    window = CaptionWindow(args.model_dir, enumerate_outputs=lambda: [output], preferences=preferences,
                           translation_policy=args.translation, translator_factory=partial(
                               QuickMT, args.quickmt_model_dir, args.quickmt_threads, args.quickmt_beam_size))
    window.set_translation_mode('EN' if args.translation == 'off' else 'EN+RU')
    window.widget_updated.connect(run.widget)
    window.translation_computed.connect(run.translation_computed)
    window.translation_rendered.connect(run.translation_rendered)
    window.history.painted.connect(partial(run.translation_painted, window))
    timer = QTimer()
    player = Thread(target=run.replay, name='synthetic-replay', daemon=True)
    sampler = Thread(target=run.sample, name='process-sampler', daemon=True)
    drain_deadline = None

    def observe_status(status):
        run.observe_status(status)
        if status.phase == 'waiting' and player.ident is None:
            sampler.start()
            player.start()
            if args.demo_modes and args.translation != 'off':
                for delay_ms, mode in ((6000, 'EN'), (11000, 'RU'), (17000, 'EN+RU')):
                    QTimer.singleShot(delay_ms, partial(window.set_translation_mode, mode))

    def stop_after_playback():
        waiting, running, age = window.translation_queue_load()
        run.mt_queue.append((waiting, running, age))
        if not run.done.empty():
            if error := run.done.get_nowait():
                run.errors.append(error)
            run.stop_ns = perf_counter_ns()
            window.stop_capture()
        if drain_deadline is not None:
            if not waiting and not running:
                finish()
            elif perf_counter_ns() > drain_deadline:
                run.errors.append('QuickMT did not drain within 15 seconds')
                finish()

    def capture_done():
        nonlocal drain_deadline
        drain_deadline = perf_counter_ns() + 15 * NANOSECONDS

    def finish():
        timer.stop()
        run.closed_ns = perf_counter_ns()
        run.stop_sampler.set()
        if sampler.ident is not None:
            sampler.join()
        if args.snapshot is not None:
            app.processEvents()
            if not window.grab().save(str(args.snapshot)):
                run.errors.append('Window snapshot could not be saved')
        result = run.results(reference, args.voice if args.repeat == 1 else None)
        result['voice'] = args.voice
        result['translation_policy'] = args.translation
        result['quickmt_settings'] = {'threads': args.quickmt_threads, 'beam_size': args.quickmt_beam_size}
        result['qt_platform'] = app.platformName()
        result['speech_s'] = len(speech) / output.rate
        result['translation'] = run.translation_summary(window)
        if args.limit is not None or args.repeat != 1:
            result['wer'] = None
        args.report.write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
        app.exit(int(bool(run.errors or run.mt_errors or result['translation']['unresolved_blocks'])))

    window.worker_status.connect(observe_status)
    window.worker_done.connect(capture_done)
    timer.timeout.connect(stop_after_playback)
    timer.start(15)
    window.show()
    options = {'observe_block': run.observe_block}
    if args.mode == 'direct':
        options['source'] = run.direct_source
    QTimer.singleShot(0, lambda: window.start_capture(output, **options))
    try:
        return app.exec()
    finally:
        settings.cleanup()


if __name__ == '__main__':
    raise SystemExit(main())
