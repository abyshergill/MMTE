"""Optional per-user local IPC with per-request, nonmodal operator approval."""
import json
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from PyQt6.QtWidgets import QMessageBox, QDialog, QVBoxLayout, QTabWidget, QPlainTextEdit, QLabel, QPushButton, QApplication
from core.mcp_access import endpoint, operation, sharing_label, status_text
from mcp_setup import setup_sections
from core.redact import redact_secrets


class Sharing:
    def __init__(self, app, menu):
        self.app = app
        self.server = QLocalServer(app)
        self.server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self.server.newConnection.connect(self.accept)
        self.session = self.connection = self.prompt = None
        self.actions = False
        self.clients = set()
        menu.addAction('Share current terminal: read requests', lambda: self.start(False))
        menu.addAction('Share current terminal: read + command requests', lambda: self.start(True))
        self.stop_action = menu.addAction('Stop sharing', self.stop)
        self.stop_action.setEnabled(False)
        menu.addSeparator()
        # Approval policy: ask every time (default) or approve automatically. Change any time.
        self.auto_read_action = menu.addAction('Auto-approve screen reads')
        self.auto_read_action.setCheckable(True)
        self.auto_read_action.setChecked(bool(app.settings.get('mcp_auto_read', False)))
        self.auto_read_action.toggled.connect(lambda on: self.set_auto('mcp_auto_read', on))
        self.auto_cmd_action = menu.addAction('Auto-approve commands')
        self.auto_cmd_action.setCheckable(True)
        self.auto_cmd_action.setChecked(bool(app.settings.get('mcp_auto_commands', False)))
        self.auto_cmd_action.toggled.connect(lambda on: self.set_auto('mcp_auto_commands', on))
        self.watch = QTimer(app); self.watch.setInterval(250); self.watch.timeout.connect(self.check)
        menu.addSeparator()
        menu.addAction('Set up an AI client…', self.setup_client)

    @property
    def auto_read(self):
        return bool(self.app.settings.get('mcp_auto_read', False))

    @property
    def auto_commands(self):
        return bool(self.app.settings.get('mcp_auto_commands', False))

    def set_auto(self, key, on):
        self.app.settings.set(key, bool(on))
        for action, k in ((self.auto_read_action, 'mcp_auto_read'), (self.auto_cmd_action, 'mcp_auto_commands')):
            if k == key and action.isChecked() != bool(on):
                action.blockSignals(True); action.setChecked(bool(on)); action.blockSignals(False)
        self.refresh_header()

    def refresh_header(self):
        s = getattr(self.app, 'active_session', None)
        if s is not None and hasattr(self.app, 'header_label'):
            self.app.header_label.setText(self.app._status_text(s))

    def header(self, current):
        return sharing_label(current, self.session if self.valid() else None, self.actions, self.auto_read, self.auto_commands)

    def note(self, text):
        label = getattr(self.app, 'status_label', None)
        if label is not None:
            label.setText(text)

    def setup_client(self):
        dialog = QDialog(self.app)
        dialog.setWindowTitle('MCP · One-time AI client setup')
        layout = QVBoxLayout(dialog)
        note = QLabel('First run the install command, then register MMTE with your client. For JSON, merge the mmte entry into existing settings. Reload the client and ask it to use mmte_status. MCP: ON means sharing is enabled, not that a client is connected.')
        note.setWordWrap(True); layout.addWidget(note)
        tabs = QTabWidget(); layout.addWidget(tabs)
        for name, text in setup_sections().items():
            pane = QPlainTextEdit(); pane.setReadOnly(True); pane.setPlainText(text); tabs.addTab(pane, name)
        copy = QPushButton('Copy selected tab'); copy.clicked.connect(lambda: QApplication.clipboard().setText(tabs.currentWidget().toPlainText()))
        layout.addWidget(copy); dialog.resize(640, 320); dialog.exec()

    def start(self, actions):
        s = self.app.current_session()
        if not s or not s.connection:
            QMessageBox.information(self.app, 'MCP sharing', 'Connect the terminal you want to share first.'); return
        self.stop()
        try:
            if not self.server.listen(endpoint()): raise ValueError(self.server.errorString())
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self.app, 'Cannot start MCP sharing', str(exc)); return
        self.session, self.connection, self.actions = s, s.connection, actions
        self.stop_action.setEnabled(True); self.watch.start()
        self.refresh_header()

    def valid(self):
        return self.session is not None and self.session in self.app.sessions and self.session.connection is self.connection

    def check(self):
        if not self.valid(): self.stop()

    def stop(self):
        self.session = self.connection = None
        self.server.close(); self.watch.stop()
        self.stop_action.setEnabled(False)
        for sock in tuple(self.clients): sock.abort()
        if self.prompt: self.prompt.reject()

    def accept(self):
        while self.server.hasPendingConnections():
            sock = self.server.nextPendingConnection()
            if not self.valid() or len(self.clients) >= 4:
                sock.abort(); sock.deleteLater(); continue
            self.clients.add(sock); sock.setReadBufferSize(4096)
            sock.readyRead.connect(lambda s=sock: self.receive(s))
            sock.disconnected.connect(lambda s=sock: self.drop(s))
            timer = QTimer(sock); timer.setSingleShot(True); timer.timeout.connect(sock.abort); timer.start(45000)
            self.receive(sock)

    def drop(self, sock):
        self.clients.discard(sock)
        if self.prompt and self.prompt.owner is sock: self.prompt.reject()
        sock.deleteLater()

    def reply(self, sock, **message):
        if sock in self.clients:
            sock.write(json.dumps(message).encode() + b'\n'); sock.disconnectFromServer()

    def receive(self, sock):
        if sock not in self.clients or getattr(sock, 'handled', False): return
        if not sock.canReadLine():
            if sock.bytesAvailable() >= 4096: sock.abort()
            return
        sock.handled = True
        try:
            if not self.valid(): raise ValueError('Sharing stopped')
            kind, command = operation(json.loads(bytes(sock.readLine())), self.actions)
            s = self.session
            if kind == 'status':
                self.reply(sock, text=status_text(s.name, self.actions, self.auto_read, self.auto_commands)); return
            read = kind == 'read'
            payload = redact_secrets('\n'.join(row.rstrip() for row in s.screen.display))[-6000:] if read else command
            # approved for all future requests of this kind (AI > MCP Sharing turns it off again)
            if self.auto_read if read else self.auto_commands:
                if read:
                    self.reply(sock, text=payload or '(empty screen)')
                    self.note(f'MCP: shared a screen excerpt of {s.name} (auto-approved)')
                else:
                    self.connection.send(payload + '\r')
                    self.note(f'MCP: sent "{payload}" to {s.name} (auto-approved)')
                    self.reply(sock, text='Command sent. Request output separately to review the result.')
                return
            if self.prompt: raise ValueError('Another request is awaiting approval')
            box = QMessageBox(self.app); box.owner = sock; self.prompt = box
            box.setWindowTitle('MMTE · Local MCP request'); box.setTextFormat(Qt.TextFormat.PlainText)
            box.setText(f'Share this excerpt from {s.name} with the requesting MCP client?\nReview Details before allowing.' if read else f'Send this command and Enter to {s.name}?\n\n{payload}\n\nApprove only at an idle POSIX shell prompt.')
            if read: box.setDetailedText(payload or '(empty screen)')
            allow = box.addButton('Share excerpt' if read else 'Send command', QMessageBox.ButtonRole.AcceptRole)
            always = box.addButton('Always share excerpts' if read else 'Always allow commands', QMessageBox.ButtonRole.AcceptRole)
            always.setToolTip('Approve this and all future requests of this kind. Turn it off in AI > MCP Sharing.')
            deny = box.addButton(QMessageBox.StandardButton.Cancel); box.setDefaultButton(deny); box.setEscapeButton(deny)
            def finish(_):
                if self.prompt is box: self.prompt = None
                try:
                    if sock not in self.clients: return
                    if box.clickedButton() is always:
                        self.set_auto('mcp_auto_read' if read else 'mcp_auto_commands', True)
                    if box.clickedButton() not in (allow, always) or not self.valid() or self.session is not s:
                        self.reply(sock, error='Request denied or sharing stopped'); return
                    if read: self.reply(sock, text=payload or '(empty screen)')
                    elif self.actions and sock.state() == QLocalSocket.LocalSocketState.ConnectedState:
                        self.connection.send(payload+'\r'); self.reply(sock, text='Command sent. Request output separately to review the result.')
                except Exception:
                    self.reply(sock, error='Could not complete the request')
                finally: box.deleteLater()
            box.finished.connect(finish); box.setWindowModality(Qt.WindowModality.NonModal); box.show()
        except (TypeError, KeyError, ValueError, UnicodeError) as exc:
            self.reply(sock, error=str(exc))
