"""Local IPC address and the tool allowlist, enforced inside MMTE."""
import hashlib
import os
import stat
import tempfile
from pathlib import Path

COMMANDS = {'system_version': 'uname -a', 'uptime': 'uptime', 'working_directory': 'pwd'}
MAX_COMMAND = 1000


def check_command(command):
    """One line of printable text: nothing that could hide extra lines or keystrokes from the preview."""
    if not isinstance(command, str) or not command.strip():
        raise ValueError('Command is empty')
    if len(command) > MAX_COMMAND:
        raise ValueError(f'Command is longer than {MAX_COMMAND} characters')
    if any(ord(c) < 32 or 0x7f <= ord(c) < 0xa0 or c in '\u2028\u2029' for c in command):
        raise ValueError('Commands must be a single line without control characters')
    return command.strip()


def endpoint():
    if os.name == 'nt':
        return 'mmte-mcp-' + hashlib.sha256(str(Path.home()).casefold().encode()).hexdigest()[:24]
    path = Path(tempfile.gettempdir()) / f'mmte-mcp-{os.getuid()}'
    path.mkdir(mode=0o700, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError('Unsafe local socket directory permissions')
    return str(path / 'bridge')


def operation(request, actions):
    if not isinstance(request, dict): raise ValueError('Malformed request')
    if request == {'tool':'status'}: return 'status', None
    if request == {'tool':'read'}: return 'read', None
    if set(request) == {'tool','diagnostic'} and request['tool'] == 'diagnostic':
        if not actions: raise ValueError('Sharing is read-only')
        key = request['diagnostic']
        if isinstance(key, str) and key in COMMANDS: return 'diagnostic', COMMANDS[key]
    if set(request) == {'tool','command'} and request['tool'] == 'command':
        if not actions: raise ValueError('Sharing is read-only')
        return 'command', check_command(request['command'])
    raise ValueError('Unsupported request')


def auto_text(auto_read=False, auto_commands=False):
    parts = [name for name, on in (('reads', auto_read), ('commands', auto_commands)) if on]
    return ' · auto: ' + ', '.join(parts) if parts else ''


def sharing_label(current, shared, actions=False, auto_read=False, auto_commands=False):
    if shared is None:
        return 'MCP: OFF'
    mode = ('read + commands' if actions else 'read only') + auto_text(auto_read, auto_commands and actions)
    if current is shared:
        return f'MCP: ON ({mode})'
    return f'MCP: OFF here · Sharing {shared.name} ({mode})'


def status_text(name, actions, auto_read=False, auto_commands=False):
    mode = 'read + commands' if actions else 'read only'
    approval = []
    approval.append('screen reads: ' + ('automatic' if auto_read else 'operator approves each'))
    if actions:
        approval.append('commands: ' + ('automatic' if auto_commands else 'operator approves each'))
    return f'Shared terminal: {name}. Mode: {mode}. Approval: ' + '; '.join(approval) + '.'
