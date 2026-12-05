import unittest
from core.mcp_access import operation, COMMANDS
from mcp_setup import configurations


class AccessTests(unittest.TestCase):
    def test_status_and_read(self):
        for mode in (False, True):
            for k in ('read', 'status'):
                self.assertEqual(operation({'tool':k}, mode), (k, None))

    def test_readonly_and_allowlist(self):
        for name, cmd in COMMANDS.items():
            args = {'tool':'diagnostic','diagnostic':name}
            with self.assertRaises(ValueError): operation(args, False)
            self.assertEqual(operation(args, True), ('diagnostic',cmd))

    def test_no_arbitrary_actions_or_target_override(self):
        for bad in (None, [], {'tool':'send','command':'ls'}, {'tool':'read','session':'another'},
                    {'tool':'diagnostic','diagnostic':'uptime\nid'}, {'tool':'diagnostic','diagnostic':{}},
                    {'tool':'diagnostic','diagnostic':'uptime','command':'id'}):
            with self.assertRaises(ValueError): operation(bad, True)

    def test_clients_share_launch_arguments(self):
        configs = configurations('C:/My Folder/python.exe','C:/My Folder/mmte_mcp.py')
        for cfg in configs.values():
            launch = next(iter(cfg.values()))['mmte']
            self.assertEqual(launch['command'],'C:/My Folder/python.exe')
            self.assertEqual(launch['args'],['C:/My Folder/mmte_mcp.py'])
