"""Compare paced translation runs on the intersection of correctly recognized words."""

import argparse
import json
from pathlib import Path

from bench_translation import latency, write_json


def compare(paths):
    runs = {path.stem: json.loads(path.read_text(encoding="utf-8")) for path in paths}
    if len(runs) != len(paths):
        raise ValueError("Run filenames must be distinct")
    group = {(run["configuration"]["voice"], run["audio_s"]) for run in runs.values()}
    if len(group) != 1:
        raise ValueError("Use runs from the same timed WAV and clip length")
    first_words = {name: {word["reference_word_index"]: word["first_s"] for word in run["asr_word_delays"]}
                   for name, run in runs.items()}
    indices = set.intersection(*(set(words) for words in first_words.values()))
    if not indices:
        raise ValueError("No common correctly recognized words with measured visibility")
    rows = []
    for name, run in runs.items():
        rows.append({"run": name, "configuration": run["configuration"],
                     "audio_s": run["audio_s"], "wall_s": run["wall_s"],
                     "asr_first_word": latency([first_words[name][key] for key in sorted(indices)]),
                     "asr_wer": run["asr_wer"], "load": run["performance"],
                     "audio_queue": run["asr_feed_backlog"],
                     "audio_queue_end_ms": 1000 * (run["blocks"][-1][1] - run["blocks"][-1][0]),
                     "translation_compute": run["translation_compute"],
                     "translation_wait": run["translation_wait"],
                     "translation_ready": run["translation_latency"],
                     "translation_tail_s": run["translation_tail_s"],
                     "translation_rows": run["translation_rows"]})
    return {"common_word_indices": sorted(indices), "runs": rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", nargs="+", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    write_json(args.output, compare(args.inputs))


if __name__ == "__main__":
    main()
