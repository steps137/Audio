"""Replay a named TASK_002 synthetic fixture, measuring the same caption window.

Only aggregate JSON and an explicitly requested window snapshot leave memory.
"""

import argparse
from contextlib import contextmanager
from dataclasses import replace
import json
from pathlib import Path
from queue import SimpleQueue
import subprocess
import sys
from threading import Event, Thread
from time import perf_counter_ns, sleep

import numpy as np
import psutil
import pyaudiowpatch as pa
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from .session import MODEL, NANOSECONDS
from .wasapi import BLOCK_SECONDS, available_outputs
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

        if voice == 'nastasia' and origin and not self.errors and (self.mode == 'direct' or (
                alignment and alignment['validated'])) and self.events:
            raw = json.loads((ASSETS / 'nastasia.elevenlabs_alignment.json').read_text(encoding='utf-8'))
            windows = word_windows(' '.join(reference), raw['alignment'])
            for text, update, display in self.events:
                seconds = (display - origin) / NANOSECONDS
                audio_end = seconds if update.arrived_ns is None else (update.arrived_ns - origin) / NANOSECONDS
                word_events.append({'text': text, 'wall_s': seconds, 'audio_end_s': audio_end})
            word_metrics = visibility(windows, final, word_events)
            word_metrics.pop('matches')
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
                'word_widget_latency_s': word_metrics}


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
    parser.add_argument('voice', choices=('english_us', 'nastasia'))
    parser.add_argument('--output', help='Unambiguous substring of the WASAPI output name')
    parser.add_argument('--model-dir', type=Path, default=MODEL)
    parser.add_argument('--report', type=Path, required=True)
    parser.add_argument('--snapshot', type=Path)
    parser.add_argument('--pause', action='store_true', help='Suspend real playback for two seconds')
    parser.add_argument('--limit', type=float, help='Short smoke run; full-reference WER is omitted')
    args = parser.parse_args()
    if args.pause and args.mode != 'loopback':
        parser.error('--pause requires loopback')
    outputs = available_outputs()
    selected = [item for item in outputs if args.output.casefold() in item.name.casefold()] if args.output else [
        item for item in outputs if item.default]
    if len(selected) != 1:
        parser.error('choose a unique WASAPI output: ' + ', '.join(item.name for item in outputs))
    output = selected[0]
    if args.mode == 'direct':
        output = replace(output, channels=1)
    duration = ['-t', str(args.limit)] if args.limit else []
    command = ['ffmpeg', '-nostdin', '-v', 'error', '-i', str(ASSETS / f'{args.voice}.wav'), *duration,
               '-ac', '1', '-ar', str(output.rate), '-f', 's16le', '-']
    speech = np.frombuffer(subprocess.run(command, capture_output=True, check=True).stdout, dtype='<i2')
    if not len(speech):
        parser.error('No audio in fixture')
    reference = [line.strip() for line in (ASSETS / 'reference.txt').read_text(encoding='utf-8').splitlines()
                 if line.strip()]
    run = _Run(args.mode, output, speech, args.pause)
    app = QApplication(sys.argv[:1])
    window = CaptionWindow(args.model_dir, enumerate_outputs=lambda: [output])
    window.widget_updated.connect(run.widget)
    timer = QTimer()
    player = Thread(target=run.replay, name='synthetic-replay', daemon=True)
    sampler = Thread(target=run.sample, name='process-sampler', daemon=True)

    def observe_status(status):
        run.observe_status(status)
        if status.phase == 'waiting' and player.ident is None:
            sampler.start()
            player.start()

    def stop_after_playback():
        if not run.done.empty():
            if error := run.done.get_nowait():
                run.errors.append(error)
            timer.stop()
            run.stop_ns = perf_counter_ns()
            window.stop_capture()

    def finish():
        run.closed_ns = perf_counter_ns()
        run.stop_sampler.set()
        if sampler.ident is not None:
            sampler.join()
        if args.snapshot is not None:
            app.processEvents()
            if not window.grab().save(str(args.snapshot)):
                run.errors.append('Window snapshot could not be saved')
        result = run.results(reference, args.voice if args.limit is None else None)
        result['voice'] = args.voice
        if args.limit is not None:
            result['wer'] = None
        args.report.write_text(json.dumps(result, indent=2) + '\n', encoding='utf-8')
        app.exit(int(bool(run.errors)))

    window.worker_status.connect(observe_status)
    window.worker_done.connect(finish)
    timer.timeout.connect(stop_after_playback)
    timer.start(15)
    window.show()
    options = {'observe_block': run.observe_block}
    if args.mode == 'direct':
        options['source'] = run.direct_source
    QTimer.singleShot(0, lambda: window.start_capture(output, **options))
    return app.exec()


if __name__ == '__main__':
    raise SystemExit(main())
