"""Feed WAV fixtures to a local Moonshine CPU stream and score final text."""

import argparse
from collections import Counter
from hashlib import sha256
from importlib.metadata import version
import json
from pathlib import Path
import re
import time

from moonshine_voice import Transcriber, load_wav_file
from moonshine_voice.moonshine_api import ModelArch
from moonshine_voice.transcriber import Error


CHUNK_SECONDS = 0.1
UPDATE_SECONDS = 0.5
EQUIVALENTS = {
    "14": "fourteen", "200": "two hundred", "40": "forty",
    "3:30": "three thirty", "3.30": "three thirty",
    "couldn't": "could not", "didn't": "did not", "hadn't": "had not",
}


def words(text):
    """Normalize case, punctuation and the reference's numeric spellings."""
    tokens = re.findall(r"\d+[.:]\d{2}|[a-z0-9]+(?:'[a-z]+)?", text.casefold().replace("’", "'"))
    return [word for token in tokens for word in EQUIVALENTS.get(token, token).split()]


def compare(reference, hypothesis):
    """Return minimum word edit distance and the auditable edit sequence."""
    expected, actual = words(reference), words(hypothesis)
    if not expected:
        raise ValueError("The reference must have at least one word")
    costs = [list(range(len(actual) + 1))]
    for i, expected_word in enumerate(expected, start=1):
        row = [i]
        for j, actual_word in enumerate(actual, start=1):
            row.append(min(costs[-1][j - 1] + (expected_word != actual_word), costs[-1][j] + 1, row[-1] + 1))
        costs.append(row)

    edits = []
    i, j = len(expected), len(actual)
    while i or j:
        if i and j and costs[i][j] == costs[i - 1][j - 1] + (expected[i - 1] != actual[j - 1]):
            if expected[i - 1] != actual[j - 1]:
                edits.append({"op": "substitution", "position": i, "expected": expected[i - 1], "actual": actual[j - 1]})
            i, j = i - 1, j - 1
        elif i and costs[i][j] == costs[i - 1][j] + 1:
            edits.append({"op": "deletion", "position": i, "expected": expected[i - 1]})
            i -= 1
        else:
            edits.append({"op": "insertion", "after_position": i, "actual": actual[j - 1]})
            j -= 1

    edits.reverse()
    counts = Counter(edit["op"] for edit in edits)
    return {
        "reference_words": len(expected),
        "word_error_rate": len(edits) / len(expected),
        "substitutions": counts["substitution"],
        "deletions": counts["deletion"],
        "insertions": counts["insertion"],
        "edits": edits,
    }


def transcribe(model, path):
    """Deliver audio in sample order at 1× and drain the final model transcript."""
    samples, rate = load_wav_file(path)
    if not samples:
        raise ValueError(f"Empty WAV: {path}")
    chunk_size = round(rate * CHUNK_SECONDS)
    first_text_s = None
    errors = []
    max_send_lag_s = 0.0

    def listen(event):
        nonlocal first_text_s
        if isinstance(event, Error):
            errors.append(str(event.error))
        elif first_text_s is None and event.line.text.strip():
            first_text_s = time.monotonic() - started

    with model.create_stream() as stream:
        stream.add_listener(listen)
        stream.start()
        started = time.monotonic()
        for offset in range(0, len(samples), chunk_size):
            end = min(offset + chunk_size, len(samples))
            deadline = started + end / rate
            remaining = deadline - time.monotonic()
            if remaining > 0:
                time.sleep(remaining)
            max_send_lag_s = max(max_send_lag_s, time.monotonic() - deadline)
            stream.add_audio(samples[offset:end], rate)
        transcript = stream.stop()
        total_s = time.monotonic() - started
        if errors or transcript is None:
            raise RuntimeError(f"Moonshine did not produce a complete transcript for {path}: {errors}")
        lines = [{"text": line.text.strip(), "start_s": line.start_time, "duration_s": line.duration}
                 for line in transcript.lines if line.text.strip()]
        text = "\n".join(line["text"] for line in lines)

    return text, {
        "audio_s": len(samples) / rate,
        "sample_rate_hz": rate,
        "first_nonempty_event_s": first_text_s,
        "max_chunk_delivery_lag_s": max_send_lag_s,
        "final_event_s": total_s,
        "segments": lines,
    }


def main():
    """Score only the requested WAV files and save UTF-8 experiment evidence."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--reference", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("wav", nargs="+", type=Path)
    args = parser.parse_args()

    reference = args.reference.read_text(encoding="utf-8")
    args.output.mkdir(parents=True, exist_ok=True)
    results = []
    with Transcriber(args.model, ModelArch.MEDIUM_STREAMING, update_interval=UPDATE_SECONDS,
                     options={"ort_providers": "CPU", "return_audio_data": "false"}) as model:
        for path in args.wav:
            print(f"Transcribing {path.name} at 1x", flush=True)
            text, timing = transcribe(model, path)
            output_text = args.output / f"{path.stem}.transcript.txt"
            output_text.write_text(text + "\n", encoding="utf-8")
            result = {"audio": path.name, "sha256": sha256(path.read_bytes()).hexdigest(),
                      **timing, **compare(reference, text)}
            results.append(result)
            print(f"{path.name}: {result['word_error_rate']:.2%} WER", flush=True)

    evidence = {"moonshine_voice": version("moonshine-voice"), "model_build": args.model.name,
                "chunk_s": CHUNK_SECONDS, "update_floor_s": UPDATE_SECONDS, "samples": results}
    (args.output / "metrics.json").write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
