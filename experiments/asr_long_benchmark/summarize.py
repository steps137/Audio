"""Aggregate only voices with matching audio across all selected recognizers."""

import argparse
from collections import Counter
import json
from pathlib import Path
from statistics import median


GROUPS = ("overall", "short", "medium", "long")
MODELS = ("moonshine", "nemotron", "qwen")


def group_summary(quality_rows):
    """Pool word edits and internal punctuation events across comparable files."""
    edits = Counter()
    for row in quality_rows:
        edits.update(row["edits"])
    words = sum(row["words"] for row in quality_rows)
    return {"words": words, "edits": dict(edits), "wer": edits.total() / words if words else None,
            "boundary_missed": sum(row["boundary_missed"] for row in quality_rows),
            "boundary_extra": sum(row["boundary_extra"] for row in quality_rows)}


def collect(folder, models):
    """Reject transcript matrices that pair different bytes for the same voice."""
    runs = {model: {} for model in models}
    for path in sorted(folder.glob("*.json")):
        if path.name == "summary.json":
            continue
        row = json.loads(path.read_text(encoding="utf-8"))
        model = row.get("model")
        if model in runs:
            runs[model][row["voice"]] = row
    comparable = sorted(set.intersection(*(set(voices) for voices in runs.values())))
    for voice in comparable:
        if len({runs[model][voice]["audio_sha256"] for model in models}) != 1:
            raise ValueError(f"Mismatched WAV bytes for {voice}")
    if not comparable:
        raise ValueError("No voice has a result from every selected model")
    return runs, comparable


def aggregate(folder, models):
    runs, comparable = collect(folder, models)
    results = {}
    for model in models:
        rows = [runs[model][voice] for voice in comparable]
        results[model] = {
            "quality": {group: group_summary([row["quality"]["overall"] if group == "overall"
                                              else row["quality"]["by_length"][group] for row in rows])
                        for group in GROUPS},
            "first_text_median_across_files_s": median([row["performance"]["first_text_s"] for row in rows
                                                       if row["performance"]["first_text_s"] is not None])
            if any(row["performance"]["first_text_s"] is not None for row in rows) else None,
            "worst_feed_lag_s": max(row["performance"]["feed_lag"]["max_s"] for row in rows),
            "peak_rss_mib": max(row["performance"]["peak_sampled_rss_mib"] for row in rows),
            "mean_cpu_pct_by_voice": {row["voice"]: row["performance"]["mean_host_capacity_pct"] for row in rows},
        }
    return {"comparable_voices": comparable, "all_available_voices": {m: sorted(runs[m]) for m in models},
            "models": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--model", action="append", choices=MODELS)
    args = parser.parse_args()
    report = aggregate(args.folder, tuple(dict.fromkeys(args.model or MODELS)))
    text = json.dumps(report, indent=2) + "\n"
    (args.folder / "summary.json").write_text(text, encoding="utf-8")
    print(text, end="")


if __name__ == "__main__":
    main()
