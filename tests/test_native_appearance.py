"""Theme preference tests that do not require a display or Qt."""
import tempfile
import unittest
from pathlib import Path

from core.app_settings import AppSettings
from core.theme import TERMINAL_BG, TERMINAL_FG, terminal_colors
from gui.ui_style import theme_sheet


class AppearanceTests(unittest.TestCase):
    def test_switch_and_restore(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'settings.json'
            settings = AppSettings(path)
            self.assertFalse(settings.get('light_mode'))
            for light in (True, False):
                settings.set('light_mode', light)
                restored = AppSettings(path)
                self.assertEqual(restored.get('light_mode'), light)
                self.assertEqual(terminal_colors(restored), ('#182230', '#ffffff') if light else (TERMINAL_FG, TERMINAL_BG))

    def test_custom_ink_and_paper_survive_switch(self):
        for light in (True, False):
            self.assertEqual(terminal_colors(dict(light_mode=light, foreground='#112233', background='#eeeeee')), ('#112233', '#eeeeee'))

    def test_distinct_complete_stylesheets(self):
        import re
        self.assertNotEqual(theme_sheet(True), theme_sheet(False))
        for light in (True, False):
            self.assertIsNone(re.search(r'@\w+@', theme_sheet(light)))
