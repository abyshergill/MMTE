"""Print per-machine configuration; never change client settings automatically."""
import json
import sys
import subprocess
import shlex
import os
from pathlib import Path


def configurations(python, script):
    launch = {'command':str(python), 'args':[str(script)]}
    return {'Claude Desktop / Cursor': {'mcpServers':{'mmte':launch}},
            'VS Code (mcp.json)': {'servers':{'mmte':dict(type='stdio', **launch)}}}


def setup_sections(executable=None, root=None):
    python = Path(executable or sys.executable)
    if python.name.lower() == 'pythonw.exe':
        python = python.with_name('python.exe')
    root = Path(root) if root else Path(__file__).resolve().parent
    script = root / 'mmte_mcp.py'
    quote = subprocess.list2cmdline if os.name == 'nt' else shlex.join
    install = quote([str(python), '-m', 'pip', 'install', '-r', str(root/'requirements-mcp.txt')])
    register = quote(['claude','mcp','add','--transport','stdio','--scope','user','mmte','--',str(python),str(script)])
    return {'Install (terminal)':install, 'Claude Code':register,
            **{name:json.dumps(cfg, indent=2) for name,cfg in configurations(python,script).items()}}


if __name__ == '__main__':
    for name, text in setup_sections().items():
        print(name + ':', text, sep='\n')
