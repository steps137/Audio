"""Score lexical edits, sentence punctuation and conservative visibility times."""

from bisect import bisect_left
from collections import Counter
import re


TOKEN = re.compile(r"\d{1,2}[:.]\d{2}(?!\d)|[a-z0-9]+(?:'[a-z]+)?|[.!?]+")
SPELLINGS = {
    "3": "three", "14": "fourteen", "40": "forty", "200": "two hundred",
    "7:30": "seven thirty", "7.30": "seven thirty", "3:30": "three thirty", "3.30": "three thirty",
    "95th": "ninety fifth", "can't": "can not", "cannot": "can not", "couldn't": "could not",
    "didn't": "did not", "wasn't": "was not", "hadn't": "had not", "wouldn't": "would not",
}
BUCKETS = ("short", "medium", "long")
CRITICAL_PHRASES = {
    "names": ("Maya", "Javier", "Elena"),
    "numbers_and_dates": ("seven thirty", "fourteen", "two hundred", "three availability zones",
                          "forty seconds", "three thirty", "Friday", "Monday", "ninety fifth percentile"),
    "negation_and_conditions": ("could no longer", "should have discarded", "without an idempotency key",
                                "was not hiding", "provided that", "could not promise", "no duplicate payments",
                                "without guessing"),
    "technical_terms": ("regional gateway", "certificate rotation", "certificate chain", "handshake",
                        "idempotency key", "sanitized logs", "staging gateway", "connection pools",
                        "availability zones", "latency histogram", "error rate", "reconciliation",
                        "transaction identifier", "ledger", "rollback"),
}


def tokenize(text):
    """Return normalized words and punctuation boundaries in word-gap coordinates."""
    words, boundaries = [], set()
    for token in TOKEN.findall(text.casefold().replace("’", "'")):
        if token[0] in ".!?":
            if words:
                boundaries.add(len(words))
        else:
            words.extend(SPELLINGS.get(token, token).split())
    boundaries.discard(len(words))
    return words, boundaries


def align(expected, actual):
    """Return ordered word edits, exact word matches, and output-gap mapping."""
    distances = [list(range(len(actual) + 1))]
    for i, word in enumerate(expected, 1):
        row = [i]
        previous = distances[-1]
        for j, observed in enumerate(actual, 1):
            row.append(min(previous[j - 1] + (word != observed), previous[j] + 1, row[-1] + 1))
        distances.append(row)

    i, j = len(expected), len(actual)
    moves = []
    while i or j:
        if i and j and distances[i][j] == distances[i - 1][j - 1] + (expected[i - 1] != actual[j - 1]):
            op = "equal" if expected[i - 1] == actual[j - 1] else "substitution"
            moves.append((op, i, j))
            i, j = i - 1, j - 1
        elif i and distances[i][j] == distances[i - 1][j] + 1:
            moves.append(("deletion", i, j))
            i -= 1
        else:
            moves.append(("insertion", i, j))
            j -= 1

    edits, matches, output_gaps = [], {}, {0: 0}
    for op, i, j in reversed(moves):
        if op != "deletion":
            output_gaps[j] = i
        if op == "equal":
            matches[i] = j
        else:
            edits.append({"op": op, "ref": i, "hyp": j,
                          "expected": expected[i - 1] if op != "insertion" else "",
                          "actual": actual[j - 1] if op != "deletion" else ""})
    return edits, matches, output_gaps


def summarize_seconds(values):
    """Summarize observed signed or unsigned seconds using nearest-rank quantiles."""
    if not values:
        return None
    from math import ceil
    values = sorted(values)
    return {"n": len(values), "p50_s": values[ceil(0.50 * len(values)) - 1],
            "p95_s": values[ceil(0.95 * len(values)) - 1], "max_s": values[-1]}


def endings_visibility(sentences, events, actual, matches, timings):
    """Time the visible final-form prefix through each aligned terminal word."""
    prefixes = []
    for event in events:
        snapshot, _ = tokenize(event["text"])
        prefix = 0
        for first, second in zip(snapshot, actual):
            if first != second:
                break
            prefix += 1
        prefixes.append(prefix)

    stable = prefixes.copy()
    for index in range(len(stable) - 2, -1, -1):
        stable[index] = min(stable[index], stable[index + 1])

    for sentence in sentences:
        index = sentence["id"]
        position = matches.get(sentence["end_word"])
        if position is None or index not in timings:
            continue
        end = timings[index]["end_s"]
        first = next((event["wall_s"] for event, prefix in zip(events, prefixes) if prefix >= position), None)
        final = next((event["wall_s"] for event, prefix in zip(events, stable) if prefix >= position), None)
        if first is not None and final is not None:
            sentence["latency"] = {"first_final_prefix_s": first - end, "stable_final_prefix_s": final - end}


def score_critical_phrases(expected, matches, sentence_ends):
    """Check all predefined phrase occurrences, allowing only normalized spellings."""
    result = {}
    for category, phrases in CRITICAL_PHRASES.items():
        items = []
        for phrase in phrases:
            tokens, _ = tokenize(phrase)
            for offset in range(len(expected) - len(tokens) + 1):
                if expected[offset:offset + len(tokens)] != tokens:
                    continue
                found = [matches.get(index) for index in range(offset + 1, offset + len(tokens) + 1)]
                intact = found[0] is not None and found == list(range(found[0], found[0] + len(tokens)))
                items.append({"phrase": phrase, "sentence_id": bisect_left(sentence_ends, offset + 1) + 1,
                              "intact": intact})
        result[category] = {"expected": len(items), "intact": sum(item["intact"] for item in items), "items": items}
    return result


def score(reference, hypothesis, events=(), timings=()):
    """Use one global alignment so mixed ASR sentence lengths cannot inflate WER."""
    expected, sentences = [], []
    for i, sentence in enumerate(reference, 1):
        words, _ = tokenize(sentence)
        if not words:
            raise ValueError(f"Empty sentence {i}")
        start = len(expected) + 1
        length = len(words)
        expected.extend(words)
        band = "short" if length <= 9 else "medium" if length <= 19 else "long"
        sentences.append({"id": i, "reference": sentence, "reference_words": length, "band": band,
                          "start_word": start, "end_word": len(expected), "edits": [], "hypothesis_words": []})
    if not expected:
        raise ValueError("No reference words")

    actual, marks = tokenize(hypothesis)
    edits, matches, output_gaps = align(expected, actual)
    ends = [item["end_word"] for item in sentences]
    expected_marks = set(ends[:-1])
    predicted_marks = Counter(output_gaps[i] for i in marks)
    correct_marks = expected_marks.intersection(predicted_marks)
    missing = sorted(expected_marks - correct_marks)
    extra = sorted((predicted_marks - Counter(correct_marks)).elements())
    for edit in edits:
        index = min(bisect_left(ends, max(1, edit["ref"])), len(ends) - 1)
        sentences[index]["edits"].append(edit)
    for position, word in enumerate(actual, 1):
        index = min(bisect_left(ends, max(1, output_gaps[position])), len(ends) - 1)
        sentences[index]["hypothesis_words"].append(word)
    for row in sentences:
        row["missing_boundary"] = int(row["end_word"] in missing)
        row["extra_boundaries"] = sum(row["start_word"] <= max(1, gap) <= row["end_word"] for gap in extra)
    if events and timings:
        endings_visibility(sentences, events, actual, matches, {row["id"]: row for row in timings})

    def summarize(rows):
        counts = Counter(e["op"] for row in rows for e in row["edits"])
        words = sum(row["reference_words"] for row in rows)
        return {"sentences": len(rows), "words": words, "edits": dict(counts),
                "wer": counts.total() / words if words else None,
                "boundary_missed": sum(row["missing_boundary"] for row in rows),
                "boundary_extra": sum(row["extra_boundaries"] for row in rows),
                "first_sentence_prefix": summarize_seconds([r["latency"]["first_final_prefix_s"] for r in rows
                                                               if "latency" in r]),
                "stable_sentence_prefix": summarize_seconds([r["latency"]["stable_final_prefix_s"] for r in rows
                                                                if "latency" in r])}

    return {"overall": summarize(sentences), "by_length": {band: summarize([r for r in sentences if r["band"] == band])
                                                           for band in BUCKETS},
            "boundaries": {"reference": len(expected_marks), "correct": len(correct_marks),
                           "missing": missing, "extra": extra,
                           "f1": 2 * len(correct_marks) / (len(expected_marks) + len(marks))
                           if expected_marks or marks else None},
            "critical_phrases": score_critical_phrases(expected, matches, ends), "sentences": sentences}
