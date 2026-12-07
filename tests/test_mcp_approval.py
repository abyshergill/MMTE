"""MCP command requests: approve once, approve always, change the policy back at any time."""
import json
import time

import pytest
from PyQt6.QtCore import QTimer
from PyQt6.QtNetwork import QLocalSocket

import main as main_module
from core.app_settings import AppSettings


class FakeConnection:
    label = "SSH"

    def __init__(self):
        self.sent = []

    def start(self, incoming):
        pass

    def send(self, data):
        self.sent.append(data)

    def resize(self, cols, rows):
        pass

    def close(self):
        pass


@pytest.fixture
def sharing(qapp, tmp_path, monkeypatch):
    import tempfile
    import gui.mcp_sharing as mod
    short = tempfile.mkdtemp(prefix="mmte")  # Unix socket paths must stay short
    bridge = f"{short}/bridge"
    monkeypatch.setattr(mod, "endpoint", lambda: bridge)
    win = main_module.TerminalApp()
    win.settings = AppSettings(tmp_path / "settings.json")  # never the user's real settings
    s = win.sessions[0]
    conn = FakeConnection()
    s.connection = conn
    yield win, win.mcp_sharing, s, conn, bridge
    win.mcp_sharing.stop()
    for t in win.findChildren(QTimer):
        t.stop()
    s.connection = None
    win.close()
    win.deleteLater()
    qapp.processEvents()
    import shutil
    shutil.rmtree(short, ignore_errors=True)


def _wait(qapp, cond, timeout=5.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        qapp.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


def _request(qapp, path, payload):
    sock = QLocalSocket()
    sock.connectToServer(path)
    assert _wait(qapp, lambda: sock.state() == QLocalSocket.LocalSocketState.ConnectedState)
    sock.write(json.dumps(payload).encode() + b"\n")
    sock.flush()
    return sock


def _reply(qapp, sock):
    assert _wait(qapp, sock.canReadLine)
    return json.loads(bytes(sock.readLine()))


def _click(box, text):
    button = next(b for b in box.buttons() if b.text().replace("&", "") == text)
    button.click()


def test_approve_once_then_always_then_ask_again(qapp, sharing):
    win, mcp, s, conn, path = sharing
    mcp.start(True)
    assert mcp.session is s
    assert mcp.header(s) == "MCP: ON (read + commands)"

    # 1. each command is shown to the operator first
    sock = _request(qapp, path, {"tool": "command", "command": "ls -al"})
    assert _wait(qapp, lambda: mcp.prompt is not None)
    assert "ls -al" in mcp.prompt.text()
    assert conn.sent == []
    _click(mcp.prompt, "Send command")
    assert _reply(qapp, sock)["text"].startswith("Command sent")
    assert conn.sent == ["ls -al\r"]
    assert not mcp.auto_commands

    # 2. "Always allow commands" approves this one and all later ones
    sock = _request(qapp, path, {"tool": "command", "command": "df -h"})
    assert _wait(qapp, lambda: mcp.prompt is not None)
    _click(mcp.prompt, "Always allow commands")
    assert _reply(qapp, sock)["text"].startswith("Command sent")
    assert mcp.auto_commands and mcp.auto_cmd_action.isChecked()
    assert "auto: commands" in mcp.header(s)
    sock = _request(qapp, path, {"tool": "command", "command": "whoami"})
    assert _reply(qapp, sock)["text"].startswith("Command sent")
    assert mcp.prompt is None
    assert conn.sent == ["ls -al\r", "df -h\r", "whoami\r"]
    status = _request(qapp, path, {"tool": "status"})
    assert "commands: automatic" in _reply(qapp, status)["text"]

    # 3. turning it off in the menu brings the question back; Cancel sends nothing
    mcp.auto_cmd_action.setChecked(False)
    assert not mcp.auto_commands
    sock = _request(qapp, path, {"tool": "command", "command": "reboot"})
    assert _wait(qapp, lambda: mcp.prompt is not None)
    mcp.prompt.reject()
    assert "error" in _reply(qapp, sock)
    assert conn.sent[-1] == "whoami\r"

    # 4. multi-line input is refused before anyone is asked
    sock = _request(qapp, path, {"tool": "command", "command": "ls\nrm -rf /"})
    assert "control characters" in _reply(qapp, sock)["error"]


def test_read_only_sharing_refuses_commands_even_when_auto_approved(qapp, sharing):
    win, mcp, s, conn, path = sharing
    mcp.set_auto("mcp_auto_commands", True)
    mcp.start(False)
    sock = _request(qapp, path, {"tool": "command", "command": "ls -al"})
    assert _reply(qapp, sock)["error"] == "Sharing is read-only"
    assert conn.sent == []


def test_auto_approved_reads(qapp, sharing):
    win, mcp, s, conn, path = sharing
    s.append("hello from the device\r\n")
    mcp.start(False)
    mcp.auto_read_action.setChecked(True)
    sock = _request(qapp, path, {"tool": "read"})
    assert "hello from the device" in _reply(qapp, sock)["text"]
    assert mcp.prompt is None
