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
2. Choose **AI → MCP Sharing → Share current terminal: read requests**, or **read + diagnostic requests**.
   The header shows `MCP: ON (read only)` or `MCP: ON (read + diagnostics)`. On another tab it shows
   `MCP: OFF here · Sharing <name> (...)`. `MCP: ON` means sharing is enabled, not that a client is connected.
3. In the client ask: *"Use mmte_status, then request the shared terminal screen and summarize any errors."*
   MMTE asks you first. Open **Details** to see exactly what would be sent, then choose **Share excerpt** or
   **Cancel**.
4. With diagnostics enabled, at an **idle POSIX shell prompt**, ask *"Request the uptime diagnostic."* MMTE
   shows the command and the target terminal; **Send command** types it followed by Enter. Then request a
   fresh excerpt to see the result. Built-in diagnostics: `uname -a` (system_version), `uptime`, `pwd`
   (working_directory). They do not suit every device CLI. No arbitrary commands, scripts, SFTP or password
   entry are exposed.

Tools:

| Tool | What it does |
|---|---|
| `mmte_status` | Which terminal is shared and in which mode (no approval needed). |
| `mmte_read_output` | A reviewed, credential-masked excerpt of the shared screen (up to 6,000 characters). |
| `mmte_request_diagnostic` | One of `system_version`, `uptime`, `working_directory`, after your approval. |

## Stop and privacy

- **AI → MCP Sharing → Stop sharing** ends it. A pending request is answered "denied", and later requests
  get "Sharing is off". Closing the shared tab, disconnecting or replacing its connection, or quitting
  MMTE also stops sharing. Sharing always starts off after a restart.
- Switching tabs never changes which terminal is shared.
- Only one request waits for approval at a time ("Another request is awaiting approval"). At most four
  clients are served at once, and a request that is not answered within 45 seconds is dropped. Nothing is
  ever approved automatically.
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
`{"tool":"diagnostic","diagnostic":"uptime"}`) and the app checks every request against this allowlist
itself. Anything else is refused ("Unsupported request"), and diagnostics are refused in read-only mode
("Sharing is read-only").
