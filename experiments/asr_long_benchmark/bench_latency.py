"""Replay synthetic WAVs through the pinned Moonshine stream and save timing traces."""

import argparse
import faulthandler
import gzip
import hashlib
from importlib.metadata import version
import json
from pathlib import Path
import platform
from time import perf_counter, sleep

from moonshine_voice import Transcriber
from moonshine_voice.moonshine_api import ModelArch
from moonshine_voice.transcriber import Stream

from run import RATE, Usage, read_audio


PRESETS = {"a": (160, 250), "b": (20, 250), "c150": (20, 150),
           "c100": (20, 100), "c50": (20, 50), "d80": (80, 250),
           "d160": (160, 150), "d20": (20, 20), "d10": (10, 10), "d5": (5, 5)}
WARMUP_SECONDS = 12
DIAGNOSTIC_INTERVAL_S = 20
DIAGNOSTIC_TIMEOUT_S = 90


class TracedStream(Stream):
    """Observe library calls and callbacks while retaining its update scheduler."""

    def __init__(self, model, interval_ms):
        super().__init__(model, interval_ms / 1000)
        self.events = []
        self.requests = []
        self.blocks = []
        self.audio_end_s = 0.0
        self.origin = perf_counter()
        self.phase = "feed"
        self.error = None
        self.add_listener(self.observe)

    def update_transcription(self, flags=0):
        """Record every request, including passes that emitted no text change."""
        request = {"start_s": perf_counter() - self.origin, "audio_end_s": self.audio_end_s,
                   "phase": self.phase}
        self.requests.append(request)
        transcript = super().update_transcription(flags)
        request.update(end_s=perf_counter() - self.origin, engine_s=self._last_pass)
        return transcript

    def observe(self, event):
        """Record line lifecycle and raw text before the old cumulative projection."""
        now = perf_counter() - self.origin
        if hasattr(event, "error"):
            self.error = str(event.error)
            return
        line = event.line
        self.events.append({"wall_s": now, "audio_end_s": self.audio_end_s,
                            "request": len(self.requests) - 1, "kind": type(event).__name__,
                            "line_id": line.line_id, "start_s": line.start_time,
                            "duration_s": line.duration, "complete": line.is_complete,
                            "text": line.text})


def replay(model, samples, block_ms, interval_ms, *, paced, diagnose=False, on_pass=None):
    """Feed timestamped audio blocks and optionally publish each response after the SDK returns."""
    block_samples = RATE * block_ms // 1000
    stream = TracedStream(model, interval_ms)
    next_notice = DIAGNOSTIC_INTERVAL_S
    if diagnose:
        faulthandler.dump_traceback_later(DIAGNOSTIC_TIMEOUT_S, exit=True)
    try:
        stream.start()
        stream.origin = perf_counter()
        with Usage(stream.origin) as usage:
            for start in range(0, len(samples), block_samples):
                end = min(start + block_samples, len(samples))
                stream.audio_end_s = end / RATE
                target = stream.origin + stream.audio_end_s
                remaining = target - perf_counter()
                if paced and remaining > 0:
                    sleep(remaining)
                arrival = perf_counter() - stream.origin
                previous = len(stream.events)
                stream.add_audio(samples[start:end].tolist(), RATE)
                returned = perf_counter() - stream.origin
                stream.blocks.append((stream.audio_end_s, arrival, returned))
                if stream.error:
                    raise RuntimeError(stream.error)
                if on_pass is not None and previous < len(stream.events):
                    on_pass(stream.events[previous:], returned, stream.origin)
                if diagnose and stream.audio_end_s >= next_notice:
                    print(f"Accepted {stream.audio_end_s:.2f}s of audio after "
                          f"{perf_counter() - stream.origin:.2f}s", flush=True)
                    faulthandler.dump_traceback_later(DIAGNOSTIC_TIMEOUT_S, exit=True)
                    next_notice += DIAGNOSTIC_INTERVAL_S
            stream.phase = "flush"
            if diagnose:
                print(f"Flushing output at {stream.audio_end_s:.2f}s of audio", flush=True)
            previous = len(stream.events)
            result = stream.stop()
            returned = perf_counter() - stream.origin
            if stream.error or result is None:
                raise RuntimeError(stream.error or "Moonshine did not return its final transcript")
            final = [{"line_id": line.line_id, "start_s": line.start_time, "text": line.text,
                      "complete": line.is_complete} for line in result.lines]
            if on_pass is not None:
                on_pass(stream.events[previous:] + [dict(line, complete=True) for line in final],
                        returned, stream.origin)
    finally:
        stream.close()
        if diagnose:
            faulthandler.cancel_dump_traceback_later()
    return {"audio_s": len(samples) / RATE, "wall_s": usage.samples[-1]["wall_s"],
            "final": final, "events": stream.events, "requests": stream.requests,
            "blocks": stream.blocks, "utilization": usage.samples, "performance": usage.report()}


def run_group(args, model, voices):
    """Resume a group using completed trace files, alternating mode order by round."""
    clips = {wav.stem: (wav, read_audio(wav, args.limit)) for wav in voices}
    checksums = {}
    for voice, (wav, _) in clips.items():
        with wav.open("rb") as source:
            checksums[voice] = hashlib.file_digest(source, "sha256").hexdigest()
    for index in range(args.round_start, args.round_start + args.rounds):
        modes = args.modes if index % 2 else args.modes[::-1]
        ordered_voices = list(clips) if index % 2 else list(reversed(clips))
        for mode in modes:
            block_ms, interval_ms = PRESETS[mode]
            for voice in ordered_voices:
                output = args.output / f"{args.arch}.{mode}.{voice}.r{index}.json.gz"
                metadata = {"mode": mode, "block_ms": block_ms, "interval_ms": interval_ms,
                            "voice": voice, "round": index, "arch": args.arch, "limit_s": args.limit,
                            "runtime": version("moonshine-voice"), "weights": args.weights.name,
                            "platform": platform.platform(), "wav_sha256": checksums[voice]}
                if output.exists():
                    with gzip.open(output, "rt", encoding="utf-8") as source:
                        if json.load(source)["configuration"] != metadata:
                            raise ValueError(f"Existing trace has different parameters: {output}")
                    print(f"Skip {output.name}", flush=True)
                    continue
                _, samples = clips[voice]
                if args.diagnose:
                    print(f"Warm up {output.name}", flush=True)
                replay(model, samples[:RATE * WARMUP_SECONDS], block_ms, interval_ms, paced=False,
                       diagnose=args.diagnose)
                print(f"Start {output.name}: {len(samples) / RATE:.2f}s", flush=True)
                trace = replay(model, samples, block_ms, interval_ms, paced=True, diagnose=args.diagnose)
                trace["configuration"] = metadata
                temporary = output.with_suffix(".incomplete")
                with gzip.open(temporary, "wt", encoding="utf-8") as target:
                    json.dump(trace, target, separators=(",", ":"), ensure_ascii=False)
                temporary.replace(output)
                print(f"Saved {output.name}: {len(trace['requests'])} requests, "
                      f"{len(trace['events'])} callbacks, "
                      f"CPU {trace['performance']['mean_host_capacity_pct']:.2f}%", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arch", choices=("medium", "small"), default="medium")
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--modes", choices=PRESETS, nargs="+", required=True)
    parser.add_argument("--voices", type=Path, nargs="+", required=True)
    parser.add_argument("--limit", type=float, help="Clip duration in seconds, for screening only")
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--round-start", type=int, default=1)
    parser.add_argument("--diagnose", action="store_true", help="Log progress and bound a stuck native call")
    args = parser.parse_args()
    if not args.weights.is_dir():
        parser.error(f"Missing installed model: {args.weights}")
    if args.round_start < 1 or args.rounds < 1 or (args.limit is not None and args.limit <= 0):
        parser.error("Round numbers, count and clip duration must be positive")
    args.output.mkdir(parents=True, exist_ok=True)
    architecture = ModelArch.MEDIUM_STREAMING if args.arch == "medium" else ModelArch.SMALL_STREAMING
    model = Transcriber(args.weights, architecture,
                        options={"ort_providers": "CPU", "return_audio_data": "false"})
    run_group(args, model, args.voices)


if __name__ == "__main__":
    main()
