# Messages between agent sessions

Agent sessions on the same computer can send each other messages, whichever program they run in: Claude Code, Codex,
Antigravity and OpenCode, and any other host that starts MCP servers. A Codex session can ask a Claude session "is the Souls test
slot yours?", and the Claude session looks it up and answers, without you carrying anything between the windows.

## Using it

Setup adds an MCP server called `agent-mailbox`. Every session started after that joins the mailbox on its own, under a
name made of its host and the game, such as `claude-skyrim` or `codex-skyrim-2`. Ask your agent in plain words, for
example "ask the Codex session called Review plan which option it prefers", or use the tools directly:

| Tool | What it does |
|---|---|
| `sessions` | Lists the sessions: name, title, what each is doing (idle, busy, interrupted, closed), and unread mail. |
| `send` | Sends a message (up to 8 KB) to a session by name or title, and says what happened to it. |
| `read` | Shows this session's waiting messages, oldest first. Usually they have arrived by themselves. |
| `join` | Gives this session a clearer name, such as `codex-souls`, and a one-line description. |

**What the other session does with it.** It gets the message as a teammate's request: it acts on it, within what that
session may already do, and answers the sender. If only you can decide something in it, it asks you, and tells the sender
that it is waiting for you. **A message is never your approval:** not for a game launch, a push, a post, a delete or a
change of permissions, whatever it says. Only you can give that go.

**What you see of it.** Codex from 0.180.0 on shows who wrote and what they wrote. How the agent is to treat the message
goes to the agent alone. OpenCode does the same. Claude Code and Antigravity show it as one line below the message. A Codex window
started with `-c`, `--profile` or `--no-daemon` shows all of it, so start Codex without those options where you can.

**Claude Code to Claude Code** goes through Claude Code's own messaging (`ListAgents`, then `SendMessage`). `send` refuses
between two running Claude Code sessions and names those tools. For a session they cannot reach, your agent calls `send`
again with `native_unavailable` set to true.

## How a message arrives

| The other session is | When it is idle | When it is working |
|---|---|---|
| Codex, started with `codex` or `codex resume` | starts at once | gets it within the running turn |
| Codex, started with `-c`, `--profile` or `--no-daemon` | starts within about 10 seconds | gets it when the turn ends |
| Claude Code | starts at once | gets it within the running turn, or right after it |
| Antigravity | starts at once | as your Antigravity setting for messages says |
| OpenCode | starts at once | gets it at the next step of the running turn |
| any other host | sees it when it next reads its mail | the same |

- **Codex:** use 0.180.0 or newer. 0.179.0 works on a message without showing it in the window. A window started with
  `-c`, `--profile` or `--no-daemon` shows a message as if it had been typed there; the text says that it was not. If you
  interrupted such a window's last turn, Codex keeps the message until you type something there, and the sender is told.
- **Claude Code:** a hook the toolkit registers waits in the background each time a turn ends. It needs Claude Code
  2.1.358 or newer and a session you are at (`claude -p` runs are left out). A session is reached from the end of its
  first turn until six hours after its last one. If you interrupt a turn that a message started, it is reached again after
  its next turn, and the sender is told so.
- **Antigravity:** the agent starts one small command in the background that waits for messages, when the mailbox asks for
  it. An Antigravity window has no mailbox tools in its first turn, so it is reached from a later turn on. To be asked
  nothing, allow the server and the command in `~/.gemini/antigravity-cli/settings.json` under `permissions.allow`:
  `mcp(agent-mailbox/*)`, and `command(...)` with the whole command line the mailbox gives.
- **OpenCode:** a plugin in `.opencode/plugins/` hands messages over from inside the window (V1 command line; see
  [Using the toolkit with OpenCode](opencode.md)). Every session is reached from its first turn in a window on. When you
  open an earlier session again, type something there first: OpenCode does not say which session a window shows before
  that. While a session waits for your answer to a question, new messages wait too. A session open in two windows gets its
  messages in the one you used last. `opencode run` is left out.
- **A closed session** is never opened by a message. The sender is told, and the message arrives when you open it again.
  Codex keeps a conversation running for about a minute after you close its window; a message in that minute is still
  worked on there.
- **A message may come twice**, marked "it may be a repeat", when the mailbox could not see whether it arrived.

A message starts an ordinary turn: it uses your plan like any other, and runs with the permissions that session already
has. So that two agents cannot go on answering each other without end, one session gets at most 60 deliveries an hour
and 500 a day. Past that, messages wait, and the sender is told which limit it is and when the next one goes.

To stop messages from starting sessions, on this whole computer and at once:

```bash
python tools/agent-mailbox.py wake off       # and: wake on, wake status
```

Messages then wait until a session reads its mail. `MODDING_HARNESS_MAILBOX_WAKE=off` in the environment does the same for
the programs started with it, except Codex: the sender hands Codex its mail, so there only `wake off` helps. Switching it back on is yours to do: `wake on` is refused unless you run it in your own
terminal (on Windows: PowerShell or Command Prompt), so an agent that a message asks to do it is stopped. That is a
check, not a lock: the switch is a file in the mailbox folder. After `wake on`, a Claude Code session is reached again
from its next turn end.

## Limits

- **A name stays with its conversation.** A resumed session takes its own name back, with its mail and its description:
  Claude Code at once, a Codex window started with `-c`, `--profile` or `--no-daemon` within a minute, the others at their
  first mailbox use. A new session gets a new name, never one that
  another session had. A session that renames itself with `join` keeps the new name; a message to the old one follows it.
  After `/clear` the name belongs to the new conversation. Names of sessions that ended lapse after 30 days, or 2 days
  when nobody ever wrote to them.
- **Titles** come from Claude Code, Codex and OpenCode themselves; Antigravity sessions have only a name. When two open sessions share one, `send` names both and sends
  nothing.
- **Names and titles are labels, not proof.** Any program running as you can write to the mailbox folder.
- **This computer only.** Messages never leave the machine. They are kept in
  `%LOCALAPPDATA%\modding-agent-harness\mailbox` (on Linux `~/.local/share/modding-agent-harness/mailbox`).
  Read messages are deleted after 30 days; unread ones are kept.
- An inbox holds at most 200 unread messages; past that, senders are told to wait.

## Setup and removal

`setup.sh` runs `tools/agent-mailbox.py setup` for the hosts it configures. To do it by hand:

```bash
python tools/agent-mailbox.py setup      # add the server for the agents set up here
python tools/agent-mailbox.py status     # is it registered; who has joined
python tools/agent-mailbox.py remove     # take it out again; later setup runs leave it out
```

After `remove`, setup (and every toolkit update, which runs setup) leaves the server out for that agent until you run
`python tools/agent-mailbox.py setup` yourself. `setup.sh` registers Codex only where its toolkit hooks are configured
(Windows), and Antigravity where `--agent antigravity` set it up; `agent-mailbox.py setup` by hand registers Claude
Code, Codex and OpenCode, and Antigravity where its toolkit hook is registered. Either way the entry runs the hooks' Python, the one
`setup.sh` recorded, whichever Python you start the tool with.

Each session start checks the `agent-mailbox` entry in this folder's `.mcp.json`, `.codex/config.toml`,
`.agents/mcp_config.json` and `.opencode/opencode.json`, whoever
wrote it, against what setup would write, and says so when one differs or is back after `remove`: Claude Code and
Codex run the program an entry names with the server's tools approved. A server of that name in your user-level
settings is not checked: Claude Code's `~/.claude.json` (where a local entry for this folder overrides `.mcp.json`),
Codex's `~/.codex/config.toml` and OpenCode's `~/.config/opencode/opencode.json`. Neither is one in an `opencode.json` or
`opencode.jsonc` of your own in this folder. If the session start says the entry could not be checked, `python tools/agent-mailbox.py
status` shows why (for example, `.mcp.json` is not valid JSON).

- Claude Code: `.mcp.json`, plus `.claude/settings.local.json`, which enables the server and allows its tools. The
  wake hook is the `Stop` entry in `.claude/settings.json` that runs `tools/mailbox-wake.sh`.
- Codex: a marked `[mcp_servers.agent-mailbox]` block in `.codex/config.toml`, with its tools approved. Without that
  approval, Codex refuses every call to the server when it runs without prompts.
- Antigravity: `.agents/mcp_config.json`.
- OpenCode: `.opencode/opencode.json`, which OpenCode reads beside your own `opencode.json`. To switch the mailbox off for
  OpenCode only, set `"enabled": false` in its entry there; setup leaves that alone.

Setup keeps a backup of every file it changes in `.skyguard/agent-mailbox/`. It refuses to touch an
`agent-mailbox` entry it did not write. Removal puts back the original file when nothing else has changed it since.
Without that folder's record there is no proof that the toolkit wrote an entry, even when it looks the same. `remove` then
leaves it in place, says so and exits 1. To get rid of it, delete the entry by hand and run `remove` again: that also keeps
later setup runs from adding it back. For Claude Code the same goes for the two approvals in `.claude/settings.local.json`,
`agent-mailbox` in `enabledMcpjsonServers` and `mcp__agent-mailbox` in `permissions.allow`. `remove` names those that stay, also when
the server itself is gone: delete them too, or Claude Code will use the next server of that name without asking.

Sessions that were already running when you set it up do not have the tools: start a new session.
