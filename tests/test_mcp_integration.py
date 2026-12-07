"""With optional requirements installed, exercise a real SDK client over stdio."""
import importlib.util
import sys
import unittest
from pathlib import Path


@unittest.skipUnless(importlib.util.find_spec('mcp'), 'install requirements-mcp.txt')
class StdioDiscovery(unittest.IsolatedAsyncioTestCase):
    async def test_real_client_discovery(self):
        from mcp import ClientSession, StdioServerParameters
        from mcp.client.stdio import stdio_client
        config = StdioServerParameters(command=sys.executable, args=[str(Path(__file__).resolve().parents[1]/'mmte_mcp.py')])
        async with stdio_client(config) as (r,w), ClientSession(r,w) as client:
            await client.initialize()
            self.assertEqual({t.name for t in (await client.list_tools()).tools}, {'mmte_status','mmte_read_output','mmte_request_diagnostic','mmte_run_command'})
