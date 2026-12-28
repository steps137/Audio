"""Measure first and stable word visibility against ElevenLabs character timing."""

import argparse
from difflib import SequenceMatcher
import gzip
import hashlib
import json
from pathlib import Path

from score import TOKEN, align, summarize_seconds, tokenize


TIME_MARGIN_S = 0.08


def word_windows(text, alignment):
    """Return word timings only when the provider alignment matches the input text."""
    characters = alignment["characters"]
    starts = alignment["character_start_times_seconds"]
    ends = alignment["character_end_times_seconds"]
    if "".join(characters) != text or len(starts) != len(text) or len(ends) != len(text):
        raise ValueError("Character alignment does not match the exact reference")
    lowered = text.casefold().replace("’", "'")
    if len(lowered) != len(text):
        raise ValueError("Case normalization would shift character timestamps")
    words = []
    for token in TOKEN.finditer(lowered):
        normalized, _ = tokenize(token.group())
        if len(normalized) > 1:
            raise ValueError(f"The reference token {token.group()!r} has no individual word timings")
        if normalized:
            words.append({"word": normalized[0], "start_s": starts[token.start()], "end_s": ends[token.end() - 1]})
    return words


def visibility(windows, hypothesis, events):
    """Match ordered word occurrences in visible hypotheses to the final alignment."""
    expected = [row["word"] for row in windows]
    final, _ = tokenize(hypothesis)
    _, exact_matches, _ = align(expected, final)
    by_output_index = {output_index - 1: source_index - 1 for source_index, output_index in exact_matches.items()}
    matcher = SequenceMatcher(autojunk=False)
    matcher.set_seq2(final)

    first_seen, stable_since = {}, {}
    for event in events:
        snapshot, _ = tokenize(event["text"])
        matcher.set_seq1(snapshot)
        frontier = event["audio_end_s"] + TIME_MARGIN_S
        visible = set()
        for block in matcher.get_matching_blocks():
            for output_index in range(block.b, block.b + block.size):
                index = by_output_index.get(output_index)
                if index is not None and windows[index]["start_s"] <= frontier:
                    visible.add(index)

        for removed in set(stable_since) - visible:
            del stable_since[removed]
        for index in visible:
            first_seen.setdefault(index, event["wall_s"])
            stable_since.setdefault(index, event["wall_s"])

    rows = []
    for index in sorted(stable_since):
        word = windows[index]
        rows.append({"reference_word_index": index + 1, **word,
                     "first_s": first_seen[index] - word["end_s"],
                     "stable_s": stable_since[index] - word["end_s"]})
    return {"reference_words": len(expected), "correct_final_words": len(exact_matches),
            "first": summarize_seconds([row["first_s"] for row in rows]),
            "stable": summarize_seconds([row["stable_s"] for row in rows]), "matches": rows}


def analyze(assets):
    """Read the exact generated TTS takes and the saved 1× recognition traces."""
    lines = (assets / "reference.txt").read_text(encoding="utf-8").splitlines()
    text = " ".join(line.strip() for line in lines if line.strip())
    reference_sha = hashlib.sha256(text.encode()).hexdigest()
    results = assets / "results"
    rows = {}
    for voice in ("nastasia", "ernesto"):
        timing = json.loads((assets / f"{voice}.timing.json").read_text(encoding="utf-8"))
        if timing["reference_sha256"] != reference_sha:
            raise ValueError(f"Reference mismatch for {voice}")
        raw = json.loads((assets / f"{voice}.elevenlabs_alignment.json").read_text(encoding="utf-8"))
        windows = word_windows(text, raw["alignment"])
        for model in ("moonshine", "nemotron", "qwen"):
            name = f"{model}.{voice}"
            hypothesis = (results / f"{name}.txt").read_text(encoding="utf-8").strip()
            with gzip.open(results / f"{name}.events.json.gz", "rt", encoding="utf-8") as evidence:
                events = json.load(evidence)["events"]
            rows[name] = visibility(windows, hypothesis, events)
    return {"clock": "model output vs. ElevenLabs word end", "input_time_tolerance_s": TIME_MARGIN_S, "runs": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("assets", type=Path)
    args = parser.parse_args()
    report = analyze(args.assets)
    destination = args.assets / "results" / "word_latency_elevenlabs.json"
    destination.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    for case, row in report["runs"].items():
        print(f"{case}: {row['correct_final_words']}/{row['reference_words']} exact final words; "
              f"first {row['first']}; stable {row['stable']}")


if __name__ == "__main__":
    main()
