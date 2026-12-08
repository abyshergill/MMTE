"""Tiny SSH server for the Rust end-to-end tests (needs paramiko).

Usage: python ssh_server.py PORT ROOT_DIR [AUTHORIZED_PUBLIC_KEY_FILE]
Login tester / secret. Offers an echo shell, SFTP rooted at ROOT_DIR and direct-tcpip (jump hops).
"""
import os
import socket
import sys
import threading

import paramiko
from paramiko import (SFTPAttributes, SFTPHandle, SFTPServer, SFTPServerInterface, ServerInterface)
from paramiko.common import AUTH_FAILED, AUTH_SUCCESSFUL, OPEN_SUCCEEDED, OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

if os.environ.get("MMTE_SSH_LOG"):
    paramiko.util.log_to_file(os.environ["MMTE_SSH_LOG"])
PORT = int(sys.argv[1])
ROOT = os.path.abspath(sys.argv[2])
HOST_KEY = paramiko.RSAKey.generate(2048)
# optional: one OpenSSH public key line ("ssh-ed25519 AAAA... comment") that may log in as tester
AUTHORIZED = None
if len(sys.argv) > 3:
    parts = open(sys.argv[3]).read().split()
    AUTHORIZED = (parts[0], parts[1])


class LegacyDssVerifier(paramiko.PKey):
    """Server-side ssh-dss public key (paramiko 5 dropped DSA): lets the tests check the app's
    legacy DSA user authentication end to end. Verification only; never a host key."""

    public_blob = None

    def __init__(self, msg=None, data=None):
        from cryptography.hazmat.primitives.asymmetric import dsa
        if msg is None:
            msg = paramiko.Message(data)
        if msg.get_text() != "ssh-dss":
            raise paramiko.SSHException("not an ssh-dss key")
        p, q, g, y = (msg.get_mpint() for _ in range(4))
        self.public = dsa.DSAPublicNumbers(y, dsa.DSAParameterNumbers(p, q, g)).public_key()
        self.numbers = (p, q, g, y)

    def get_name(self):
        return "ssh-dss"

    def asbytes(self):
        m = paramiko.Message()
        m.add_string("ssh-dss")
        for n in self.numbers:
            m.add_mpint(n)
        return m.asbytes()

    def verify_ssh_sig(self, data, msg):
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
        if msg.get_text() != "ssh-dss":
            return False
        sig = msg.get_binary()
        if len(sig) != 40:
            return False
        der = encode_dss_signature(int.from_bytes(sig[:20], "big"), int.from_bytes(sig[20:], "big"))
        try:
            self.public.verify(der, data, hashes.SHA1())
            return True
        except Exception:
            return False


class Handle(SFTPHandle):
    def stat(self):
        try:
            return SFTPAttributes.from_stat(os.fstat(self.readfile.fileno()))
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)

    def chattr(self, attr):
        return paramiko.SFTP_OK


class Sftp(SFTPServerInterface):
    def _real(self, path):
        return os.path.join(ROOT, path.lstrip("/"))

    def list_folder(self, path):
        try:
            out = []
            for name in os.listdir(self._real(path)):
                attr = SFTPAttributes.from_stat(os.lstat(os.path.join(self._real(path), name)))
                attr.filename = name
                out.append(attr)
            return out
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)

    def stat(self, path):
        try:
            return SFTPAttributes.from_stat(os.stat(self._real(path)))
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)

    def lstat(self, path):
        try:
            return SFTPAttributes.from_stat(os.lstat(self._real(path)))
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)

    def open(self, path, flags, attr):
        real = self._real(path)
        try:
            binary = getattr(os, "O_BINARY", 0)
            fd = os.open(real, flags | binary, 0o666)
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)
        if flags & os.O_WRONLY:
            fstr = "ab" if flags & os.O_APPEND else "wb"
        elif flags & os.O_RDWR:
            fstr = "a+b" if flags & os.O_APPEND else "r+b"
        else:
            fstr = "rb"
        f = os.fdopen(fd, fstr)
        h = Handle(flags)
        h.filename = real
        h.readfile = f
        h.writefile = f
        return h

    def remove(self, path):
        try:
            os.remove(self._real(path))
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)
        return paramiko.SFTP_OK

    def rename(self, old, new):
        try:
            os.rename(self._real(old), self._real(new))
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)
        return paramiko.SFTP_OK

    def mkdir(self, path, attr):
        try:
            os.mkdir(self._real(path))
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)
        return paramiko.SFTP_OK

    def rmdir(self, path):
        try:
            os.rmdir(self._real(path))
        except OSError as e:
            return SFTPServer.convert_errno(e.errno)
        return paramiko.SFTP_OK

    def canonicalize(self, path):
        p = os.path.normpath("/" + path.lstrip("/")) if path not in (".", "") else "/"
        return p


class Server(ServerInterface):
    def __init__(self):
        self.dests = {}

    def check_auth_password(self, user, password):
        return AUTH_SUCCESSFUL if (user, password) == ("tester", "secret") else AUTH_FAILED

    def check_auth_publickey(self, user, key):
        if AUTHORIZED and user == "tester" and (key.get_name(), key.get_base64()) == AUTHORIZED:
            return AUTH_SUCCESSFUL
        return AUTH_FAILED

    def get_allowed_auths(self, username):
        return "password,publickey"

    def check_channel_request(self, kind, chanid):
        return OPEN_SUCCEEDED

    def check_channel_pty_request(self, channel, term, *a):
        channel.mmte_term = term.decode() if isinstance(term, bytes) else term
        return True

    def check_channel_window_change_request(self, *a):
        return True

    def check_channel_shell_request(self, channel):
        threading.Thread(target=shell, args=(channel,), daemon=True).start()
        return True

    def check_channel_exec_request(self, channel, command):
        """Only `du -sh -- PATH` (the SFTP browser's Disk usage), run on the SFTP root."""
        import shlex
        import subprocess
        try:
            argv = shlex.split(command.decode())
        except ValueError:
            return False
        if argv[:3] != ["du", "-sh", "--"] or len(argv) != 4:
            return False

        def run():
            real = os.path.join(ROOT, argv[3].lstrip("/"))
            p = subprocess.run(["du", "-sh", "--", real], capture_output=True, text=True)
            out = (p.stdout + p.stderr).replace(ROOT.rstrip("/"), "")
            channel.sendall(out.encode())
            channel.send_exit_status(p.returncode)
            channel.close()

        threading.Thread(target=run, daemon=True).start()
        return True

    def check_channel_direct_tcpip_request(self, chanid, origin, destination):
        self.dests[chanid] = destination
        return OPEN_SUCCEEDED


def shell(ch):
    ch.send(b"Welcome to test-ssh\r\nroot@ssh:~# ")
    buf = b""
    while True:
        try:
            data = ch.recv(1024)
        except Exception:
            return
        if not data:
            return
        for b in data:
            if b in (13, 10):
                cmd = buf.decode(errors="replace").strip()
                buf = b""
                ch.send(b"\r\n")
                if cmd == "exit":
                    ch.send(b"logout\r\n")
                    ch.close()
                    return
                elif cmd == "echo $TERM":
                    ch.send((getattr(ch, "mmte_term", "?") + "\r\n").encode())
                elif cmd.startswith("echo "):
                    ch.send(cmd[5:].encode() + b"\r\n")
                elif cmd == "pwd":
                    ch.send(b"/srv/data\r\n")
                elif cmd:
                    ch.send(("sh: " + cmd + ": not found\r\n").encode())
                ch.send(b"root@ssh:~# ")
            elif b in (127, 8):
                if buf:
                    buf = buf[:-1]
                    ch.send(b"\b \b")
            elif b == 21:
                buf = b""
            else:
                buf += bytes([b])
                ch.send(bytes([b]))


def pump(chan, dest):
    try:
        s = socket.create_connection(dest, timeout=10)
    except Exception:
        chan.close()
        return

    def a():
        try:
            while True:
                d = s.recv(65536)
                if not d:
                    break
                chan.sendall(d)
        except Exception:
            pass
        try:
            chan.close()
        except Exception:
            pass

    def b():
        try:
            while True:
                d = chan.recv(65536)
                if not d:
                    break
                s.sendall(d)
        except Exception:
            pass
        try:
            s.close()
        except Exception:
            pass

    threading.Thread(target=a, daemon=True).start()
    threading.Thread(target=b, daemon=True).start()


def serve_conn(client):
    t = paramiko.Transport(client)
    t.add_server_key(HOST_KEY)
    if AUTHORIZED and AUTHORIZED[0] == "ssh-dss":
        # accept legacy DSA user keys for this test server only
        t._key_info = dict(t._key_info, **{"ssh-dss": LegacyDssVerifier})
        t._preferred_pubkeys = tuple(t._preferred_pubkeys) + ("ssh-dss",)
    t.set_subsystem_handler("sftp", SFTPServer, Sftp)
    srv = Server()
    t.start_server(server=srv)
    while t.is_active():
        ch = t.accept(1)
        if ch is not None and ch.get_id() in srv.dests:
            pump(ch, srv.dests[ch.get_id()])


def main():
    sock = socket.socket()
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", PORT))
    sock.listen(20)
    print("READY", flush=True)
    while True:
        c, _ = sock.accept()
        threading.Thread(target=serve_conn, args=(c,), daemon=True).start()


main()
