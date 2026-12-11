from types import SimpleNamespace
import unittest

from memu_cleaner.batch import BatchProgress, duration


def records():
    return [SimpleNamespace(uuid=name, size=number * 1024 * 1024)
            for number, name in enumerate(('a', 'b', 'c'), 1)]


class BatchTests(unittest.TestCase):
    def test_weighted_estimate_and_elapsed_freeze(self):
        batch = BatchProgress('optimize', records(), started_at=100)
        self.assertIsNone(batch.estimate(110))
        self.assertEqual(batch.remaining, 3)
        batch.start_item('a', 100)
        batch.update_progress(50)
        self.assertAlmostEqual(batch.percent, 100 / 6)
        batch.finish_item('a', 'complete', 160)
        self.assertEqual(batch.remaining, 2)
        self.assertEqual(batch.estimate(160), 300)
        batch.start_item('b', 160)
        self.assertEqual(batch.estimate(190), 270)
        batch.finish_item('b', 'no-benefit', 280)
        batch.start_item('c', 280)
        batch.finish_item('c', 'complete', 460)
        batch.finish(460)
        self.assertEqual(batch.remaining, 0)
        self.assertEqual(batch.estimate(999), 0)
        self.assertEqual(batch.elapsed(999), 360)
        self.assertEqual(batch.percent, 100)

    def test_failures_do_not_count_as_cleaned_or_skew_estimates(self):
        batch = BatchProgress('analyze', records(), started_at=0)
        batch.start_item('a', 0)
        batch.finish_item('a', 'failed', 1)
        self.assertEqual(batch.remaining, 3)
        self.assertEqual(batch.pending, 2)
        self.assertEqual(batch.failed, 1)
        self.assertIsNone(batch.estimate(1))
        batch.start_item('b', 1)
        batch.finish_item('b', 'analyzed', 121)
        self.assertEqual(batch.estimate(121), 180)
        batch.start_item('c', 121)
        batch.finish_item('c', 'analyzed', 301)
        batch.finish(301)
        self.assertEqual(batch.completed, 2)
        self.assertEqual(batch.remaining, 1)
        self.assertIsNone(batch.estimate(301))

    def test_slow_active_item_reestimates_and_cancel_retains_remaining(self):
        batch = BatchProgress('optimize', records(), started_at=0)
        batch.start_item('a', 0)
        batch.finish_item('a', 'complete', 10)
        batch.start_item('b', 10)
        self.assertIsNone(batch.estimate(40))
        batch.finish(40, cancelled=True)
        self.assertEqual(batch.state, 'stopped')
        self.assertEqual(batch.remaining, 2)
        self.assertEqual(batch.pending, 2)
        self.assertEqual(batch.elapsed(900), 40)
        self.assertIsNone(batch.estimate(900))

    def test_duration_supports_long_batches(self):
        self.assertEqual(duration(0), '00:00:00')
        self.assertEqual(duration(3661.9), '01:01:01')
        self.assertEqual(duration(100 * 3600), '100:00:00')
