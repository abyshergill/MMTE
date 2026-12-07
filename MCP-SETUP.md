# Use MMTE from a local MCP client

MMTE can share **one terminal** with an AI client running on the same computer, over the Model Context
Protocol (MCP, stdio transport). The desktop app keeps owning the SSH, serial, Telnet or raw TCP connection:
the MCP server does not log in anywhere and does not open another terminal. No web service, network port,
API key or Claude account is needed by MMTE. A cloud-only client that cannot launch a local program cannot
connect.

The `mmte` program itself is the MCP server: `mmte --mcp` speaks MCP on stdin/stdout and forwards each tool
call to the running app. There is nothing else to install.

## Set up once

1. Start MMTE, then open **AI → MCP Sharing → Set up an AI client…**. It shows, with this machine's path to
   `mmte`:
   - **Claude Code**: a `claude mcp add --transport stdio --scope user mmte -- <path>/mmte --mcp` command
     to run in a terminal.
   - **Claude Desktop / Cursor**: an `mcpServers` entry. Merge the `mmte` entry into the existing settings
     (Claude Desktop: Settings → Developer → Edit Config); do not overwrite other servers.
   - **VS Code (mcp.json)**: a `servers` entry with `"type": "stdio"`.
   - **Test (terminal)**: `mmte --mcp-check` prints what is shared right now.
   You can also print all of these with `mmte --mcp-setup`.
2. Reload or restart the client and enable the `mmte` server or its tools if asked. Run the setup again if
   you move the program.

## Share a terminal

1. Connect the terminal you want to share and select its tab.
2. Choose **AI → MCP Sharing → Share current terminal: read requests**, or **read + command requests**.
   The header shows `MCP: ON (read only)` or `MCP: ON (read + commands)`. On another tab it shows
   `MCP: OFF here · Sharing <name> (...)`. `MCP: ON` means sharing is enabled, not that a client is connected.
3. In the client ask: *"Use mmte_status, then request the shared terminal screen and summarize any errors."*
   MMTE asks you first. Open **Details** to see exactly what would be sent, then choose **Share excerpt** or
   **Cancel**.
4. To run a command, share with **read + command requests** and ask, for example, *"Run `ls -al` in the
   shared terminal and summarize the output."* The client uses `mmte_run_command`; MMTE shows the exact
   command and the target terminal. Choose **Send command** (this one only), **Always allow commands**
   (this one and all later ones) or **Cancel**. The client then reads the result with `mmte_read_output`.
   A command is one line of printable text (at most 1,000 characters, no Enter, Escape or other control
   keys), so the preview is exactly what is typed, followed by Enter. Send commands only at a prompt that
   expects them. The built-in diagnostics (`uname -a`, `uptime`, `pwd` via `mmte_request_diagnostic`) count
   as commands. No scripts, SFTP or password entry are exposed.

### Approve each time or automatically

By default MMTE asks before every screen excerpt and every command. Change this at any time in
**AI → MCP Sharing**:

- **Auto-approve screen reads**: excerpts are shared without asking.
- **Auto-approve commands**: commands are typed without asking (only while sharing is *read + commands*;
  read-only sharing still refuses every command).

The **Always share excerpts** / **Always allow commands** buttons in the approval box turn the same options
on. They stay on after a restart until you untick them, but sharing itself always starts off. The header
shows them, for example `MCP: ON (read + commands · auto: commands)`, and each auto-approved request is
noted in the status bar. `mmte_status` tells the client which approvals are automatic.

Tools:

| Tool | What it does |
|---|---|
| `mmte_status` | Which terminal is shared and in which mode (no approval needed). |
| `mmte_read_output` | A reviewed, credential-masked excerpt of the shared screen (up to 6,000 characters). |
| `mmte_request_diagnostic` | One of `system_version`, `uptime`, `working_directory`, after your approval. |
| `mmte_run_command` | One command line (e.g. `ls -al`) typed into the shared terminal, after your approval. |

## Stop and privacy

- **AI → MCP Sharing → Stop sharing** ends it. A pending request is answered "denied", and later requests
  get "Sharing is off". Closing the shared tab, disconnecting or replacing its connection, or quitting
  MMTE also stops sharing. Sharing always starts off after a restart.
- Switching tabs never changes which terminal is shared.
- Only one request waits for approval at a time ("Another request is awaiting approval"). At most four
  clients are served at once, and a request that is not answered within 45 seconds is dropped. Nothing is
  approved automatically unless you turned on auto-approval. With **Auto-approve commands** on, any local
  program running as your user can type commands into the shared terminal while sharing is on: turn it on
  only while you need it.
- Any program running as your user can ask while sharing is on. The prompt cannot tell which client is
  asking, so approve only requests you started. Masking of passwords and tokens is best effort: read the
  preview and follow your organisation's data-sharing rules. Data already sent cannot be taken back.
- The client may keep listing the tools after you stop sharing: registration is not permission.

## How it connects

- **macOS / Linux**: a Unix socket at `$TMPDIR/mmte-mcp-<uid>/bridge`. The folder is created 0700 and refused
  if anyone else owns it or can open it.
- **Windows**: a loopback TCP port. Its port and a random token are written to
  `%USERPROFILE%\.modern_multi_terminal_emulator\mcp-bridge.json`, which only your account can read; a
  client must present the token first.
- Only one MMTE window per user can share at a time.

Requests are single JSON lines (`{"tool":"status"}`, `{"tool":"read"}`,
`{"tool":"diagnostic","diagnostic":"uptime"}`, `{"tool":"command","command":"ls -al"}`) and the app checks
every request itself. Anything else is refused ("Unsupported request"), and commands are refused in read-only mode
("Sharing is read-only").
