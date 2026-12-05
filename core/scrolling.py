"""Scroll input and viewport calculations, independent of Qt."""
from fractions import Fraction
from itertools import islice


class WheelLines:
    def __init__(self):
        self.remainder = Fraction(0)

    def take(self, pixels, angle, line_height):
        movement = Fraction(pixels, max(1, line_height)) if pixels else Fraction(angle, 40)
        self.remainder += movement
        whole = int(self.remainder)
        self.remainder -= whole
        return whole


def history_window(history, offset, rows):
    """Copy only visible history rows, iterating from the nearer deque end."""
    end_of_history = len(history)
    start = max(0, end_of_history - offset)
    end = min(start + rows, end_of_history)
    if start <= end_of_history - end:
        return list(islice(history, start, end))
    visible = list(islice(reversed(history), end_of_history - end, end_of_history - start))
    visible.reverse()
    return visible


def history_position(length, value):
    """Reverse between Qt's top-based position and the terminal's lines-from-live."""
    return length - min(length, max(0, value))
