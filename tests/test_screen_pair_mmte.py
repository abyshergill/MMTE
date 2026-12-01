import unittest
import pyte
from core.screen_pair import ScreenPair, qt_column


class TerminalCases(unittest.TestCase):
    def setUp(self):
        self.replies = []
        self.screen = ScreenPair(10, 4, self.replies.append)
        self.feed = pyte.Stream(self.screen).feed

    def test_fragmented_editor_switch(self):
        self.feed('shell$ ')
        for char in '\x1b[?1049heditor\x1b[?1049l':
            self.feed(char)
        self.assertEqual(self.screen.display[0].rstrip(), 'shell$')
        self.assertEqual(self.screen.cursor.x, 7)

    def test_resize_both_buffers(self):
        self.feed('prompt\x1b[?1049h')
        self.screen.resize(6, 14)
        self.feed('\x1b[6;1Hnano status')
        self.assertEqual(self.screen.display[5].rstrip(), 'nano status')
        self.feed('\x1b[?1049l')
        self.assertEqual((self.screen.lines, self.screen.columns), (6, 14))
        self.assertEqual(self.screen.display[0].rstrip(), 'prompt')

    def test_wrap_and_redraw_recalled_command(self):
        self.feed('$ abcdefghijkl')
        self.feed('\r\x1b[K\x1b[A\r$ ls\x1b[K')
        self.assertEqual([x.rstrip() for x in self.screen.display], ['$ ls', '', '', ''])

    def test_unicode_cursor(self):
        self.feed('A中😀z')
        self.assertEqual([qt_column(self.screen.buffer[0], i) for i in range(6)], [0,1,1,2,2,4])

    def test_editor_cursor_query(self):
        self.feed('\x1b[?1049h\x1b[2;3H\x1b[6n')
        self.assertEqual(self.replies, ['\x1b[2;3R'])

    def test_editor_output_excluded_from_history(self):
        self.feed('shell\x1b[?1049h' + 'editor\r\n' * 40 + '\x1b[?1049l')
        self.assertFalse(self.screen.history.top)
        self.assertEqual(self.screen.display[0].rstrip(), 'shell')
