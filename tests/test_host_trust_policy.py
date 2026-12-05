import base64
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock
from core.ssh_trust import verify_new_host
from core.legacy_dsa import ssh_dss_signature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import dsa, utils


class FirstConnection(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.db = Path(temp.name) / 'hosts.db'
        self.ask = Mock(return_value=True)

    def verify(self, host='router', blob=b'first public key', algorithm='ssh-ed25519'):
        verify_new_host(host, algorithm, blob, self.ask, self.db)

    def test_first_then_remembered(self):
        self.verify(); self.verify()
        digest = base64.b64encode(hashlib.sha256(b'first public key').digest()).decode().rstrip('=')
        self.ask.assert_called_once_with('router', 'ssh-ed25519', 'SHA256:' + digest)

    def test_changed_key_or_type_never_prompts(self):
        self.verify()
        for change in ({'blob': b'changed'}, {'algorithm': 'ssh-rsa'}):
            with self.assertRaisesRegex(ValueError, 'changed'):
                self.verify(**change)
        self.ask.assert_called_once()

    def test_cancel_does_not_pin(self):
        self.ask.return_value = False
        with self.assertRaisesRegex(ValueError, 'cancelled'):
            self.verify()
        self.ask.return_value = True
        self.verify(blob=b'other'); self.assertEqual(self.ask.call_count, 2)

    def test_port_specific(self):
        self.verify(); self.verify(host='[router]:2222', blob=b'other')
        self.assertEqual(self.ask.call_count, 2)

    def test_no_ui_fails_closed(self):
        with self.assertRaisesRegex(ValueError, 'not trusted'):
            verify_new_host('router', 'ssh-ed25519', b'key', None, self.db)

    def test_competing_approval_never_overwrites(self):
        def race(*args):
            verify_new_host('router', 'ssh-ed25519', b'other', lambda *_: True, self.db)
            return True
        self.ask.side_effect = race
        with self.assertRaisesRegex(ValueError, 'changed'):
            self.verify()

    def test_real_dsa_signature(self):
        key = dsa.generate_private_key(1024)
        raw = ssh_dss_signature(key, b'auth request test')
        self.assertEqual(len(raw), 40)
        r, s = (int.from_bytes(part, 'big') for part in (raw[:20], raw[20:]))
        key.public_key().verify(utils.encode_dss_signature(r, s), b'auth request test', hashes.SHA1())
