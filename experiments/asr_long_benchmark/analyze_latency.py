"""Analyze archived and new Moonshine traces without overwriting TASK_002 evidence."""

import argparse
from bisect import bisect_right
from collections import defaultdict
from difflib import SequenceMatcher
import gzip
import hashlib
import json
from pathlib import Path
from statistics import median

from revisions import POLICIES, common_prefix, projected_events, revisions
from score import align, summarize_seconds, tokenize
from word_latency import TIME_MARGIN_S, visibility, word_windows


VOICES = ("nastasia", "ernesto", "english_us", "english_indian_accent")


def read_gzip(path):
    with gzip.open(path, "rt", encoding="utf-8") as source:
        return json.load(source)


def load_windows(assets, voice, reference):
    """Require the provider timestamps and the saved hash for the same utterance."""
    if voice not in VOICES[:2]:
        return None
    timing = json.loads((assets / f"{voice}.timing.json").read_text(encoding="utf-8"))
    if hashlib.sha256(reference.encode()).hexdigest() != timing["reference_sha256"]:
        raise ValueError(f"Reference text does not match timestamps for {voice}")
    saved = json.loads((assets / f"{voice}.elevenlabs_alignment.json").read_text(encoding="utf-8"))
    return word_windows(reference, saved["alignment"])


def current_matches(expected, starts, event):
    """Map a snapshot only against reference words already possible at its audio frontier."""
    available = bisect_right(starts, event["audio_end_s"] + TIME_MARGIN_S)
    heard = expected[:available]
    visible, _ = tokenize(event["text"])
    prefix = common_prefix(heard, visible)
    matcher = SequenceMatcher(None, heard[prefix:], visible[prefix:], autojunk=False)
    return set(range(prefix)) | {
        prefix + index for block in matcher.get_matching_blocks()
        for index in range(block.a, block.a + block.size)
    }


def causal_visibility(windows, events, eligible):
    """Get first and last-return times with no final text in the online match.

    The final scoring alignment restricts the reported cohort by index after
    all snapshot matches have been computed.
    """
    expected = [row["word"] for row in windows]
    starts = [row["start_s"] for row in windows]
    first, stable = {}, {}
    for event in events:
        matching = current_matches(expected, starts, event)
        for index in stable.keys() - matching:
            del stable[index]
        for index in matching:
            first.setdefault(index, event["wall_s"])
            stable.setdefault(index, event["wall_s"])
    matches = [
        {"reference_word_index": index + 1, **windows[index],
         "first_s": first[index] - windows[index]["end_s"],
         "stable_s": stable[index] - windows[index]["end_s"]}
        for index in sorted(stable.keys() & eligible)
    ]
    return word_metrics(matches)


def word_metrics(matches):
    gaps = [{**row, "gap_s": row["stable_s"] - row["first_s"]} for row in matches
            if row["stable_s"] > row["first_s"]]
    return {"first": summarize_seconds([row["first_s"] for row in matches]),
            "stable": summarize_seconds([row["stable_s"] for row in matches]),
            "n": len(matches), "positive": len(gaps),
            "positive_examples": sorted(gaps, key=lambda row: row["gap_s"], reverse=True)[:5],
            "matches": matches}


def archived_report(assets, reference, windows):
    """Recalculate the historical metric and score every adjacent archived text state."""
    reports = []
    for voice in VOICES:
        run_id = f"moonshine.{voice}"
        base = assets / "results" / run_id
        trace = read_gzip(Path(f"{base}.events.json.gz"))
        meta = json.loads(Path(f"{base}.json").read_text(encoding="utf-8"))
        text = Path(f"{base}.txt").read_text(encoding="utf-8").strip()
        events = trace["events"]
        report = {"voice": voice, "mode": "archive", "policy": "direct", "final": text,
                  "perform": meta["performance"], "audio_s": meta["performance"]["audio_s"],
                  "wer": meta["quality"]["overall"]["wer"], "revisions": revisions(events, meta["performance"]["audio_s"])}
        if windows[voice]:
            legacy = visibility(windows[voice], text, events)
            report["legacy"] = word_metrics(legacy["matches"])
            report["causal"] = causal_visibility(windows[voice], events,
                                                  {row["reference_word_index"] - 1 for row in legacy["matches"]})
            report["reference_words"] = len(windows[voice])
        reports.append(report)
    return reports


def gap_stats(rows, key):
    return summarize_seconds([right[key] - left[key] for left, right in zip(rows, rows[1:])])


def callback_changes(callbacks):
    """Count typed callbacks that change a line, including revisions after completion."""
    text, completed = {}, set()
    changes = after_completion = 0
    for row in callbacks:
        uid = row["line_id"]
        current = row["text"].strip()
        if current != text.get(uid, ""):
            changes += 1
            after_completion += uid in completed
            text[uid] = current
        if row["complete"]:
            completed.add(uid)
    return {"text_changes": changes, "changes_after_completion": after_completion}


def new_report(trace, reference, windows, policies):
    """Compare projection policies from one instrumented runtime trace."""
    cfg = trace["configuration"]
    voice = cfg["voice"]
    final = " ".join(line["text"].strip() for line in trace["final"] if line["text"].strip())
    full_final, _ = tokenize(final)
    timeline = windows[voice]
    duration = trace["audio_s"]
    if timeline:
        # Keep terminal fragment handling explicit for the short screening WAVs.
        expected = [word["word"] for word in timeline if cfg["limit_s"] is None or word["end_s"] <= duration]
    elif cfg["limit_s"] is not None:
        raise ValueError(f"Cannot score a partial reference without word timing for {voice}")
    else:
        expected, _ = tokenize(reference)
    edits, exact, _ = align(expected, full_final)
    feed = [request for request in trace["requests"] if request["phase"] == "feed"]
    arrival_lags = [arrived - target for target, arrived, _ in trace["blocks"]]
    callback_stats = callback_changes(trace["events"])
    reports = []
    for policy in policies:
        events = list(projected_events(trace, policy))
        if events and events[-1]["text"] != final:
            raise ValueError(f"Projection did not deliver the final utterance for {voice}: {cfg}, {policy}")
        report = {**cfg, "policy": policy, "audio_s": duration, "final": final, "wer": len(edits) / len(expected),
                  "reference_words": len(expected), "correct_final_words": len(exact),
                  "first_text_s": events[0]["wall_s"] if events else None,
                  "perform": trace["performance"], "arrival_lag": summarize_seconds(arrival_lags),
                  "end_lag_s": arrival_lags[-1], "requests": len(feed), "callbacks": len(trace["events"]),
                  "callback_changes": callback_stats, "request_wall_gap": gap_stats(feed, "start_s"),
                  "projection_changes": len(events), "request_audio_gap": gap_stats(feed, "audio_end_s"),
                  "engine_time": summarize_seconds([row["engine_s"] for row in feed]),
                  "request_time": summarize_seconds([row["end_s"] - row["start_s"] for row in feed]),
                  "projection_gap": gap_stats(events, "wall_s"),
                  "revisions": revisions(events, duration)}
        if timeline:
            report["causal"] = causal_visibility(timeline, events, {index - 1 for index in exact})
        reports.append(report)
    return reports


def add_common_positions(reports):
    """Use intersections per voice and source length so harder words cannot disappear."""
    groups = defaultdict(list)
    for row in reports:
        if "causal" in row:
            groups[row["voice"], row.get("limit_s"), row["mode"] == "archive"].append(row)
    for group in groups.values():
        keys = set.intersection(*[{word["reference_word_index"] for word in row["causal"]["matches"]}
                                  for row in group])
        for row in group:
            matches = [word for word in row["causal"]["matches"] if word["reference_word_index"] in keys]
            summary = word_metrics(matches)
            del summary["matches"]
            row["common"] = summary


def summarize_runs(reports):
    """Return per-voice medians and observed run-to-run ranges for the report."""
    groups = defaultdict(list)
    for row in reports:
        key = (row.get("arch", "medium"), row["mode"], row["voice"], row.get("limit_s"), row["policy"])
        groups[key].append(row)

    def pack(values):
        usable = [value for value in values if value is not None]
        if usable:
            return {"median": median(usable), "min": min(usable), "max": max(usable)}
        return None

    def metric(rows, *path):
        def value(row):
            for key in path:
                row = row.get(key, None) if isinstance(row, dict) else None
            return row
        return pack([value(row) for row in rows])

    output = []
    for (arch, mode, voice, limit_s, policy), rows in groups.items():
        entry = {"arch": arch, "mode": mode, "voice": voice, "limit_s": limit_s, "policy": policy,
                 "rounds": len(rows)}
        for label, path in {
            "first_p50_s": ("common", "first", "p50_s"), "first_p95_s": ("common", "first", "p95_s"),
            "stable_p50_s": ("common", "stable", "p50_s"), "stable_p95_s": ("common", "stable", "p95_s"),
            "common_words": ("common", "n"), "matched_words": ("causal", "n"),
            "wer": ("wer",), "cpu_pct": ("perform", "mean_host_capacity_pct"),
            "rss_mib": ("perform", "peak_sampled_rss_mib"), "feed_lag_p95_s": ("arrival_lag", "p95_s"),
            "end_lag_s": ("end_lag_s",), "request_gap_p50_s": ("request_audio_gap", "p50_s"),
            "request_wall_gap_p50_s": ("request_wall_gap", "p50_s"),
            "engine_p50_s": ("engine_time", "p50_s"), "requests": ("requests",),
            "callback_text_changes": ("callback_changes", "text_changes"),
            "changes_after_completion": ("callback_changes", "changes_after_completion"),
            "projection_changes": ("projection_changes",),
            "first_text_s": ("first_text_s",), "edits_per_100": ("revisions", "edits_per_100"),
            "edits_over_500ms": ("revisions", "age_over", "0.5"),
            "edits_over_1s": ("revisions", "age_over", "1"),
            "revision_events_per_min": ("revisions", "events_per_min"),
            "edited_age_p50_s": ("revisions", "age", "p50_s"),
            "edited_age_p95_s": ("revisions", "age", "p95_s"),
            "edited_age_max_s": ("revisions", "age", "max_s"),
            "depth_p95": ("revisions", "depth_p95"), "depth_max": ("revisions", "depth_max")
        }.items():
            entry[label] = metric(rows, *path)
        output.append(entry)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", type=Path, default=Path("docs/reports/assets/asr_long_benchmark"))
    parser.add_argument("--traces", type=Path, action="append", default=[])
    parser.add_argument("--archive", action="store_true")
    parser.add_argument("--policies", choices=POLICIES, nargs="+", default=["direct"])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--summary", type=Path, help="Optional compact per-voice medians and ranges")
    args = parser.parse_args()
    lines = (args.assets / "reference.txt").read_text(encoding="utf-8").splitlines()
    reference = " ".join(line.strip() for line in lines if line.strip())
    windows = {voice: load_windows(args.assets, voice, reference) for voice in VOICES}
    reports = archived_report(args.assets, reference, windows) if args.archive else []
    for folder in args.traces:
        for path in sorted(folder.glob("*.json.gz")):
            reports.extend(new_report(read_gzip(path), reference, windows, args.policies))
    add_common_positions(reports)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(args.output, "wt", encoding="utf-8") as output:
        json.dump(reports, output, separators=(",", ":"), ensure_ascii=False)
    if args.summary:
        args.summary.parent.mkdir(parents=True, exist_ok=True)
        args.summary.write_text(json.dumps(summarize_runs(reports), indent=2) + "\n", encoding="utf-8")
    for report in reports:
        age = report["revisions"]["age"]
        words = report.get("common", {}).get("first")
        edit_rate = report["revisions"]["edits_per_100"]
        print(report["mode"], report["voice"], report.get("round", "-"), report["policy"],
              f"p50/p95={words['p50_s']:.3f}/{words['p95_s']:.3f}s" if words else "no word timing",
              f"WER={100 * report['wer']:.2f}%", f"edits/100={edit_rate:.2f}" if edit_rate is not None else "no words",
              f"age95={age['p95_s']:.3f}s" if age else "no revisions",
              f"CPU={report['perform']['mean_host_capacity_pct']:.2f}%")


if __name__ == "__main__":
    main()
