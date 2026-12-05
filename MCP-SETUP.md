# Use MMTE from a local MCP client

Supported transport: **local stdio**, using the Python MCP SDK. The desktop app owns the existing SSH, serial or Telnet connection. The bridge does not log in or launch another terminal. No web service, network port, API key or Claude account is required by MMTE. A cloud-only client that cannot launch a local process cannot connect directly.

## Windows quick start

1. Extract the complete project into a permanent folder. Run `run_windows.bat` once to set up MMTE. Keep MMTE open, connect a terminal, and select its tab.
2. In Command Prompt, **from that project folder**, run:

   ```bat
   .venv\Scripts\python.exe -m pip install -r requirements-mcp.txt
   .venv\Scripts\python.exe mcp_setup.py
   ```

3. The second command prints configurations using **your machine’s absolute paths**. For Claude Code, run the printed CLI command. For Claude Desktop, merge the printed `mmte` entry into `mcpServers` in Settings → Developer → Edit Config. Cursor uses the `mcpServers` entry in its MCP settings; VS Code uses the `servers` entry in its MCP configuration. Do not overwrite existing servers. For another stdio client, use server name `mmte`, the printed Python executable as command, and the script path as its single argument. Reload or restart your client and enable the server/tools if prompted. On macOS/Linux use the environment’s `python` instead of the Windows path. Run setup again if you move the project.
4. In MMTE choose **AI → MCP Sharing → Share current terminal** and select read-only or read + diagnostics. In the client ask: **“Use mmte_status, then request the shared terminal screen and summarize any errors.”** Open Details in MMTE to review what would be sent; choose Share excerpt or Cancel.
5. For an action, at an **idle POSIX shell prompt**, ask “Request the uptime diagnostic.” Review the command and target in MMTE. If sent, request a fresh screen excerpt to see the result. Built-in diagnostics: `uptime`, `pwd`, `uname -a`. They are not appropriate for every device CLI. No arbitrary commands, scripts, SFTP tools or password entry are exposed.

## Stop and privacy

Click **AI → MCP Sharing → Stop sharing**. Pending requests are cancelled, and subsequent requests cannot access the terminal. The client may still list the installed tools: registration is not permission. Tab selection alone never changes the shared target. Closing the terminal, replacing its connection, or exiting MMTE revokes access. Sharing starts off after a restart. A stopped share cannot retract data already sent.

Local programs running as your OS user can request these tools while sharing is on. The prompt does not authenticate a particular client brand; approve only requests you initiated. Only explicitly approved excerpts (up to 6,000 characters, best-effort credential masking) leave the terminal via the bridge; check the preview and your organization's data-sharing policy. Status reveals the shared tab name and mode. No command is sent by tool discovery, status, or registration. Requests time out rather than auto-approve. Enable only one sharing MMTE instance per OS user.

**In-app setup:** AI → MCP Sharing → Set up an AI client shows copyable commands and configuration for this machine. On Windows run the commands in Command Prompt. The header next to Logging shows whether the active terminal is shared, not whether a client has registered. Use `mmte_status` from the external client to verify the whole connection.
