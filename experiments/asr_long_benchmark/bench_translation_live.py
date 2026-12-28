"""Measure the local CPU translation queue during a paced Moonshine WAV replay."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import version
import sys
from pathlib import Path
from time import perf_counter

from bench_translation import ASSETS, fresh_confirmations, latency, load_model, write_json


class TranslationQueue:
    """Submit each completed ASR block once and time its single translation worker."""

    def __init__(self, engine, executor):
        self.engine = engine
        self.executor = executor
        self.replies = {}
        self.confirmed = set()

    def observe(self, events, release, origin):
        for event in fresh_confirmations(events, self.confirmed):
            self.replies[event["line_id"]] = self.executor.submit(
                self.translate, event["text"].strip(), release, origin)

    def translate(self, source, release, origin):
        started = perf_counter() - origin
        target = self.engine.translate(source)
        ready = perf_counter() - origin
        return {"source": source, "translation": target, "release_s": release,
                "start_s": started, "ready_s": ready}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", choices=("none", "quickmt", "opus", "nllb"))
    parser.add_argument("--models", type=Path, required=True)
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--moonshine-site", type=Path, required=True)
    parser.add_argument("--voice", type=Path, required=True)
    parser.add_argument("--seconds", type=float)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--threads", type=int, default=4)
    args = parser.parse_args()
    if args.threads < 1 or (args.seconds is not None and args.seconds <= 0):
        parser.error("Thread count and clip duration must be positive")
    if not args.moonshine_site.is_dir():
        parser.error(f"Moonshine dependency folder unavailable: {args.moonshine_site}")
    sys.path.append(str(args.moonshine_site.resolve()))
    from analyze_latency import load_windows, new_report
    from bench_latency import PRESETS, WARMUP_SECONDS, replay
    from moonshine_voice import Transcriber
    from moonshine_voice.moonshine_api import ModelArch
    from run import RATE, read_audio

    samples = read_audio(args.voice, args.seconds)
    recognizer = Transcriber(args.weights, ModelArch.MEDIUM_STREAMING,
                             options={"ort_providers": "CPU", "return_audio_data": "false"})
    block, interval = PRESETS["a"]
    replay(recognizer, samples[:RATE * WARMUP_SECONDS], block, interval, paced=False)

    with ThreadPoolExecutor(max_workers=1) as pool:
        queue = None
        if args.model != "none":
            engine = load_model(args.model, args.models, args.threads, port=0)
            pool.submit(engine.translate, "Only if the rollback test passes.").result()
            queue = TranslationQueue(engine, pool)
        print(f"Replaying {args.voice.name} for {len(samples) / RATE:.1f}s with {args.model}", flush=True)
        trace = replay(recognizer, samples, block, interval, paced=True, diagnose=True,
                       on_pass=queue.observe if queue else None)
        replies = {key: reply.result() for key, reply in queue.replies.items()} if queue else {}

    final = [dict(line, complete=True) for line in trace["final"]]
    events = list(fresh_confirmations(trace["events"] + final, set()))
    if queue and set(replies) != {event["line_id"] for event in events}:
        raise RuntimeError("Translation replies do not cover all confirmed lines")
    trace.update(configuration={"voice": args.voice.stem, "mode": "a", "block_ms": block,
                                "interval_ms": interval, "limit_s": args.seconds, "arch": "medium",
                                "runtime": version("moonshine-voice"), "weights": args.weights.name,
                                "translation": engine.config if queue else None},
                 translation_rows=replies,
                 translation_latency=latency([row["ready_s"] - row["release_s"] for row in replies.values()]),
                 translation_compute=latency([row["ready_s"] - row["start_s"] for row in replies.values()]),
                 translation_wait=latency([row["start_s"] - row["release_s"] for row in replies.values()]),
                 asr_feed_backlog=latency([arrived - target for target, arrived, end in trace["blocks"]]),
                 translation_tail_s=max(0.0, max((row["ready_s"] for row in replies.values()), default=0.0)
                                        - trace["wall_s"]))
    assets = ASSETS / "asr_long_benchmark"
    lines = (assets / "reference.txt").read_text(encoding="utf-8").splitlines()
    reference = " ".join(line.strip() for line in lines if line.strip())
    windows = {args.voice.stem: load_windows(assets, args.voice.stem, reference)}
    stats = new_report(trace, reference, windows, ("direct",))[0]
    trace.update(asr_word_delays=stats.get("causal", {}).get("matches", []), asr_wer=stats["wer"])
    write_json(args.output, trace)
    print(args.model, trace["translation_latency"], flush=True)


if __name__ == "__main__":
    main()
