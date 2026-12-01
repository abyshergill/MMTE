import unittest
from unittest.mock import Mock
from PyQt6.QtCore import Qt
from gui.bracket_keys import bracket_control
from gui.main_window import TerminalApp


class BracketTests(unittest.TestCase):
    def key(self, key, text='', modifiers=None):
        event = Mock()
        event.key.return_value = key
        event.text.return_value = text
        event.modifiers.return_value = Qt.KeyboardModifier.ControlModifier if modifiers is None else modifiers
        event.nativeVirtualKey.return_value = 0
        return event

    def route(self, label, key):
        app, session = Mock(), Mock()
        session.connection.label = label
        self.assertTrue(TerminalApp.handle_terminal_key(app, session, self.key(key)))
        return session

    def test_direct_disconnect(self):
        s = self.route('Telnet', Qt.Key.Key_BracketRight)
        s.close.assert_called_once(); s.send.assert_not_called()

    def test_nested_escape(self):
        s = self.route('SSH', Qt.Key.Key_BracketRight)
        s.send.assert_called_once_with('\x1d'); s.close.assert_not_called()

    def test_left_is_escape(self):
        s = self.route('Telnet', Qt.Key.Key_BracketLeft)
        s.send.assert_called_once_with('\x1b'); s.close.assert_not_called()

    def test_alias_and_control_text(self):
        self.assertEqual(bracket_control(self.key(Qt.Key.Key_5)), '\x1d')
        self.assertEqual(bracket_control(self.key(Qt.Key.Key_unknown, '\x1d')), '\x1d')

    def test_printable_brackets(self):
        for mods in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier):
            self.assertIsNone(bracket_control(self.key(Qt.Key.Key_BracketRight, ']', mods)))
