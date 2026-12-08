# Modern Multi Terminal Emulator — Rust edition

A native Rust application (egui / eframe). It keeps the features of the original Python
version: multi-tab **SSH / Telnet / Serial** terminals, Tera Term (`.ttl`) and Python scripting, macro
recording, per-terminal logging, the SFTP browser with jump hops, the built-in text editor, the
Multi-Script Suite, Python plugins and the AI Test Engineer.

## Run

```bash
./run.sh            # macOS / Linux (installs Rust with rustup if needed)
run_windows.bat     # Windows (needs Rust from https://rustup.rs)
cargo run --release
```

The first build downloads and compiles the dependencies (a few minutes; OpenSSL is built from source
so no system library is required). Python 3 is only needed to run `.py` scripts and plugins.

## What is where

| Area | Rust module |
|---|---|
| Terminal emulation, sessions, logging, waiting | `src/session.rs` (vt100 screen with 5000 lines of scrollback) |
| SSH / Telnet / Serial | `src/conn.rs` (libssh2, raw TCP with IAC handling, serialport) |
| Clean log files (no escape-code garbage) | `src/logclean.rs` |
| Macro recorder (keeps the prompt as a comment) | `src/macrorec.rs` |
| Syntax colours in the terminal | `src/highlight.rs` |
| TTL interpreter + Python bridge | `src/script.rs`, `src/prelude.py` |
| Plugins (menu items, script functions, output hooks) | `src/plugins.rs` |
| SFTP + jump hops | `src/sftp.rs`, `src/ui/windows.rs` |
| SSH host trust, legacy DSA user keys | `src/hostkeys.rs`, `src/dsa.rs` |
| Wheel / history-bar scrolling | `src/scrolling.rs`, `src/ui/term_view.rs` |
| MCP sharing (bridge + `mmte --mcp` server) | `src/mcp.rs`, `src/ui/mcp_sharing.rs` |
| Text editor | `src/editlogic.rs`, `src/ui/editor.rs` |
| Multi-Script Suite | `src/suite.rs` |
| AI assistant | `src/ai/*`, `src/ui/ai_panel.rs` |

Settings, profiles, logs, macros, LLM config and RAG memories use the same folder
(`~/.modern_multi_terminal_emulator`) and file formats as the Python version, so existing data keeps working.

## Scripts and plugins

Python scripts run in a `python3` subprocess that talks to the app, so `send`, `wait`, `sleep`, `alert`,
`input`, `connect_*`, `log_on/off`, `terminal_*` and `run_script` behave exactly as before. Set `MMTE_PYTHON`
to choose the interpreter. Plugins are `.py` files in `plugins/` (next to the program) or
`~/.modern_multi_terminal_emulator/plugins`; see `plugins/example_hello.py` and the **Plugins** menu
(`api.add_menu_action`, `api.add_script_function`, `api.on_output`, `api.send`, `api.status`, ...).

## Appearance

**View → Appearance** sets the terminal typeface (any installed fixed-width font; default Consolas,
falling back to the built-in monospace font), font size (default 14), terminal foreground and background,
and the cursor shape (**Block** or **Line**; both blink). The small sun / moon icon in the header switches
between the light and dark interface. Default terminal colours follow the theme, and colours you pick
yourself win over it (*Use theme default* goes back). Every choice is applied at once and remembered.

The View menu also holds **Terminal Syntax Highlighting**, **Open vi / vim / nano in Built-in Editor**
(off by default: editors run in the terminal) and **Show/Hide Sidebar** (Ctrl+B; while a terminal is
connected on Windows / Linux, Ctrl+letters go to the remote program instead).

## Connections

- **SSH**: choose the **Login method**. *Password* shows the password field; *Private key* shows the key
  file (Browse…) and an optional **Key passphrase** that is never saved. RSA, ECDSA and Ed25519 keys work,
  and so do legacy 1024-bit **DSA** keys in PEM form for old devices (user login only; DSA is never accepted
  as a server host key; macOS and Linux builds only, because the Windows build has no OpenSSL). The SSH agent and `~/.ssh` default keys are tried only when you give neither a
  password nor a key file. **Terminal type** is xterm or vt100. Profiles store host, user, port, key path and
  terminal type, never the password or passphrase; loading a profile picks the login method from whether it
  has a key. Kerberos (GSSAPI) is not available in this SSH client; an older profile that asks for it fails
  with a clear message until you clear it.
- **Scrolling**: the mouse wheel and touchpad scroll the history smoothly (one notch = 3 lines, partial
  touchpad movement adds up). The 14 px bar beside the terminal shows where you are in the history: drag
  it, or click the track to move a page; the bottom is live output.
- **SFTP browser**: a sortable table with Name, Permissions, File size and Modified (local time). Big
  folders load 20 entries at a time (**‹ Previous** / **Next ›**; the next page is read from the server only
  when you ask). Filter the page by name, size (under 1 KiB … 100 MiB or more; folders are hidden by a size
  filter) and date. **Search location** finds files and folders by partial name anywhere below the current
  folder (links are not followed; **Next 20 matches**, **Stop**; double-click a match to open its folder).
  **Disk usage…** runs `du -sh` for the selected item only. Every listing, search and measurement runs on its
  own SSH channel and stops when you change folder, switch hops or close the browser.
- **Telnet** reports the window size to the device (NAWS), so long lines wrap and full-screen editors fit.
  `Ctrl+]` (or `Ctrl+5`) leaves a direct Telnet tab. Inside SSH the same key reaches a nested telnet client
  (type `quit` at `telnet>`). `Ctrl+[` sends Escape.
- **Raw TCP** (Connection → Raw TCP...): a UTF-8 console over plain TCP with saved profiles. There is no
  Telnet negotiation and no encryption, so prefer SSH for anything sensitive.
- On Windows / Linux, `Ctrl+V` and `Ctrl+X` go to the remote program (nano: next page / exit); paste with
  `Ctrl+Shift+V` or the right-click menu.

## MCP: let a local AI client read the terminal

**AI → MCP Sharing** shares the current terminal with an AI client on this computer (Claude Code, Claude
Desktop, Cursor, VS Code ...). The app binary is also the MCP server: register `mmte --mcp` once (**AI → MCP
Sharing → Set up an AI client…** shows the exact command and JSON for this machine). Tools: `mmte_status`,
`mmte_read_output` (a credential-masked excerpt you review and approve) and `mmte_request_diagnostic`
(`uname -a`, `uptime` or `pwd`, sent only after you approve). Details in [MCP-SETUP.md](MCP-SETUP.md).

## Macro recording: Python or Tera Term

**Utility → Macro format** chooses what a recording is saved as. With Python 3 installed the default is
a Python script; without it the default is a Tera Term `.ttl` macro, which replays with no Python at all.
Both keep the prompt of every command as a comment, and neither stores passwords (the Python macro uses
`input(...)`, the `.ttl` macro uses `passwordbox`, so you are asked when it runs). The `.ttl` interpreter
understands `#13`-style character codes and concatenated strings (`'it'#39's'`), `inputbox` and `passwordbox`
(answer in `inputstr`).

## AI assistant

Providers: OpenAI, Anthropic, Gemini, Groq, Mistral, DeepSeek, xAI, OpenRouter, Together, Ollama, LM Studio,
llama.cpp server and any custom OpenAI-compatible endpoint, with native tool calling and a JSON-in-prompt
fallback. **A local `.gguf` file is not run in-process in this edition** — serve it with Ollama or
`llama-server -m model.gguf` and choose that provider. Embedding for RAG uses Ollama or OpenAI-compatible
servers, with a keyword (BM25) fallback when none is reachable.

## Security

- **SSH host keys are verified** before any password or key is offered, for terminals and for every SFTP
  jump hop. Keys are checked against `~/.ssh/known_hosts` and the app's own pins (per `host:port`). A new
  host must be approved in **Verify SSH server** (compare the SHA256 fingerprint with your administrator's
  copy; Cancel is the safe answer). Without anyone to ask, the connection is refused. A host whose key
  **changed** is always blocked, with no prompt: verify the replacement with your administrator and remove
  the old line from `~/.modern_multi_terminal_emulator/known_hosts`.
- **MCP sharing is off until you turn it on**, covers one terminal, and every screen excerpt or diagnostic
  command needs your approval in the app. See [MCP-SETUP.md](MCP-SETUP.md).
- **Passwords are never written to disk.** Profiles store host, user and port only. The SSH password and
  key passphrase are kept in memory only while the terminal is connected, password prompts in scripts and macros are masked,
  and recorded macros never contain a typed password.
- **Private files.** The settings folder is owner-only (0700) and everything in it - API keys, saved
  host keys, RAG memories - and new log files are created owner-only (0600).
- **API keys are not sent over plain HTTP** to anything but this machine or a private network address.
- **Cloud models see masked text.** Passwords and tokens in terminal output (attached scrollback, tool
  results, command output) are masked before they are sent to a non-local model.
- **The AI only acts on what you asked.** Tools that change something are offered only when the request
  calls for them, connection details and file paths must come from your own message, and with
  *LLM → Terminal* off every command waits for your approval.
- **SFTP never follows symbolic links** when deleting or copying folders, rejects file names that could
  escape the destination folder, and refuses oversized files.
- **Plugins and the Python bridge.** Plugins load only from the program's `plugins/` folder and your
  settings folder - never from the current working directory. The bridge is not written to a temp file
  and ignores Python files in the working directory.
- **Pasted text** cannot break out of bracketed-paste mode, and escape characters are stripped from it.
- Telnet and serial are unencrypted by nature; use SSH whenever the device supports it.

`cargo audit` reports no known vulnerabilities in the dependencies.

## Tests

```bash
cargo test
```

The suite includes end-to-end tests against a real SSH server (`tests_support/ssh_server.py`, needs Python
with `paramiko`): shell sessions, SFTP, jump hops, remote editing and scripts. They skip themselves when
paramiko is not available.

## Developer switches

`MMTE_SCREENSHOT=out.png` saves a screenshot and quits; `MMTE_DEMO=1` pre-fills the terminal; `MMTE_DEMO_LIGHT=1` shows the light theme without saving it;
`MMTE_DEMO_WINDOW=ssh|sshkey|telnet|raw|serial|sftp|mcp|suite|profiles|plugins|samples|about|editor|ai|llm|rag` opens a window;
`MMTE_AUTOTELNET=host:port` connects at start-up.
