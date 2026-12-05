import importlib.util
import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from core.sftp_listing import describe, matches


class ListingTests(unittest.TestCase):
    entry = SimpleNamespace(filename='Run.LOG', st_mode=0o100640, st_size=1024, st_mtime=100000)

    def test_metadata(self):
        self.assertEqual(describe(self.entry)[:3], ['Run.LOG', '-rw-r-----', '1,024'])
        self.assertRegex(describe(self.entry)[3], r'^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$')

    def test_combined_filters_and_boundaries(self):
        self.assertTrue(matches(self.entry, '.log', (1024, 2**20), 1, 186400))
        self.assertFalse(matches(self.entry, '.log', (None, 1024), None, 186400))
        self.assertFalse(matches(self.entry, '.log', (None, None), 1, 186401))
        self.assertFalse(matches(self.entry, 'debug', (None, None), None, 186400))

    def test_missing_attributes(self):
        e = SimpleNamespace(filename='abc', st_mode=None, st_size=None, st_mtime=None)
        self.assertEqual(describe(e), ['abc', '—', '—', '—'])
        self.assertTrue(matches(e, '', (None, None), None, 0))
        self.assertFalse(matches(e, '', (0, None), None, 0))
        self.assertFalse(matches(e, '', (None, None), 7, 0))


@unittest.skipUnless(importlib.util.find_spec('PyQt6'), 'requires PyQt6')
class NavigationTests(unittest.TestCase):
    def test_enter_go_and_explicit_hop(self):
        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        from PyQt6.QtWidgets import QApplication, QPushButton
        from PyQt6.QtCore import Qt
        from PyQt6.QtTest import QTest
        from gui.sftp_dialog import SFTPBrowserDialog as Browser
        app = QApplication.instance() or QApplication([])
        with patch.object(Browser, '_init_hops_and_list'), patch.object(Browser, '_add_hop_dialog') as hop, patch.object(Browser, '_navigate_to') as nav:
            dialog = Browser(None, SimpleNamespace(name='test'))
            try:
                app.processEvents()
                dialog.path_entry.setFocus()
                dialog.path_entry.setText('/var/log')
                QTest.keyClick(dialog.path_entry, Qt.Key.Key_Return)
                nav.assert_called_once_with('/var/log'); hop.assert_not_called()
                buttons = {b.text(): b for b in dialog.findChildren(QPushButton)}
                QTest.mouseClick(buttons['Go'], Qt.MouseButton.LeftButton)
                self.assertEqual(nav.call_count, 2); hop.assert_not_called()
                QTest.mouseClick(buttons['Add Jump Hop…'], Qt.MouseButton.LeftButton)
                hop.assert_called_once()
            finally:
                dialog.close()
