"""RFC 4253 ssh-dss user authentication only. Never registered as a host-key algorithm."""
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import dsa, utils


def ssh_dss_signature(key, data):
    """RFC 4253 encodes DSA r and s as two unsigned 20-byte integers."""
    r, s = utils.decode_dss_signature(key.sign(data, hashes.SHA1()))
    return r.to_bytes(20, 'big') + s.to_bytes(20, 'big')


def load_dsa_pem(path, passphrase):
    from pathlib import Path
    with Path(path).open('rb') as f:
        header = f.readline(128).strip()
        if header not in (b'-----BEGIN DSA PRIVATE KEY-----', b'-----BEGIN PRIVATE KEY-----', b'-----BEGIN ENCRYPTED PRIVATE KEY-----'):
            return None
        f.seek(0)
        key = serialization.load_pem_private_key(f.read(), passphrase.encode() if passphrase else None)
    if not isinstance(key, dsa.DSAPrivateKey):
        return None
    if key.key_size != 1024 or key.public_key().public_numbers().parameter_numbers.q.bit_length() != 160:
        raise ValueError('SSH DSA requires a 1024-bit key with a 160-bit subgroup. Prefer Ed25519 or RSA.')
    import paramiko
    class LegacyUserKey(paramiko.PKey):
        public_blob = None
        def get_name(self): return 'ssh-dss'
        def get_bits(self): return 1024
        def can_sign(self): return True
        def asbytes(self):
            pub = key.public_key().public_numbers()
            msg = paramiko.Message()
            msg.add_string(self.get_name())
            for n in (pub.parameter_numbers.p, pub.parameter_numbers.q, pub.parameter_numbers.g, pub.y):
                msg.add_mpint(n)
            return msg.asbytes()
        def sign_ssh_data(self, data, algorithm=None):
            if algorithm not in (None, 'ssh-dss'):
                raise ValueError('Unexpected DSA signature algorithm')
            msg = paramiko.Message()
            msg.add_string('ssh-dss')
            msg.add_string(ssh_dss_signature(key, data))
            return msg
    return LegacyUserKey()
