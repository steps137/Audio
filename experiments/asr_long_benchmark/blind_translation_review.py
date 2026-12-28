"""Create a masked EN→RU review sheet without displaying the model key."""

import argparse
import json
from pathlib import Path
from random import Random

from bench_translation import write_json


ARCHIVE_CUES = ("without an identity key", "congestion", "empty cache", "availability zones",
                "finance confirmed", "duplicate payments", "ledger", "rollback")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--results", type=Path, nargs="+", required=True)
    parser.add_argument("--sheet", type=Path, required=True)
    parser.add_argument("--key", type=Path, required=True)
    parser.add_argument("--ids", nargs="+", help="Review these input IDs in the supplied order")
    parser.add_argument("--seed", type=int, default=5005)
    args = parser.parse_args()

    runs = {}
    for path in args.results:
        result = json.loads(path.read_text(encoding="utf-8"))
        runs[result["model"]] = {row["id"]: row for row in result["rows"]}
    if len(runs) < 2:
        parser.error("Review needs at least two different models")

    originals = next(iter(runs.values()))
    if args.ids:
        selected = [originals[identifier] for identifier in args.ids]
    else:
        selected = [row for row in originals.values() if row["kind"] == "control"]
        used = set()
        for cue in ARCHIVE_CUES:
            match = next((row for row in originals.values() if row["kind"] == "archive"
                          and cue in row["text"].lower() and row["id"] not in used), None)
            if match:
                used.add(match["id"])
                selected.append(match)

    random = Random(args.seed)
    sheet, key = [], {}
    for row in selected:
        identifier = row["id"]
        order = sorted(runs)
        random.shuffle(order)
        letters = [chr(ord("A") + index) for index in range(len(order))]
        key[identifier] = dict(zip(letters, order))
        alternatives = {}
        for label, model in key[identifier].items():
            example = runs[model][identifier]
            if example["text"] != row["text"]:
                raise ValueError(f"Sources differ for {identifier}")
            alternatives[label] = example["translation"]
        sheet.append({"id": identifier, "source": row["text"], "choices": alternatives})

    write_json(args.sheet, {"seed": args.seed, "items": sheet})
    write_json(args.key, key)


if __name__ == "__main__":
    main()
