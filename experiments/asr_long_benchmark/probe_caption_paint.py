"""Measure the actual Qt caption widget during local synthetic browser playback."""

import argparse
from collections import deque
import hashlib
from html import escape
import json
import math
from pathlib import Path
import subprocess
import sys
from time import perf_counter_ns
from unittest.mock import patch

import moonshine_voice
import numpy as np
import psutil
from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtWidgets import QApplication

from revisions import common_prefix
from score import summarize_seconds


ROOT = Path(__file__).resolve().parents[2]
ASSETS = ROOT / "docs/reports/assets/asr_long_benchmark"
NANOSECONDS = 1_000_000_000
PLAYBACK_LEAD_S = 20
WINDOW_S = 300

sys.path.insert(0, str(ROOT))
from captions import wasapi
from captions.session import MODEL
from captions.window import CaptionWindow


class PaintApplication(QApplication):
    """Observe changed caption viewports immediately after Qt handles a paint."""

    def __init__(self):
        super().__init__(sys.argv[:1])
        self.watched = {}
        self.pending = {}
        self.rows = []
        self.coalesced = 0
        self.layouts = {}
        self.reflows = 0

    def watch(self, window):
        self.watched = {name: (editor, editor.viewport())
                        for name, editor in (("draft", window.draft), ("history", window.history))}
        self.contents = {name: editor.toPlainText() for name, (editor, _) in self.watched.items()}
        window.widget_updated.connect(self.updated)

    def updated(self, update, widget_ns):
        for name, (editor, _) in self.watched.items():
            text = editor.toPlainText()
            if text != self.contents[name]:
                self.coalesced += name in self.pending
                self.contents[name] = text
                self.pending[name] = (update, widget_ns)

    def layout(self, name, editor):
        """Detect changed wrap boundaries in unchanged leading text, ignoring scrolling."""
        visible = {}
        block = editor.firstVisibleBlock()
        offset = editor.contentOffset()
        while block.isValid():
            if editor.blockBoundingGeometry(block).translated(offset).top() >= editor.viewport().height():
                break
            layout = block.layout()
            visible[block.blockNumber()] = (block.text(), tuple(
                layout.lineAt(index).textStart() for index in range(layout.lineCount())))
            block = block.next()
        previous = self.layouts.get(name, {})
        for key in previous.keys() & visible.keys():
            old_text, old_wrap = previous[key]
            new_text, new_wrap = visible[key]
            shared = common_prefix(old_text, new_text)
            if tuple(pos for pos in old_wrap if 0 < pos < shared) != tuple(
                    pos for pos in new_wrap if 0 < pos < shared):
                self.reflows += 1
        self.layouts[name] = visible

    def notify(self, receiver, event):
        result = super().notify(receiver, event)
        if event.type() == QEvent.Type.Paint:
            for name, (editor, viewport) in getattr(self, "watched", {}).items():
                if receiver != viewport:
                    continue
                handle = editor.window().windowHandle()
                if handle is not None and handle.isExposed():
                    shown = perf_counter_ns()
                    if name in self.pending:
                        update, widget_ns = self.pending.pop(name)
                        self.rows.append((name, shown, widget_ns, update.event_ns, update.arrived_ns))
                    self.layout(name, editor)
        return result


def correlate(anchor, recording):
    """Find a synthetic waveform anchor in an in-memory real capture window."""
    if len(recording) < len(anchor):
        return None
    anchor = anchor - anchor.mean()
    size = 1 << (len(anchor) + len(recording) - 2).bit_length()
    dot = np.fft.irfft(np.fft.rfft(recording, size) * np.fft.rfft(anchor[::-1], size), size)
    energy_sum = np.cumsum(np.r_[0, recording**2])
    value_sum = np.cumsum(np.r_[0, recording])
    length = len(anchor)
    energy = energy_sum[length:] - energy_sum[:-length] - (value_sum[length:] - value_sum[:-length])**2 / length
    corr = dot[length - 1:len(recording)] / (np.linalg.norm(anchor) * np.sqrt(np.maximum(energy, 1e-12)))
    index = int(np.argmax(corr))
    return {"sample_index": index, "correlation": float(np.clip(corr[index], -1, 1))}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--voice", choices=("nastasia", "ernesto", "english_us"), default="nastasia")
    parser.add_argument("--output", default="Headphone", help="Expected name fragment of the Windows default output")
    parser.add_argument("--weights", type=Path, default=MODEL)
    parser.add_argument("--block-ms", type=int, required=True)
    parser.add_argument("--interval-ms", type=int, required=True)
    parser.add_argument("--seconds", type=int, default=1800, help="Scheduled playback interval, excluding browser startup")
    args = parser.parse_args()
    if not args.browser.is_file() or args.block_ms <= 0 or args.interval_ms <= 0 or args.seconds <= 0:
        parser.error("A local browser and positive measurement parameters are required")
    default = [device for device in wasapi.available_outputs()
               if device.default and args.output.casefold() in device.name.casefold()]
    if len(default) != 1:
        parser.error("The expected headphone output is not the Windows default")
    output = default[0]
    source_hashes = {name: hashlib.sha256((ROOT / "captions" / name).read_bytes()).hexdigest()
                     for name in ("window.py", "session.py", "wasapi.py")}
    fixture = ASSETS / f"{args.voice}.wav"
    args.work.mkdir(parents=True, exist_ok=False)
    page = args.work / "playback.html"
    page.write_text('<!doctype html><html lang="en"><meta charset="utf-8">'
                    '<title>Synthetic caption test</title><audio controls autoplay loop src="'
                    + escape(fixture.resolve().as_uri(), quote=True) + '"></audio></html>', encoding="utf-8")
    stride = max(1, output.rate // 3000)
    reference = subprocess.check_output(["ffmpeg", "-nostdin", "-v", "error", "-i", str(fixture), "-t", "4",
                                         "-ac", "1", "-ar", str(output.rate), "-f", "f32le", "-"])
    anchor = np.frombuffer(reference, dtype="<f4")[output.rate:3 * output.rate:stride].astype(np.float64)
    if not np.any(anchor):
        parser.error("The synthetic waveform anchor is silent")
    app = PaintApplication()
    window = CaptionWindow(args.weights, enumerate_outputs=lambda: [output])
    app.watch(window)
    playback_timer = QTimer()
    playback_timer.setSingleShot(True)
    playback_timer.setTimerType(Qt.TimerType.PreciseTimer)
    playback_timer.timeout.connect(window.stop_capture)
    process = psutil.Process()
    samples, blocks, statuses, early = [], [], [], []
    browser_errors = []
    last = deque(maxlen=math.ceil(240_000 / args.block_ms))
    capture_frames = 0
    browser_ns = None
    browser = None
    waiting_seen = False
    real_transcriber = moonshine_voice.Transcriber

    def transcriber(*values, update_interval, **options):
        return real_transcriber(*values, update_interval=args.interval_ms / 1000, **options)

    def observe_block(audio, arrived, taken):
        nonlocal capture_frames
        reduced = audio[(-capture_frames) % stride::stride].copy()
        capture_frames += len(audio)
        if capture_frames <= PLAYBACK_LEAD_S * output.rate:
            early.append(reduced)
        last.append(reduced)
        signal = bool(np.max(np.abs(audio), initial=0) >= 0.002)
        blocks.append((arrived, (taken - arrived) / NANOSECONDS, len(audio), signal))

    def start_browser():
        nonlocal browser, browser_ns
        if any(signal for _, _, _, signal in blocks):
            browser_errors.append("The selected output was already playing audio before the fixture.")
            window.stop_capture()
            return
        browser_ns = perf_counter_ns()
        command = [str(args.browser), f"--user-data-dir={args.work.resolve() / 'profile'}",
                   "--no-first-run", "--disable-sync", "--disable-background-networking",
                   "--autoplay-policy=no-user-gesture-required", f"--app={page.resolve().as_uri()}"]
        try:
            browser = subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as error:
            browser_errors.append(str(error))
            window.stop_capture()
            return
        playback_timer.start((args.seconds + PLAYBACK_LEAD_S) * 1000)
        print(f"Playback launched on {output.name}", flush=True)

    def status_changed(status):
        nonlocal waiting_seen
        statuses.append((perf_counter_ns(), status))
        if status.phase == "waiting" and not waiting_seen:
            waiting_seen = True
            QTimer.singleShot(1200, start_browser)

    def sample():
        cpu = process.cpu_times()
        samples.append((perf_counter_ns(), cpu.user + cpu.system, process.memory_info().rss))

    def summary(begin, end):
        paint = [row for row in app.rows if begin <= row[1] < end]
        usage = [item for item in samples if begin <= item[0] < end]
        section = [row for row in blocks if begin <= row[0] < end]
        captured_frames = sum(frames for _, _, frames, _ in section)
        signal_frames = sum(frames for _, _, frames, signal in section if signal)
        queue_depths = [status.pending for timestamp, status in statuses if begin <= timestamp < end]
        return {"paint_changes": len(paint), "queue": summarize_seconds([row[1] for row in section]),
                "capture_s": captured_frames / output.rate, "signal_s": signal_frames / output.rate,
                "max_observed_pending": max(queue_depths, default=0),
                "engine_to_paint": summarize_seconds([(shown - engine) / NANOSECONDS
                                                       for _, shown, _, engine, _ in paint]),
                "widget_to_paint": summarize_seconds([(shown - widget) / NANOSECONDS
                                                       for _, shown, widget, _, _ in paint]),
                "arrival_to_paint": summarize_seconds([(shown - arrived) / NANOSECONDS
                                                        for _, shown, _, _, arrived in paint if arrived is not None]),
                "cpu_pct": (100 * (usage[-1][1] - usage[0][1]) * NANOSECONDS /
                            (usage[-1][0] - usage[0][0]) / psutil.cpu_count()) if len(usage) > 1 else None,
                "rss_mib": max((row[2] for row in usage), default=0) / 2**20}

    def done():
        app.exit(0)

    window.worker_status.connect(status_changed)
    window.worker_done.connect(done)
    timer = QTimer()
    timer.timeout.connect(sample)
    timer.start(250)
    window.show()
    QTimer.singleShot(30_000, lambda: window.stop_capture() if browser is None else None)
    QTimer.singleShot(0, lambda: window.start_capture(output, observe_block=observe_block))
    try:
        with patch.object(moonshine_voice, "Transcriber", transcriber), patch.object(
                wasapi, "BLOCK_SECONDS", args.block_ms / 1000):
            app.exec()
    finally:
        if browser is not None and browser.poll() is None:
            browser.terminate()
    end_ns = perf_counter_ns()
    origin = browser_ns or end_ns
    total_s = (end_ns - origin) / NANOSECONDS
    segment_ns = min(WINDOW_S, total_s / 2) * NANOSECONDS
    early_match = correlate(anchor, np.concatenate(early)) if early else None
    last_match = correlate(anchor, np.concatenate(last)) if last else None
    errors = browser_errors + [status.detail for _, status in statuses if status.gap or status.phase in ("lost", "error")]
    with (args.work / "probe.json").open("w", encoding="utf-8") as target:
        json.dump({"settings": {"voice": args.voice, "output": output.name, "rate_hz": output.rate,
                                "block_ms": args.block_ms, "interval_ms": args.interval_ms,
                                "refresh_hz": window.screen().refreshRate()},
                   "wall_s": total_s, "captured_s": capture_frames / output.rate, "errors": list(dict.fromkeys(errors)),
                   "caption_source_sha256": source_hashes,
                   "early_anchor": early_match, "late_anchor": last_match,
                   "first": summary(origin, origin + segment_ns), "last": summary(end_ns - segment_ns, end_ns),
                   "all": summary(origin, end_ns), "coalesced_widget_updates": app.coalesced,
                   "unpainted_at_end": len(app.pending), "changed_wraps_in_shared_text": app.reflows}, target, indent=2)
    print(f"Saved {args.work / 'probe.json'}", flush=True)
    return int(bool(errors or not app.rows or not early_match or early_match["correlation"] < 0.65
                    or not last_match or last_match["correlation"] < 0.65))


if __name__ == "__main__":
    raise SystemExit(main())
