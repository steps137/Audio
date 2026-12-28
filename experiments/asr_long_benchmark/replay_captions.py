"""Play a timed fragment of the captions projected from a synthetic test trace."""

import argparse
from pathlib import Path
from time import perf_counter, sleep

from analyze_latency import read_gzip
from revisions import POLICIES, projected_events


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    parser.add_argument("--start", type=float, default=0, help="Start in wall-clock seconds from the WAV origin")
    parser.add_argument("--seconds", type=float, default=15)
    parser.add_argument("--policy", choices=POLICIES, default="direct")
    args = parser.parse_args()
    if args.start < 0 or args.seconds <= 0:
        parser.error("Start must be nonnegative and duration positive")
    trace = read_gzip(args.trace)
    events = list(projected_events(trace, args.policy))
    deadline = args.start + args.seconds
    origin = perf_counter()
    active = {}
    for event in events:
        when = event["wall_s"]
        line = event["line_id"]
        if when < args.start:
            active[line] = event["line_text"]
            continue
        if when > deadline:
            break
        if active:
            tail = [text for text in active.values() if text][-2:]
            print(f"{args.start:7.3f}s  {' | '.join(tail)}", flush=True)
            active.clear()
        sleep(max(0, origin + when - args.start - perf_counter()))
        print(f"{when:7.3f}s  {event['line_text'] or '∅'}", flush=True)


if __name__ == "__main__":
    main()
