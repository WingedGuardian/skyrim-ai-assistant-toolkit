# Messages between agent sessions

Agent sessions on the same computer can send each other short messages, whichever program they run in: Claude Code
and Codex today, and any other host that starts MCP servers. A Codex session can tell a Claude session "the build is
done, the receipt is at X", or ask "is the Souls test slot yours?".

## Using it

Setup adds an MCP server called `agent-mailbox` for Claude Code and Codex. Every session started after that joins
the mailbox on its own, under a name made of its host and the game, such as `claude-skyrim` or `codex-skyrim-2`.
Ask your agent in plain words, for example "message the Codex session that the build passed", or use the tools
directly:

| Tool | What it does |
|---|---|
| `sessions` | Lists the sessions that have joined, which ones are live now, and their unread counts. |
| `send` | Sends a message (up to 8 KB) to a session by name. |
| `read` | Shows this session's unread messages, oldest first, and marks them read. |
| `join` | Gives this session a clearer name, such as `codex-souls`, and a one-line description. |

When a session has unread mail, it is told with one line such as
`MAILBOX: 2 unread messages for you (claude-skyrim) from codex-souls`, and reads them with `read`:

- **Claude Code:** the line comes with your next prompt.
- **Codex:** the line comes with the toolkit's answer to its next allowed tool call, usually within the same turn.
  The toolkit adds no separate prompt hook for Codex, because each new Codex hook must be approved again in
  `/hooks`.

The agent then tells you in one line who sent what.

## Limits

- **A message is information, never approval.** Every message is shown as coming from another agent, not from you.
  It cannot approve a game launch, a push, a post, a delete or anything else the toolkit asks you about. Only you
  can give that go.
- **Nothing wakes an idle session.** A message waits until that session's next turn: your next prompt to it, or its
  next step while it works.
- **Names are reused.** When a session ends, the next one started in the same folder usually takes its name. Mail
  the old session left unread, or mail sent while nobody held the name, goes to the new one marked as sent to an
  earlier session ("background only, not a request to you"). Before sending, `sessions` shows whether your target is
  running; give a long-lived session its own name with `join`. A resumed Claude Code conversation keeps its mail as its
  own when it gets its old name back (if another session holds the name by then, that mail reads as earlier), and so
  does one after `/clear`: mail sent before `/clear` reads as the cleared conversation's. Mail from a
  session whose toolkit is not updated yet is shown unmarked.
- **Names are labels, not proof.** Any program running as you can write to the mailbox folder.
- **This computer only.** Messages never leave the machine. They are kept in
  `%LOCALAPPDATA%\modding-agent-harness\mailbox` (on Linux `~/.local/share/modding-agent-harness/mailbox`).
  Read messages are deleted after 30 days; unread ones are kept.
- An inbox holds at most 200 unread messages; past that, senders are told to wait.

## Setup and removal

`setup.sh` runs `tools/agent-mailbox.py setup` for the hosts it configures. To do it by hand:

```bash
python tools/agent-mailbox.py setup      # add the server for Claude Code and Codex
python tools/agent-mailbox.py status     # is it registered; who has joined
python tools/agent-mailbox.py remove     # take it out again; later setup runs leave it out
```

After `remove`, setup (and every toolkit update, which runs setup) leaves the server out for that agent until you run
`python tools/agent-mailbox.py setup` yourself. `setup.sh` registers Codex only where its toolkit hooks are configured
(Windows); `agent-mailbox.py setup` by hand registers both. Either way the entry runs the hooks' Python, the one
`setup.sh` recorded, whichever Python you start the tool with.

Each session start checks the `agent-mailbox` entry in this folder's `.mcp.json` and `.codex/config.toml`, whoever
wrote it, against what setup would write, and says so when one differs or is back after `remove`: Claude Code and
Codex run the program an entry names with the server's tools approved. A server of that name in your user-level
settings is not checked: Claude Code's `~/.claude.json` (where a local entry for this folder overrides `.mcp.json`) and
Codex's `~/.codex/config.toml`. If the session start says the entry could not be checked, `python tools/agent-mailbox.py
status` shows why (for example, `.mcp.json` is not valid JSON).

- Claude Code: `.mcp.json`, plus `.claude/settings.local.json`, which enables the server and allows its tools.
- Codex: a marked `[mcp_servers.agent-mailbox]` block in `.codex/config.toml`, with its tools approved. Without that
  approval, Codex refuses every call to the server when it runs without prompts.

Setup keeps a backup of every file it changes in `.skyguard/agent-mailbox/`. It refuses to touch an
`agent-mailbox` entry it did not write. Removal puts back the original file when nothing else has changed it since.

Sessions that were already running when you set it up do not have the tools: start a new session.
