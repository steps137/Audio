"""Regression checks for source alignment, queue freshness and session boundaries."""

from queue import Queue
from threading import Event
import unittest

from .stabilizer import LineView
from .translation import TranslationController, plan_fragments


def line(text, number=1, final=False, tail=''):
    return LineView(number, float(number), text, tail, final)


class TranslationTests(unittest.TestCase):
    def setUp(self):
        self.results = Queue()

    def controller(self, translate=None, **options):
        class Translator:
            def translate(self, english):
                return translate(english) if translate else 'RU ' + english

        controller = TranslationController(Translator, self.results.put, **options)
        self.addCleanup(controller.close)
        return controller

    def accept(self, controller):
        result = self.results.get(timeout=3)
        self.assertTrue(controller.accept(result))
        return result

    def test_multiple_sentences_protect_abbreviations_and_decimals(self):
        source = 'Dr. Smith uses example.com and version 2.5. The fee is $0.15. A. B. Carter confirms.'
        blocks = plan_fragments([line(source, final=True)])
        self.assertEqual([item.english for item in blocks], [
            'Dr. Smith uses example.com and version 2.5.', 'The fee is $0.15.', 'A. B. Carter confirms.',
        ])
        for item in blocks:
            row, start, end = item.spans[0]
            self.assertEqual((row, source[start:end]), (1, item.english))

    def test_condition_stays_open_across_final_line(self):
        controller = self.controller()
        controller.update((line('We can deploy on Friday', final=True),))
        self.accept(controller)
        self.assertEqual(controller.blocks[0].state, 'preview')
        controller.update((line('only if the rollback test passes.', 2, True),))
        self.assertTrue(controller.draining)
        self.accept(controller)
        self.assertEqual([(block.english, block.state) for block in controller.blocks], [
            ('We can deploy on Friday only if the rollback test passes.', 'ready'),
        ])
        self.assertEqual(controller.blocks[0].source_map, ((1, 0, 23, 0), (2, 0, 33, 24)))
        self.assertFalse(controller.draining)

    def test_split_decimal_can_change_a_final_row_boundary(self):
        controller = self.controller()
        controller.update((line('The total was 12.', final=True),))
        self.accept(controller)
        controller.update((line('50 per item.', 2, True),))
        self.accept(controller)
        self.assertEqual([block.english for block in controller.blocks], ['The total was 12.50 per item.'])

    def test_provisional_period_disappears(self):
        controller = self.controller()
        controller.update((line('They ran. Three tests', tail=' unreleased'),))
        self.accept(controller)
        self.accept(controller)
        controller.update((line('They ran three tests.', final=True),))
        self.assertEqual(len(controller.blocks), 1)
        self.assertEqual(controller.blocks[0].state, 'updating')
        self.assertIsNone(controller.blocks[0].russian)
        self.accept(controller)
        self.assertEqual(controller.blocks[0].english, 'They ran three tests.')

    def test_shorter_final_hides_only_corrected_phrase(self):
        controller = self.controller()
        controller.update((line('The launch started.', 1, True), line('The engine weighs 15 pounds', 2)))
        self.accept(controller)
        self.accept(controller)
        controller.update((line('The engine weighs 50.', 2, True),))
        stable, changed = controller.blocks
        self.assertEqual((stable.russian, stable.state), ('RU The launch started.', 'ready'))
        self.assertEqual((changed.russian, changed.state), (None, 'updating'))
        controller.finish()
        self.accept(controller)
        self.assertEqual(controller.blocks[1].russian, 'RU The engine weighs 50.')

    def test_coalesces_updates_and_shows_useful_first_reply(self):
        release = Event()
        entered = Event()
        calls = []

        def slow(source):
            calls.append(source)
            if source == 'Initial words':
                entered.set()
                release.wait(timeout=3)
            return source

        controller = self.controller(slow)
        self.addCleanup(release.set)
        controller.update((line('Initial words'),))
        self.assertTrue(entered.wait(timeout=3))
        controller.update((line('Initial words become'),))
        controller.update((line('Initial words become useful.'), line('Separate final.', 2, True)))
        release.set()
        first = self.accept(controller)
        self.assertEqual((controller.blocks[0].russian, controller.blocks[0].state), ('Initial words', 'preview'))
        self.accept(controller)
        self.accept(controller)
        self.assertFalse(controller.accept(first))
        self.assertEqual(calls, ['Hello.', 'Initial words', 'Initial words become useful.', 'Separate final.'])

    def test_old_epoch_cannot_change_new_session_with_same_line_id(self):
        controller = self.controller()
        controller.update((line('An old phrase'),))
        previous = self.results.get(timeout=3)
        controller.reset()
        controller.update((line('A new phrase'),))
        self.assertFalse(controller.accept(previous))
        self.accept(controller)
        self.assertEqual(controller.blocks[0].russian, 'RU A new phrase')

    def test_final_only_keeps_english_present_and_translates_on_finish(self):
        controller = self.controller(final_only=True)
        controller.update((line('A short phrase'),))
        self.assertEqual(controller.blocks[0].english, 'A short phrase')
        self.assertTrue(self.results.empty())
        controller.update((line('A short phrase', final=True),))
        controller.finish()
        self.accept(controller)
        self.assertEqual(controller.blocks[0].state, 'ready')

    def test_retry_preserves_pending_final_blocks(self):
        unavailable = True

        def translate(english):
            if unavailable:
                raise RuntimeError('Missing weights')
            return english

        controller = self.controller(translate)
        controller.update((line('One sentence. Another sentence.', final=True),))
        self.accept(controller)
        self.assertEqual([block.state for block in controller.blocks], ['error', 'error'])
        unavailable = False
        controller.retry()
        self.accept(controller)
        self.accept(controller)
        self.assertEqual([block.state for block in controller.blocks], ['ready', 'ready'])


if __name__ == '__main__':
    unittest.main()
