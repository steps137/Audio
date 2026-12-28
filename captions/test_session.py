"""Regression checks for discontinuities and the native PCM boundary."""

from contextlib import contextmanager
from pathlib import Path
from threading import Event
from time import perf_counter_ns
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np

from .session import QUEUE_LIMIT, _Buffer, _Moonshine, mono_pcm, run_session


class CaptureBoundaryTests(unittest.TestCase):
    def test_overflow_seals_queue_and_preserves_accepted_audio(self):
        queue = _Buffer(Event())
        for index in range(QUEUE_LIMIT):
            self.assertTrue(queue.offer(bytes([index]), perf_counter_ns()))
        self.assertFalse(queue.offer(b'overflow', perf_counter_ns()))
        self.assertTrue(queue.failure)
        self.assertEqual(queue.backlog()[0], QUEUE_LIMIT)
        self.assertEqual([queue.take()[0] for _ in range(QUEUE_LIMIT)], [bytes([i]) for i in range(QUEUE_LIMIT)])
        self.assertFalse(queue.offer(b'after gap', perf_counter_ns()))
        self.assertIsNone(queue.take())

    def test_stop_does_not_discard_accepted_audio(self):
        stop = Event()
        queue = _Buffer(stop)
        queue.offer(b'accepted', 100)
        stop.set()
        self.assertFalse(queue.offer(b'late', 200))
        self.assertEqual(queue.take(), (b'accepted', 100))
        self.assertFalse(queue.failure)

    def test_pcm_downmix_does_not_sum_with_int16_overflow(self):
        stereo = np.array([[32767, 32767], [16384, -16384], [-32768, -32768]], dtype='<i2')
        samples = mono_pcm(stereo.tobytes(), 2)
        self.assertEqual(samples.dtype, np.float32)
        np.testing.assert_array_equal(samples, [32767 / 32768, 0, -1])

    def test_hypothesis_arrives_before_stop_and_is_finalized_once(self):
        class FakeStream:
            def add_listener(self, listener):
                self.listener = listener

            def add_audio(self, _samples, _rate):
                self.listener(SimpleNamespace(line=SimpleNamespace(line_id=1, text='Previously',
                                                                    is_complete=False, start_time=0)))

            def stop(self):
                return SimpleNamespace(lines=[SimpleNamespace(line_id=1, text='Previously confirmed.',
                                                              is_complete=True, start_time=0)])

        updates = []
        engine = _Moonshine(SimpleNamespace(create_stream=FakeStream), updates.append)
        engine.feed(np.zeros(4, dtype=np.float32), 48_000, 100)
        self.assertEqual(updates[0].provisional, 'Previously')
        self.assertEqual(updates[0].arrived_ns, 100)
        engine.finish()
        self.assertEqual(updates[1].confirmed, ('Previously confirmed.',))
        self.assertEqual(updates[1].provisional, '')
        self.assertEqual(len(updates), 2)

    def test_inactive_capture_is_reported_as_gap_and_resources_close(self):
        from moonshine_voice import Transcriber

        class FakeStream:
            def add_listener(self, _listener):
                pass

            def start(self):
                pass

            def stop(self):
                closed.append('flushed')
                return SimpleNamespace(lines=[])

            def close(self):
                closed.append('stream')

        @contextmanager
        def disconnected(_output, _submit, _fail):
            yield SimpleNamespace(is_active=lambda: False)
            closed.append('source')

        closed, statuses = [], []
        model = SimpleNamespace(create_stream=FakeStream, close=lambda: closed.append('model'))
        with patch('moonshine_voice.Transcriber', autospec=Transcriber, return_value=model):
            run_session(None, Path(__file__).parent, Event(), statuses.append, self.fail, source=disconnected)
        self.assertEqual([status.phase for status in statuses], ['loading', 'waiting', 'finishing', 'lost'])
        self.assertTrue(statuses[-1].gap)
        self.assertIn('прерван Windows', statuses[-1].detail)
        self.assertEqual(closed, ['source', 'flushed', 'stream', 'model'])
