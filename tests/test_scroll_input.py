from collections import deque
import unittest
from core.scrolling import WheelLines, history_window


class ScrollTests(unittest.TestCase):
    def test_notches_and_horizontal_only(self):
        wheel = WheelLines()
        self.assertEqual([wheel.take(0, a, 16) for a in (120, 0, -120)], [3, 0, -3])

    def test_partial_angles(self):
        wheel = WheelLines()
        self.assertEqual([wheel.take(0, -10, 16) for _ in range(4)], [0, 0, 0, -1])

    def test_pixel_precedence_and_direction_change(self):
        wheel = WheelLines()
        self.assertEqual([wheel.take(p, 120, 16) for p in (8, -8, 24, 8)], [0, 0, 1, 1])

    def test_history_at_all_offsets(self):
        history = deque(range(5000))
        for offset in range(0, 5002):
            start = max(0, len(history) - offset)
            self.assertEqual(history_window(history, offset, 40), list(range(start, min(start + 40, 5000))))

    def test_empty_history(self):
        self.assertEqual(history_window(deque(), 10, 24), [])
