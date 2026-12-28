"""Regression checks for scoring boundaries independently of lexical edits."""

import unittest
from unittest.mock import patch

from elevenlabs import NASTASIA_ID, sentence_spans, verify_voices
from score import score
from word_latency import visibility


class ScoreTests(unittest.TestCase):
    def test_merge_has_zero_wer_and_a_missing_boundary(self):
        result = score(["The service recovered.", "The logs were clean."], "The service recovered the logs were clean.")
        self.assertEqual(result["overall"]["wer"], 0)
        self.assertEqual(result["boundaries"]["missing"], [3])

    def test_extra_period_does_not_change_wer(self):
        result = score(["The service recovered."], "The service. Recovered.")
        self.assertEqual(result["overall"]["wer"], 0)
        self.assertEqual(result["boundaries"]["extra"], [2])

    def test_time_and_negation_are_normalized_separately(self):
        result = score(["At seven thirty we could not retry.", "Forty requests passed."],
                       "At 7.30 we could retry. 40 requests passed.")
        self.assertEqual(result["overall"]["edits"], {"deletion": 1})
        self.assertEqual(result["sentences"][0]["edits"][0]["expected"], "not")
        self.assertEqual(result["boundaries"]["correct"], 1)

    def test_regression_is_visible_in_stable_latency(self):
        events = [{"wall_s": 0.9, "text": "The service recovered."},
                  {"wall_s": 1.0, "text": "The device recovered."},
                  {"wall_s": 1.3, "text": "The service recovered."}]
        result = score(["The service recovered."], events[-1]["text"], events, [{"id": 1, "end_s": 0.8}])
        latency = result["sentences"][0]["latency"]
        self.assertAlmostEqual(latency["first_final_prefix_s"], 0.1)
        self.assertAlmostEqual(latency["stable_final_prefix_s"], 0.5)

    def test_elevenlabs_alignment_is_tied_to_exact_text(self):
        lines = ["Yes.", "It did."]
        text = " ".join(lines)
        timing = {"characters": list(text), "character_start_times_seconds": list(range(len(text))),
                  "character_end_times_seconds": list(range(1, len(text) + 1))}
        self.assertEqual(sentence_spans(lines, timing), [{"id": 1, "start_s": 0, "end_s": 3},
                                                        {"id": 2, "start_s": 5, "end_s": 11}])
        self.assertEqual(sentence_spans(["No.", "It did."], timing), [])

    def test_voice_preflight_accepts_verified_alias_and_catalog_spacing(self):
        ernesto_id = "ZwLTvq6uCfb4W00YFl7F"
        expected = [("nastasia", "Nastasia", NASTASIA_ID),
                    ("ernesto", "Ernesto - Mexican-American Accent", ernesto_id)]
        responses = [{"voice_id": NASTASIA_ID, "name": "Ai.Nastasia"},
                     {"voice_id": ernesto_id, "name": "Ernesto -  Mexican-American Accent "}]
        with patch("elevenlabs.api", side_effect=responses):
            verify_voices("dummy", expected)
        responses[1]["voice_id"] = NASTASIA_ID
        with patch("elevenlabs.api", side_effect=responses), self.assertRaises(RuntimeError):
            verify_voices("dummy", expected)

    def test_word_latency_tracks_repeated_occurrences_and_revisions(self):
        words = [{"word": "retry", "start_s": 0.4, "end_s": 0.7},
                 {"word": "retry", "start_s": 1.45, "end_s": 1.7}]
        events = [{"wall_s": 0.8, "audio_end_s": 0.8, "text": "Retry."},
                  {"wall_s": 1.0, "audio_end_s": 1.0, "text": "Repair."},
                  {"wall_s": 1.8, "audio_end_s": 1.8, "text": "Retry. Retry."}]
        result = visibility(words, events[-1]["text"], events)
        self.assertEqual([row["reference_word_index"] for row in result["matches"]], [1, 2])
        first, second = result["matches"]
        self.assertAlmostEqual(first["first_s"], 0.1)
        self.assertAlmostEqual(first["stable_s"], 1.1)
        self.assertAlmostEqual(second["first_s"], 0.1)


if __name__ == "__main__":
    unittest.main()
