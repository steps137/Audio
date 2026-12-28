"""Protect the shared synthetic input and confirmation-order semantics."""

import unittest

from bench_translation import VOICES, archive_blocks, corpus, latency


class TranslationReplayTest(unittest.TestCase):
    def test_first_confirmed_version_is_kept_in_callback_order(self):
        def event(uid, text, complete, request):
            return {"complete": complete, "line_id": uid, "text": text, "request": request}

        trace = {"requests": [{"end_s": 1, "audio_end_s": 0.9}, {"end_s": 2, "audio_end_s": 1.9}],
                 "events": [event(7, "hypothesis", False, 0), event(8, "confirmed later ID", True, 1),
                            event(7, "confirmed older ID", True, 1), event(8, "revised", True, 1),
                            event(9, "  ", True, 1)],
                 "final": [{"line_id": 10, "text": "flushed", "complete": False}]}
        blocks = list(archive_blocks(trace, "voice"))
        self.assertEqual([8, 7, 10], [block["line_id"] for block in blocks])
        self.assertEqual(["confirmed later ID", "confirmed older ID", "flushed"], [block["text"] for block in blocks])
        self.assertEqual([2, 2, 2], [block["release_s"] for block in blocks])

    def test_corpus_keeps_reference_control_and_all_archive_voices(self):
        rows = list(corpus())
        self.assertEqual(33, sum(row["kind"] == "reference" for row in rows))
        self.assertEqual(19, sum(row["kind"] == "control" for row in rows))
        archive = [row for row in rows if row["kind"] == "archive"]
        self.assertEqual(171, len(archive))
        self.assertEqual(set(VOICES), {row["voice"] for row in archive})
        self.assertEqual(len(rows), len({row["id"] for row in rows}))

    def test_summary_uses_milliseconds(self):
        self.assertEqual({"n": 0}, latency([]))
        self.assertEqual(250.0, latency([0.125, 0.375])["p50_ms"])
        self.assertEqual(375.0, latency([0.125, 0.375])["max_ms"])


if __name__ == "__main__":
    unittest.main()
