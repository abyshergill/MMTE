"""Per-user SSH host pins. System known_hosts checks stay enabled in Paramiko."""
import base64
import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path
from core.config import CONFIG_DIR


def verify_new_host(host, algorithm, blob, confirm, database=None):
    database = Path(database) if database is not None else CONFIG_DIR / 'trusted_ssh_hosts.sqlite3'
    database.parent.mkdir(parents=True, exist_ok=True)
    def lookup(db):
        return db.execute('SELECT algorithm,key FROM pins WHERE host=?', (host,)).fetchone()
    def verify(row):
        if row != (algorithm, blob):
            raise ValueError(f'SSH host key changed for {host}. Connection blocked. Verify the replacement with your administrator.')
    with closing(sqlite3.connect(database)) as db:
        db.execute('CREATE TABLE IF NOT EXISTS pins(host TEXT PRIMARY KEY, algorithm TEXT NOT NULL, key BLOB NOT NULL)')
        row = lookup(db)
        if row is not None:
            verify(row)
            return
        fingerprint = 'SHA256:' + base64.b64encode(hashlib.sha256(blob).digest()).decode('ascii').rstrip('=')
        if not confirm or not confirm(host, algorithm, fingerprint):
            raise ValueError(f'SSH host {host} was not trusted. Connection cancelled.')
        # Do not replace a competing approval made in another tab or process.
        with db:
            db.execute('INSERT OR IGNORE INTO pins VALUES (?,?,?)', (host, algorithm, blob))
            verify(lookup(db))


def configure_client(client, confirm=None):
    import paramiko
    class VerifyFirstUse(paramiko.MissingHostKeyPolicy):
        def missing_host_key(self, client, hostname, key):
            verify_new_host(hostname, key.get_name(), key.asbytes(), confirm)
    client.load_system_host_keys()
    client.set_missing_host_key_policy(VerifyFirstUse())
