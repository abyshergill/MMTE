import json
from types import SimpleNamespace
import unittest
from core.mcp_access import sharing_label
from mcp_setup import setup_sections


class HeaderTests(unittest.TestCase):
    def test_off(self):
        self.assertEqual(sharing_label(object(), None), 'MCP: OFF')

    def test_modes(self):
        s = object()
        self.assertEqual(sharing_label(s, s), 'MCP: ON (read only)')
        self.assertEqual(sharing_label(s, s, True), 'MCP: ON (read + commands)')
        self.assertEqual(sharing_label(s, s, True, True, True), 'MCP: ON (read + commands · auto: reads, commands)')
        # automatic commands mean nothing while sharing is read-only
        self.assertEqual(sharing_label(s, s, False, False, True), 'MCP: ON (read only)')

    def test_other_tab(self):
        self.assertIn('OFF here · Sharing Bench A', sharing_label(object(), SimpleNamespace(name='Bench A')))

    def test_setup_with_gui_interpreter(self):
        parts = setup_sections('/my folder/pythonw.exe','/mmte folder')
        cfg = json.loads(parts['Claude Desktop / Cursor'])['mcpServers']['mmte']
        self.assertTrue(cfg['command'].endswith('python.exe'))
        self.assertTrue(cfg['args'][0].endswith('mmte_mcp.py'))
        self.assertIn('requirements-mcp.txt',parts['Install (terminal)'])
        self.assertIn('mcp add',parts['Claude Code'])
