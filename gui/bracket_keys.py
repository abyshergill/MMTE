"""Translate terminal bracket chords independently of QKeyEvent.text() layout quirks."""
import sys
from PyQt6.QtCore import Qt


def bracket_control(event):
    mods = event.modifiers()
    M = Qt.KeyboardModifier
    if mods & (M.AltModifier | M.MetaModifier | M.GroupSwitchModifier):
        return None  # AltGr may produce an ordinary printable bracket.
    if event.text() == '\x1d':
        return '\x1d'
    if not mods & M.ControlModifier:
        return None
    key, text = event.key(), event.text()
    if key in (Qt.Key.Key_BracketRight, Qt.Key.Key_5) or text == ']':
        return '\x1d'
    if key == Qt.Key.Key_BracketLeft or text in ('[', '\x1b'):
        return '\x1b'
    if sys.platform == 'win32' and not text:
        return {0xDD: '\x1d', 0xDB: '\x1b'}.get(event.nativeVirtualKey())
    return None
