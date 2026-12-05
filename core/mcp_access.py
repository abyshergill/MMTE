"""Local IPC address and the tool allowlist, enforced inside MMTE."""
import hashlib
import os
import stat
import tempfile
from pathlib import Path

COMMANDS = {'system_version': 'uname -a', 'uptime': 'uptime', 'working_directory': 'pwd'}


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
    raise ValueError('Unsupported request')


def sharing_label(current, shared, actions=False):
    if shared is None:
        return 'MCP: OFF'
    mode = 'read + diagnostics' if actions else 'read only'
    if current is shared:
        return f'MCP: ON ({mode})'
    return f'MCP: OFF here · Sharing {shared.name} ({mode})'
