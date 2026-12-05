import unittest
from core.scrolling import history_position


class HistoryRange(unittest.TestCase):
    def test_endpoints(self):
        for n in (0, 1, 25, 5000):
            self.assertEqual(history_position(n, 0), n)
            self.assertEqual(history_position(n, n), 0)

    def test_roundtrip(self):
        for pos in range(5001):
            self.assertEqual(history_position(5000, history_position(5000, pos)), pos)

    def test_clamp(self):
        self.assertEqual(history_position(10, -1), 10)
        self.assertEqual(history_position(10, 15), 0)
