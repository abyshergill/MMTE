"""Offline regression tests: the real installed connect signature, without a network connection."""
import queue
import unittest
from unittest.mock import patch

from core.connections import SSHConnection, ssh_gss_supported


class SSHApiTests(unittest.TestCase):
    def test_password_and_key_use_supported_keywords(self):
        for options in ({'password': 'test-only'}, {'identity': '/example/id_rsa'}):
            with self.subTest(options=tuple(options)), patch('core.connections.paramiko.SSHClient', autospec=True) as factory, patch('core.connections.threading.Thread'):
                conn = SSHConnection('example.invalid', 'test', **options)
                conn.start(queue.Queue())
                client = factory.return_value
                kwargs = client.connect.call_args.kwargs
                self.assertFalse(any(k.startswith('gss_') for k in kwargs))
                self.assertEqual(kwargs['password'], options.get('password'))
                self.assertEqual(kwargs['key_filename'], options.get('identity'))
                client.invoke_shell.assert_called_once()
                client.load_system_host_keys.assert_called_once()
                conn.close()

    def test_unavailable_kerberos_fails_before_network(self):
        with patch('core.connections.ssh_gss_supported', return_value=False), patch('core.connections.paramiko.SSHClient', autospec=True) as factory:
            with self.assertRaisesRegex(RuntimeError, 'Kerberos is unavailable'):
                SSHConnection('example.invalid', 'test', gss=True).start(queue.Queue())
            factory.return_value.connect.assert_not_called()
