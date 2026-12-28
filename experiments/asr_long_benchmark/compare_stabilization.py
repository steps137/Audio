"""Replay the full TASK_004 Moonshine traces with the production stabilizer.

Run from the repository root. The runner reads archived requests and TASK_002
reference data, needs no audio or UI dependencies, and writes only its output
directory. Replay time represents ASR return and timer events, rather than
delivery to Qt or presentation on screen.
"""

import argparse
from collections import defaultdict
from dataclasses import asdict
import gzip
import json
from pathlib import Path
from statistics import median
import sys

from analyze_latency import VOICES, add_common_positions, causal_visibility, load_windows, read_gzip
from revisions import revisions
from score import align, tokenize

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from captions.stabilizer import Observation, Settings, Stabilizer


NS_PER_SECOND = 1_000_000_000
POLICIES = {
    "final": Settings(final_only=True, timer=False),
    "2x1": Settings(portion=1, timer=False),
    "2x3": Settings(timer=False),
    "2x3-timer": Settings(),
}
EXPECTED_RUNS = {voice: range(1, 4 if voice in VOICES[:2] else 2) for voice in VOICES}
INTERVAL_FIELDS = ("diverged", "tail_hidden")


def replay(trace, settings):
    """Return ordered upper snapshots, per-line edits, frames, and intervals.

    Every ASR pass contributes only its latest callback per line. Timer ticks
    use the audio frontier of the last returned pass; they precede a pass
    returning at the same timestamp. Snapshots are atomic with respect to a
    pass or tick, even when multiple lines change.
    """
    by_request = defaultdict(dict)
    requests = trace["requests"]
    for event in trace["events"]:
        index = event["request"]
        if not 0 <= index < len(requests):
            raise ValueError(f"Unknown ASR request index: {index}")
        by_request[index][event["line_id"]] = event

    stabilizer = Stabilizer(settings)
    upper, edits, frames = [], [], []
    intervals = {field: [] for field in INTERVAL_FIELDS}
    raw, previous, opened = {}, {}, {}
    audio_end_s = 0.0
    timer_ticks = 0

    def capture(changed, observed, now_ns, request_index):
        wall_s = now_ns / NS_PER_SECOND
        metadata = {"wall_s": wall_s, "audio_end_s": audio_end_s, "request": request_index}
        checked = {view.line_id: view for view in changed}
        # The raw draft can change without changing either pane or either flag.
        # Keep those versions while divergent for manual comparison.
        for line_id in observed:
            if line_id in previous and previous[line_id].diverged:
                checked.setdefault(line_id, previous[line_id])
        rows, changed_top = [], []
        for line_id, view in checked.items():
            before = previous.get(line_id)
            top = before.top if before else ""
            if view.top != top:
                changed_top.append(view)
            for field in INTERVAL_FIELDS:
                key = (field, line_id)
                if getattr(view, field):
                    if key not in opened:
                        opened[key] = {**metadata, "line_id": line_id, "line_start_s": view.start_s,
                                       "top": view.top, "draft": raw[line_id]}
                elif key in opened:
                    intervals[field].append({
                        **opened.pop(key), "end_wall_s": wall_s, "end_audio_s": audio_end_s,
                        "end_request": request_index, "end_top": view.top, "end_draft": raw[line_id],
                    })
            rows.append({**asdict(view), "draft": raw[line_id] if view.diverged else None})
            previous[line_id] = view
        if rows:
            frames.append({**metadata, "lines": rows})
        if changed_top or (not upper and request_index == len(requests) - 1):
            text = " ".join(view.top for view in stabilizer.lines if view.top)
            upper.append({**metadata, "text": text})
            edits.extend({**upper[-1], "line_id": view.line_id, "line_text": view.top,
                          "line_start_s": view.start_s} for view in changed_top)

    previous_ns = 0
    for index, request in enumerate(requests):
        now_ns = round(request["end_s"] * NS_PER_SECOND)
        if now_ns < previous_ns or request["audio_end_s"] < audio_end_s:
            raise ValueError(f"ASR request {index} went backwards in time")
        while (due := stabilizer.deadline_ns) is not None and due <= now_ns:
            capture(stabilizer.tick(due), (), due, None)
            if stabilizer.deadline_ns is not None and stabilizer.deadline_ns <= due:
                raise ValueError(f"Timer did not consume its deadline at {due} ns")
            timer_ticks += 1
        observations = by_request[index]
        raw.update((line_id, row["text"].strip()) for line_id, row in observations.items())
        batch = [Observation(row["line_id"], row["start_s"], row["text"], row["complete"])
                 for row in observations.values()]
        audio_end_s = request["audio_end_s"]
        capture(stabilizer.observe(batch, audio_end_s, now_ns), observations, now_ns, index)
        previous_ns = now_ns

    # Treat the independent result returned by Moonshine as an oracle only.
    # Appending it here would hide missing completion callbacks or order bugs.
    expected = [(row["line_id"], row["text"].strip(), row["complete"]) for row in trace["final"]]
    actual = [(view.line_id, view.top, view.final) for view in stabilizer.lines]
    if actual != expected or any(not final for _, _, final in actual) or opened or stabilizer.deadline_ns is not None:
        raise ValueError(f"Final Moonshine transcript did not match: {trace['configuration']}, {settings}")

    # A request with no text change can still leave more reference words
    # available for matching when TASK_004's final causal snapshot is evaluated.
    if upper[-1]["audio_end_s"] < audio_end_s:
        upper.append({**upper[-1], "wall_s": previous_ns / NS_PER_SECOND,
                      "request": len(requests) - 1, "audio_end_s": audio_end_s})
    return upper, edits, frames, intervals, timer_ticks


def interval_totals(rows):
    """Count per-line episodes, their summed duration, and elapsed union seconds."""
    total_s = elapsed_s = elapsed_end_s = 0.0
    for row in sorted(rows, key=lambda row: row["wall_s"]):
        start, end = row["wall_s"], row["end_wall_s"]
        total_s += end - start
        elapsed_s += max(0.0, end - max(elapsed_end_s, start))
        elapsed_end_s = max(elapsed_end_s, end)
    return {"count": len(rows), "line_seconds": total_s, "elapsed_seconds": elapsed_s}


def run_reports(path, trace, reference, windows):
    """Score each policy on the same ASR and retain contexts for manual review."""
    duration = trace["audio_s"]
    expected = [row["word"] for row in windows] if windows else tokenize(reference)[0]
    final = " ".join(row["text"].strip() for row in trace["final"] if row["text"].strip())
    oracle_edits, correct, _ = align(expected, tokenize(final)[0])

    for policy, settings in POLICIES.items():
        upper, edits, frames, intervals, ticks = replay(trace, settings)
        if upper[-1]["text"] != final:
            raise ValueError(f"Final upper snapshot did not match {path.name} in {policy}")
        quality = revisions(edits, duration)
        # TASK_004 returns lexical edit context; attach reproducible pass/line coordinates.
        coordinates = {(row["wall_s"], row["line_id"], row["line_text"]): row for row in edits}
        for change in quality["changes"]:
            source = coordinates[change["wall_s"], change["line_id"], change["after"]]
            change.update(request=source["request"], line_start_s=source["line_start_s"])
        report = {
            **trace["configuration"], "trace": path.name, "policy": policy, "settings": asdict(settings),
            "audio_s": duration, "final_verified": True, "final_lines": len(trace["final"]), "final": final,
            "wer": len(oracle_edits) / len(expected), "correct_final_words": len(correct),
            "upper_updates": len({(row["wall_s"], row["request"]) for row in edits}),
            "upper_line_updates": len(edits), "timer_ticks": ticks,
            "revisions": quality, "intervals": intervals, "frames": frames,
        }
        report["upper_updates_per_min"] = 60 * report["upper_updates"] / duration
        report.update((field, interval_totals(rows)) for field, rows in intervals.items())
        if windows:
            report["causal"] = causal_visibility(windows, upper, {index - 1 for index in correct})
        yield report


def summarize(reports):
    """Combine runs as medians and ranges, preserving the timed cohort size."""
    groups = defaultdict(list)
    for row in reports:
        groups[row["voice"], row["policy"]].append(row)
    output = []
    for (voice, policy), rows in groups.items():
        columns = defaultdict(list)
        for row in rows:
            quality = row["revisions"]
            values = {
                "upper_updates_per_min": row["upper_updates_per_min"], "edits_per_100": quality["edits_per_100"],
                "revision_events_per_min": quality["events_per_min"], "depth_max": quality["depth_max"] or 0,
                "timer_ticks": row["timer_ticks"], "wer": row["wer"],
            }
            values.update((f"edits_over_{seconds}s", quality["age_over"][seconds]) for seconds in ("1", "2"))
            for field in INTERVAL_FIELDS:
                values.update((f"{field}_{key}", value) for key, value in row[field].items())
            if "common" in row:
                common = row["common"]
                values["common_words"] = common["n"]
                for kind in ("first", "stable"):
                    values.update((f"{kind}_{key}", common[kind][key]) for key in ("p50_s", "p95_s"))
            for key, value in values.items():
                columns[key].append(value)
        output.append({"voice": voice, "policy": policy, "rounds": len(rows),
                       **{key: {"median": median(values), "min": min(values), "max": max(values)}
                          for key, values in columns.items()}})
    return output


def demo_fragment(reports):
    """Select a 24-second trace window with a long line and a late default-policy edit."""
    candidates = []
    for row in reports:
        if row["policy"] != "2x3-timer":
            continue
        for change in row["revisions"]["changes"]:
            old_ages = [edit["age_s"] for edit in change["edits"] if edit["age_s"] is not None]
            start = max(0.0, min(change["line_start_s"] - 2, row["audio_s"] - 24))
            if old_ages and len(tokenize(change["before"])[0]) >= 15 and change["wall_s"] <= start + 22:
                candidates.append((max(old_ages), {"trace": row["trace"], "policy": row["policy"],
                                                  "start_s": start, "duration_s": 24, "change": change}))
    return max(candidates, key=lambda item: item[0])[1] if candidates else None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--assets", type=Path, default=Path("docs/reports/assets/asr_long_benchmark"))
    parser.add_argument("--traces", type=Path, default=Path("docs/reports/assets/moonshine_latency/full"))
    parser.add_argument("--output", type=Path, default=Path(".cache/task-006/traces"))
    args = parser.parse_args()

    lines = (args.assets / "reference.txt").read_text(encoding="utf-8").splitlines()
    reference = " ".join(line.strip() for line in lines if line.strip())
    reports = []
    for voice, rounds in EXPECTED_RUNS.items():
        windows = load_windows(args.assets, voice, reference)
        for index in rounds:
            path = args.traces / f"medium.a.{voice}.r{index}.json.gz"
            trace = read_gzip(path)
            cfg = trace["configuration"]
            identity = (cfg["voice"], cfg["round"], cfg["arch"], cfg["mode"], cfg["block_ms"],
                        cfg["interval_ms"], cfg["limit_s"])
            if identity != (voice, index, "medium", "a", 160, 250, None):
                raise ValueError(f"Unexpected trace metadata for {path.name}: {identity}")
            reports.extend(run_reports(path, trace, reference, windows))

    add_common_positions(reports)
    if any(row["common"]["n"] == 0 for row in reports if "common" in row):
        raise ValueError("Timed runs have no common word positions")
    summary = {"finals_verified": len(reports), "by_voice": summarize(reports),
               "demo_fragment": demo_fragment(reports)}
    args.output.mkdir(parents=True, exist_ok=True)
    with gzip.open(args.output / "runs.json.gz", "wt", encoding="utf-8") as stream:
        json.dump(reports, stream, ensure_ascii=False, separators=(",", ":"))
    (args.output / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Verified {len(reports)} final transcripts. Summary: {args.output / 'summary.json'}")


if __name__ == "__main__":
    main()
