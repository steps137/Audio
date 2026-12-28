"""Replay common WAVs against one local ASR per process and retain evidence."""

import argparse
from collections import Counter
import gzip
import hashlib
from importlib.metadata import version
import json
from pathlib import Path
import subprocess
from threading import Event, Thread
import time

import numpy as np
import psutil

from score import score, summarize_seconds


RATE = 16000
CHUNK = 2560
THREADS = 4
SAMPLE_S = 0.25


class Usage:
    """Sample process CPU and working set across the measured replay window."""

    def __init__(self, start):
        self.process = psutil.Process()
        self.cores = psutil.cpu_count(logical=True) or 1
        self.start = start
        self.stop = Event()
        self.samples = []
        self.thread = Thread(target=self.watch, daemon=True)

    def snapshot(self):
        times = self.process.cpu_times()
        return {"wall_s": time.perf_counter() - self.start, "cpu_s": times.user + times.system,
                "rss_bytes": self.process.memory_info().rss}

    def watch(self):
        while not self.stop.wait(SAMPLE_S):
            self.samples.append(self.snapshot())

    def __enter__(self):
        self.samples.append(self.snapshot())
        self.thread.start()
        return self

    def __exit__(self, *_):
        self.stop.set()
        self.thread.join()
        self.samples.append(self.snapshot())

    def report(self):
        """Return percent of all logical cores and sampled process RSS in MiB."""
        first, last = self.samples[0], self.samples[-1]
        usage_pct = 100 * (last["cpu_s"] - first["cpu_s"]) / (last["wall_s"] - first["wall_s"]) / self.cores
        interval_pct = [100 * (after["cpu_s"] - before["cpu_s"]) / (after["wall_s"] - before["wall_s"]) / self.cores
                        for before, after in zip(self.samples, self.samples[1:])
                        if after["wall_s"] - before["wall_s"] >= SAMPLE_S * 0.75]
        quantiles = summarize_seconds(interval_pct)
        return {"logical_cores": self.cores, "mean_host_capacity_pct": usage_pct,
                "interval_p95_host_capacity_pct": quantiles["p95_s"] if quantiles else None,
                "peak_sampled_rss_mib": max(row["rss_bytes"] for row in self.samples) / 2**20,
                "interval_samples": len(interval_pct), "sampling_interval_s": SAMPLE_S}


def load_recognizer(kind, folder):
    """Load one runtime using its documented Windows CPU API and explicit assets."""
    if not folder.is_dir():
        raise FileNotFoundError(folder)
    if kind == "moonshine":
        from moonshine_voice import Transcriber
        from moonshine_voice.moonshine_api import ModelArch
        return Transcriber(folder, ModelArch.MEDIUM_STREAMING, update_interval=0.25,
                           options={"ort_providers": "CPU", "return_audio_data": "false"})

    import sherpa_onnx

    def asset(name):
        path = folder / name
        if not path.exists():
            raise FileNotFoundError(path)
        return str(path)

    if kind == "nemotron":
        return sherpa_onnx.OnlineRecognizer.from_transducer(
            tokens=asset("tokens.txt"), encoder=asset("encoder.int8.onnx"), decoder=asset("decoder.int8.onnx"),
            joiner=asset("joiner.int8.onnx"), provider="cpu", num_threads=THREADS,
            enable_endpoint_detection=True, rule3_min_utterance_length=60.0)

    return sherpa_onnx.OfflineRecognizer.from_qwen3_asr(
        conv_frontend=asset("conv_frontend.onnx"), encoder=asset("encoder.int8.onnx"),
        decoder=asset("decoder.int8.onnx"), tokenizer=asset("tokenizer"), provider="cpu", num_threads=THREADS,
        max_total_len=1024, max_new_tokens=256)


class Moonshine:
    """Translate updated Moonshine lines into cumulative visible hypotheses."""

    def __init__(self, model, publish):
        self.lines = {}
        self.publish = publish
        self.stream = model.create_stream()
        self.stream.add_listener(self.event)
        self.stream.start()

    def event(self, event):
        if hasattr(event, "error"):
            self.error = str(event.error)
            return
        line = event.line
        self.lines[line.line_id] = (line.start_time, line.text.strip())
        self.publish(" ".join(text for _, text in sorted(self.lines.values()) if text))

    def feed(self, samples):
        self.stream.add_audio(samples.tolist(), RATE)
        if hasattr(self, "error"):
            raise RuntimeError(self.error)

    def finish(self):
        try:
            result = self.stream.stop()
            if result is None or hasattr(self, "error"):
                raise RuntimeError(getattr(self, "error", "Moonshine stop produced no result"))
            return " ".join(line.text.strip() for line in result.lines if line.text.strip())
        finally:
            self.stream.close()


class Nemotron:
    """Process native streaming frames and retain text across endpoint resets."""

    def __init__(self, model, publish):
        self.model, self.publish = model, publish
        self.stream = model.create_stream()
        self.final = []

    def decode(self):
        while self.model.is_ready(self.stream):
            self.model.decode_stream(self.stream)
        return self.model.get_result(self.stream).strip()

    def feed(self, samples):
        self.stream.accept_waveform(RATE, samples)
        text = self.decode()
        self.publish(" ".join((*self.final, text)).strip())
        if self.model.is_endpoint(self.stream):
            if text:
                self.final.append(text)
            self.model.reset(self.stream)

    def finish(self):
        self.stream.accept_waveform(RATE, np.zeros(RATE, dtype=np.float32))
        self.stream.input_finished()
        return " ".join((*self.final, self.decode())).strip()


class Qwen:
    """Run offline Qwen on causal waveform-only chunks, without partial text."""

    def __init__(self, model, publish):
        self.model, self.publish = model, publish
        self.parts = []
        self.final = []
        self.size = 0
        self.quiet = 0
        self.received = 0
        self.cuts = Counter()
        self.cut_times = []

    def decode(self, reason):
        if not self.parts:
            return
        samples = np.concatenate(self.parts)
        self.parts.clear()
        self.size = self.quiet = 0
        self.cut_times.append({"reason": reason, "end_s": self.received / RATE,
                               "duration_s": len(samples) / RATE})
        if float(np.sqrt(np.mean(samples * samples))) < 0.002:
            self.cuts["silent"] += 1
            return
        stream = self.model.create_stream()
        stream.accept_waveform(RATE, samples)
        self.model.decode_stream(stream)
        if stream.result.text.strip():
            self.final.append(stream.result.text.strip())
        self.cuts[reason] += 1
        self.publish(" ".join(self.final))

    def feed(self, samples):
        self.parts.append(samples)
        self.size += len(samples)
        self.received += len(samples)
        self.quiet = self.quiet + len(samples) if float(np.sqrt(np.mean(samples * samples))) < 0.012 else 0
        if self.size >= 8 * RATE and self.quiet >= 0.32 * RATE:
            self.decode("quiet_boundary")
        elif self.size >= 20 * RATE:
            self.decode("forced_boundary")

    def finish(self):
        self.decode("end_of_file")
        return " ".join(self.final)


ADAPTER = {"moonshine": Moonshine, "nemotron": Nemotron, "qwen": Qwen}


def replay(kind, model, samples, paced):
    """Deliver the same 160 ms chunks with an ideal 1× schedule and no drops."""
    events, arrivals, call_times = [], [], []
    position = 0
    clock_start = time.perf_counter()

    def publish(text):
        if (text or events) and (not events or events[-1]["text"] != text):
            events.append({"wall_s": time.perf_counter() - clock_start, "audio_end_s": position / RATE, "text": text})

    adapter = ADAPTER[kind](model, publish)
    clock_start = time.perf_counter()
    with Usage(clock_start) as usage:
        for start in range(0, len(samples), CHUNK):
            position = min(start + CHUNK, len(samples))
            target = clock_start + position / RATE
            delay = target - time.perf_counter()
            if paced and delay > 0:
                time.sleep(delay)
            started = time.perf_counter()
            if paced:
                arrivals.append(max(0.0, started - target))
            adapter.feed(samples[start:position])
            call_times.append(time.perf_counter() - started)
        ending = time.perf_counter()
        text = adapter.finish()
        publish(text)
        ended = time.perf_counter()

    audio_s = len(samples) / RATE
    elapsed_s = ended - clock_start
    timing = {"audio_s": audio_s, "wall_s": elapsed_s, "first_text_s": next((e["wall_s"] for e in events
                                                                             if e["text"]), None),
              "after_audio_end_s": elapsed_s - audio_s if paced else None,
              "flush_s": ended - ending, "feed_lag": summarize_seconds(arrivals),
              "last_block_lag_s": arrivals[-1] if arrivals else None, "engine_call": summarize_seconds(call_times),
              "active_call_wall_per_audio_s": (sum(call_times) + ended - ending) / audio_s, **usage.report()}
    if kind == "qwen":
        timing["qwen_chunks"] = dict(adapter.cuts)
        timing["qwen_cut_times"] = adapter.cut_times
    return text, timing, events, usage.samples


def read_audio(path, limit):
    command = ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(path)]
    if limit:
        command.extend(("-t", str(limit)))
    command.extend(("-ac", "1", "-ar", str(RATE), "-f", "f32le", "-"))
    samples = np.frombuffer(subprocess.run(command, check=True, capture_output=True).stdout, dtype="<f4").copy()
    if samples.size == 0:
        raise ValueError(f"Empty audio: {path}")
    return samples


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", choices=ADAPTER)
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--smoke-seconds", type=float)
    parser.add_argument("wav", nargs="+", type=Path)
    args = parser.parse_args()
    reference = [line.strip() for line in args.reference.read_text(encoding="utf-8").splitlines() if line.strip()]
    args.output.mkdir(parents=True, exist_ok=True)
    before = time.perf_counter()
    print(f"Loading {args.model} from {args.weights}", flush=True)
    model = load_recognizer(args.model, args.weights)
    startup = time.perf_counter() - before
    runtime = "moonshine-voice" if args.model == "moonshine" else "sherpa-onnx"
    for path in args.wav:
        prefix = args.output / f"{args.model}.{path.stem}"
        samples = read_audio(path, args.smoke_seconds)
        print(f"Replaying {path.name} | {len(samples) / RATE:.2f} s", flush=True)
        text, performance, events, utilization = replay(args.model, model, samples, not args.smoke_seconds)
        if args.smoke_seconds:
            if not text.strip():
                raise RuntimeError("The speech smoke test yielded no transcript")
            print(f"Smoke OK: {text}", flush=True)
            continue

        sidecar = path.with_suffix(".timing.json")
        timings = json.loads(sidecar.read_text(encoding="utf-8")) if sidecar.exists() else {}
        quality = score(reference, text, events, timings.get("sentences", ()))
        with path.open("rb") as file:
            checksum = hashlib.file_digest(file, "sha256").hexdigest()
        summary = {"model": args.model, "build": args.weights.name, "runtime": f"{runtime} {version(runtime)}",
                   "psutil": version("psutil"), "voice": path.stem, "audio_sha256": checksum, "startup_s": startup,
                   "sentence_time_source": timings.get("time_source"), "performance": performance, "quality": quality}
        prefix.with_name(prefix.name + ".txt").write_text(text + "\n", encoding="utf-8")
        prefix.with_name(prefix.name + ".json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        with gzip.open(prefix.with_name(prefix.name + ".events.json.gz"), mode="wt", encoding="utf-8") as file:
            json.dump({"events": events, "utilization": utilization}, file, separators=(",", ":"))
        print(f"{args.model} {path.stem} | WER {quality['overall']['wer']:.2%} | "
              f"CPU {performance['mean_host_capacity_pct']:.1f}%", flush=True)


if __name__ == "__main__":
    main()
