"""Expected results for hand-constructed caption updates and word alignments."""

import unittest

from analyze_latency import causal_visibility, current_matches
from revisions import projected_events, revisions


def states(*texts):
    return [{"wall_s": float(index), "audio_end_s": float(index), "text": text}
            for index, text in enumerate(texts)]


class RevisionTests(unittest.TestCase):
    def test_replacement_followed_by_append(self):
        result = revisions(states("We are looking forward", "We are looking for",
                                  "We are looking for someone"), 2)
        self.assertEqual(result["revision_events"], 1)
        self.assertEqual(result["counts"]["replace"], 1)
        self.assertEqual(result["counts"]["insert"], 0)
        self.assertEqual(result["exposed"], 6)

    def test_disappearing_word_and_repeat_keep_earlier_occurrence(self):
        result = revisions(states("very", "very very late", "very late"), 2)
        self.assertEqual(result["counts"]["delete"], 1)
        self.assertEqual(result["retired"], 1)
        self.assertEqual(result["changes"][0]["edits"][0]["old"], "very")
        self.assertEqual(result["changes"][0]["edits"][0]["age_s"], 1)

    def test_internal_insertion_and_return_count_each_edit(self):
        result = revisions(states("They will pay", "They will not pay",
                                  "They will now pay", "They will not pay"), 3)
        self.assertEqual(result["counts"]["insert"], 1)
        self.assertEqual(result["counts"]["replace"], 2)
        self.assertEqual(result["retired"], 2)
        self.assertEqual(result["depth_max"], 2)

    def test_number_style_and_case_and_punctuation(self):
        result = revisions(states("Wait 15", "wait 15.", "wait fifteen."), 2)
        self.assertEqual(result["counts"]["replace"], 1)
        self.assertEqual(result["counts"]["case_words"], 1)
        self.assertEqual(result["counts"]["punctuation_only"], 1)

    def test_newline_is_not_a_word_revision(self):
        result = revisions(states("very very late", "very very\nlate"), 1)
        self.assertEqual(result["revision_events"], 0)
        self.assertEqual(result["counts"]["newline_only"], 1)

    def test_line_move_and_new_line_keep_individual_word_ids(self):
        events = states("Good day", "Good day", "Good day again")
        events[0].update(line_id=0, line_text="Good day", region="draft")
        events[1].update(line_id=0, line_text="Good day", region="history")
        events[2].update(line_id=1, line_text="again", region="draft")
        result = revisions(events, 2)
        self.assertEqual(result["revision_events"], 0)
        self.assertEqual(result["exposed"], 3)

    def test_two_update_policy_ignores_duplicate_callbacks_and_flushes(self):
        line = {"line_id": 9, "start_s": 0, "complete": False, "text": "one two"}
        trace = {
            "events": [{**line, "request": 0}, {**line, "request": 0}, {**line, "request": 1}],
            "requests": [{"end_s": 1.1, "audio_end_s": 1}, {"end_s": 1.4, "audio_end_s": 1.3},
                         {"end_s": 1.6, "audio_end_s": 1.3}],
            "final": [{**line, "text": "one two three", "complete": True}],
        }
        direct, held, confirm = (list(projected_events(trace, policy))
                                 for policy in ("direct", "hold-last", "confirm-two"))
        self.assertEqual([row["text"] for row in held], ["one", "one two three"])
        self.assertEqual(direct[0]["wall_s"], 1.1)
        self.assertEqual(confirm[0]["wall_s"], 1.4)
        self.assertEqual(confirm[-1]["text"], "one two three")

    def test_future_identical_word_is_ineligible(self):
        event = {"text": "very very", "audio_end_s": 0.3, "wall_s": 0.4}
        self.assertEqual(current_matches(["very", "very"], [0.1, 0.6], event), {0})

    def test_first_and_last_return_are_distinct(self):
        event_rows = states("pay", "stay", "pay")
        words = [{"word": "pay", "start_s": 0.0, "end_s": 0.0}]
        report = causal_visibility(words, event_rows, {0})
        self.assertEqual(report["positive"], 1)
        self.assertEqual(report["matches"][0]["first_s"], 0)
        self.assertEqual(report["matches"][0]["stable_s"], 2)


if __name__ == "__main__":
    unittest.main()
