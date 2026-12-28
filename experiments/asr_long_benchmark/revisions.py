"""Measure edits of displayed word occurrences and replay causal caption policies."""

from collections import Counter, defaultdict
from difflib import SequenceMatcher
import re

from score import summarize_seconds


WORD = re.compile(r"\d+(?:[.,:/]\d+)+|[^\W_]+(?:[’'\-][^\W_]+)*", re.UNICODE)
POLICIES = ("direct", "hold-last", "confirm-two")


def common_prefix(left, right):
    for index, (before, after) in enumerate(zip(left, right)):
        if before != after:
            return index
    return min(len(left), len(right))


def projected_events(trace, policy="direct"):
    """Emit raw text projections in time order using only callbacks up to each event.

    An occurrence keeps its line ID when Moonshine completes the line. For the
    two-update policy, duplicate callbacks in a pass provide one confirmation.
    No earlier callback in a pass is observable to the simulated frontend;
    it sees the latest callback for each line once the pass returns.
    """
    if policy not in POLICIES:
        raise ValueError(f"Unknown policy: {policy}")
    by_request = defaultdict(dict)
    for event in trace["events"]:
        by_request[event["request"]][event["line_id"]] = event

    displayed, order, previous = {}, {}, {}

    def emit(line, request, final=False):
        uid = line["line_id"]
        text = line["text"].strip()
        order[uid] = line["start_s"]
        clock = request["end_s"]
        audio = request["audio_end_s"]
        words = list(WORD.finditer(text))
        if not final and not line["complete"] and policy != "direct":
            if policy == "hold-last":
                text = text[:words[-1].start()].rstrip() if words else ""
            else:
                tokens = [word.group() for word in words]
                last_audio, last_tokens, confirmed = previous.get(uid, (-1, [], 0))
                if audio > last_audio:
                    confirmed = common_prefix(last_tokens, tokens)
                    previous[uid] = audio, tokens, confirmed
                if confirmed < len(words):
                    text = text[:words[confirmed].start()].rstrip()
        if displayed.get(uid, "") == text:
            return None
        displayed[uid] = text
        cumulative = " ".join(displayed[key] for key in sorted(displayed, key=lambda key: (order[key], key))
                              if displayed[key])
        return {"wall_s": clock, "audio_end_s": audio, "text": cumulative,
                "line_id": uid, "line_text": text}

    for index, request in enumerate(trace["requests"]):
        for line in by_request[index].values():
            event = emit(line, request)
            if event:
                yield event
    for line in trace["final"]:
        event = emit(line, trace["requests"][-1], final=True)
        if event:
            yield event


def edit_operations(previous, current):
    """Align adjacent word sequences, preserving the oldest common prefix.

    Remaining contiguous replacement spans pair words in order. Surplus words
    count as internal inserts only when some old words follow the insertion.
    """
    prefix = common_prefix(previous, current)
    matcher = SequenceMatcher(None, previous[prefix:], current[prefix:], autojunk=False)
    for kind, left, left_end, right, right_end in matcher.get_opcodes():
        yield kind, left + prefix, left_end + prefix, right + prefix, right_end + prefix


def punctuation_gaps(text):
    """Compare punctuation in each gap between lexical words, ignoring space."""
    return [re.sub(r"\s+", "", gap) for gap in WORD.split(text)]


def revisions(events, duration_s):
    """Score adjacent line versions without using the reference or final hypothesis.

    Input must include all states for a line, with scrolling and completion
    represented by a stable line ID. Without IDs the snapshots are treated as
    one cumulative text, as in the archived TASK_002 traces.
    """
    active, previous_text = {}, {}
    exposed = 0
    retired = set()
    changes = []
    counts = Counter()
    affected_events = 0

    def appearance(word, now):
        nonlocal exposed
        exposed += 1
        return (word, now, exposed)

    for event in events:
        uid = event.get("line_id")
        old = active.get(uid, [])
        before = previous_text.get(uid, "")
        after = event.get("line_text", event["text"])
        if before == after:
            continue
        now = event["wall_s"]
        words = WORD.findall(after)
        previous = [word.casefold() for word, _, _ in old]
        current = [word.casefold() for word in words]
        prefix = common_prefix(previous, current)
        updated = []
        case_edits = 0
        event_changes = []

        def keep(i, j):
            nonlocal case_edits
            word, since, identity = old[i]
            case_edits += word != words[j]
            updated.append((words[j], since, identity))

        def change(kind, i, j=None):
            if kind == "insert":
                word, age = None, None
            else:
                word, since, identity = old[i]
                retired.add(identity)
                age = now - since
            event_changes.append({"kind": kind, "old": word,
                                  "new": words[j] if j is not None else None,
                                  "depth": len(old) - i, "age_s": age})

        for index in range(prefix):
            keep(index, index)
        for kind, a, b, c, d in edit_operations(previous, current):
            if kind == "equal":
                for i, j in zip(range(a, b), range(c, d)):
                    keep(i, j)
                continue
            paired = min(b - a, d - c)
            for offset in range(paired):
                change("replace", a + offset, c + offset)
            for i in range(a + paired, b):
                change("delete", i)
            for j in range(c + paired, d):
                if b < len(old):
                    change("insert", b, j)
            updated.extend(appearance(word, now) for word in words[c:d])

        assert [word for word, _, _ in updated] == words
        active[uid], previous_text[uid] = updated, after
        counts["case_words"] += case_edits
        if previous == current:
            counts["punctuation_only"] += punctuation_gaps(before) != punctuation_gaps(after)
            counts["newline_only"] += before.split() == after.split() and before.splitlines() != after.splitlines()
        if event_changes:
            affected_events += 1
            counts.update(change["kind"] for change in event_changes)
            changes.append({"wall_s": now, "audio_end_s": event["audio_end_s"],
                            "before": before, "after": after, "line_id": uid,
                            "edits": event_changes})

    edits = [edit for change in changes for edit in change["edits"]]
    ages = [edit["age_s"] for edit in edits if edit["age_s"] is not None]
    depths = summarize_seconds([max(edit["depth"] for edit in row["edits"]) for row in changes])
    final_words = sum(map(len, active.values()))
    return {"final_words": final_words, "exposed": exposed, "retired": len(retired),
            "retired_pct": 100 * len(retired) / exposed if exposed else None,
            "counts": {key: counts[key] for key in
                       ("replace", "delete", "insert", "case_words", "punctuation_only", "newline_only")},
            "per_100": {key: 100 * counts[key] / final_words if final_words else None
                        for key in ("replace", "delete", "insert")},
            "revision_events": affected_events, "events_per_min": 60 * affected_events / duration_s if duration_s else None,
            "edits_per_100": 100 * len(edits) / final_words if final_words else None,
            "age": summarize_seconds(ages), "depth_p95": depths["p95_s"] if depths else None,
            "depth_max": depths["max_s"] if depths else None,
            "age_over": {str(limit): sum(age > limit for age in ages) for limit in (0.5, 1, 2)},
            "changes": changes}
