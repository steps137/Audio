"""Regression cases from the handoff, driven by virtual monotonic nanoseconds."""

import unittest

from .stabilizer import Observation, Settings, Stabilizer, WAIT_NS


class StabilizerTests(unittest.TestCase):
    def setUp(self):
        self.state = Stabilizer()
        self.now = 0

    def feed(self, text, final=False):
        self.now += WAIT_NS // 10
        self.state.observe([Observation(1, 0, text, final)], self.now / WAIT_NS, self.now)
        view = self.state.lines[0]
        return view.top, view.tail

    def test_handoff_sequence_never_shows_a_word_in_both_panes(self):
        self.state = Stabilizer(Settings(timer=False))
        for text, top, tail in [
            ('We are looking', '', 'We are'),
            ('We are looking forward', 'We are looking', ''),
            ('We are looking for someone', 'We are looking', 'for'),
            ('We are looking for someone with', 'We are looking', 'for someone'),
            ('We are looking for someone with experience', 'We are looking for someone with', ''),
            ('We are looking for someone with extensive experience', 'We are looking for someone with', 'extensive'),
        ]:
            with self.subTest(text=text):
                self.assertEqual(self.feed(text), (top, tail))
        self.assertEqual(self.feed('We are looking for someone with extensive experience.', True),
                         ('We are looking for someone with extensive experience.', ''))

    def test_timer_during_pause_and_shorter_final(self):
        self.feed('We should now')
        self.feed('We should then')
        deadline = self.state.deadline_ns
        self.assertEqual(deadline, self.now + WAIT_NS)
        self.assertEqual(self.state.tick(deadline - 1), ())
        self.assertEqual(self.state.tick(deadline)[0].top, 'We should')
        self.now = deadline
        self.assertEqual(self.feed('Yes.', True), ('Yes.', ''))
        self.assertEqual(self.feed('Yes.', True), ('Yes.', ''))
        self.assertEqual(self.state.tick(self.now + WAIT_NS), ())

    def test_pending_phrase_resets_on_insertion_and_discards_on_failure(self):
        self.feed('We should now')
        self.feed('We should then')
        first = self.state.deadline_ns
        self.feed('Actually we should then')
        self.assertIsNone(self.state.deadline_ns)
        self.feed('Actually we should instead')
        self.assertEqual(self.state.lines[0].top, 'Actually we should')
        self.state.discard_active()
        self.assertEqual(self.state.tick(first), ())
        self.assertEqual(self.state.lines, ())
        self.assertIsNone(Stabilizer().deadline_ns)

    def test_pending_timer_is_canceled_by_completion_and_failure(self):
        for finish in (True, False):
            self.state = Stabilizer()
            self.feed('We should now')
            self.feed('We should then')
            due = self.state.deadline_ns
            if finish:
                self.feed('We will.', True)
            else:
                self.state.discard_active()
            self.assertIsNone(self.state.deadline_ns)
            self.assertEqual(self.state.tick(due), ())

    def test_batch_duplicates_case_and_punctuation_do_not_confirm(self):
        self.state.observe([Observation(1, 0, 'We do go away'), Observation(1, 0, "We don't go home"),
                            Observation(2, 10, 'My second line')], 1, 1)
        self.state.observe([Observation(1, 0, "WE don't go, home.")], 2, 2)
        self.state.observe([Observation(1, 0, "We don't go here")], 2, 3)
        self.assertEqual([line.top for line in self.state.lines], ['', ''])
        self.state.observe([Observation(1, 0, "We don't go at 3:30"), Observation(2, 10, 'My second line continues')],
                           3, 4)
        self.assertEqual([line.top for line in self.state.lines], ["We don't go", 'My second line'])
        self.assertEqual(self.state.lines[0].tail, 'at')

    def test_insert_and_delete_hide_only_one_row_until_in_place_correction(self):
        self.state = Stabilizer(Settings(timer=False))
        self.state.observe([Observation(2, 10, 'Other words remain')], 0.01, 1)
        self.feed('We are looking forward right')
        self.assertEqual(self.feed('We are looking forward today'), ('We are looking forward', ''))
        self.feed('We are really looking forward to going')
        self.assertTrue(self.state.lines[0].tail_hidden)
        self.assertEqual(self.state.lines[1].tail, 'Other words')
        self.feed('We are looking for someone with strong technical')
        self.assertEqual(self.state.lines[0].top, 'We are looking forward')
        self.assertEqual(self.state.lines[0].tail, '')
        self.assertEqual(self.feed('We are looking for someone with strong technical skills'),
                         ('We are looking for someone with strong technical', ''))

    def test_repeated_words_three_confirmations_and_punctuation(self):
        self.state = Stabilizer(Settings(confirmations=3, portion=1))
        self.feed("“No, no, no at 3:30 today")
        self.feed("“No, no, no at 3:30 tomorrow")
        self.assertEqual(self.state.lines[0].top, '')
        self.assertEqual(self.feed("“No, no, no at 3:30 on Monday"),
                         ("“No, no, no at 3:30", "on"))

    def test_three_confirmations_require_three_distinct_sequences(self):
        self.state = Stabilizer(Settings(confirmations=3, portion=1))
        self.feed('We have time today')
        self.feed('We have time later')
        self.assertEqual(self.feed('We have time today')[0], '')
        self.assertEqual(self.feed('We have time tomorrow')[0], 'We have time')
